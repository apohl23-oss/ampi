"""Module surface safety net for the planned hub/web/app.js split.

These tests pin the names that other code depends on while ``ampi/hub.py``,
``ampi/web.py`` and ``ampi/web/app.js`` are moved into smaller files piece by
piece.  They are meant to pass before the split starts and after every step.

Import lists below
------------------
``HUB_NAMES`` / ``WEB_NAMES`` are the sorted names imported from
``ampi.hub`` / ``ampi.web`` anywhere in ``ampi/`` and ``tests/``:

* ``from ampi.hub import X`` / ``from ampi.web import X`` and the relative
  ``from .hub import X`` / ``from .web import X`` forms;
* attribute reads on a module alias, e.g. ``from ampi import web as
  web_module`` followed by ``web_module.create_app``, ``import ampi.hub``
  followed by ``ampi.hub.Hub``.

Regenerate them by AST-scanning ``ampi/`` and ``tests/`` for those forms
(``ast.ImportFrom`` / ``ast.Attribute``; the collector script used for this
file follows exactly that recipe and prints the two sorted lists as JSON).
Dunder attributes such as ``__file__`` are excluded: they exist on every
module and carry no split risk.  If a split step legitimately adds or
removes an imported name, regenerate and update the lists in the same step;
a name imported by existing code must never silently disappear.

Monkeypatch reachability
------------------------
Several tests patch a *module-level* name (``monkeypatch.setattr`` on
``ampi.hub`` / ``ampi.web``) and then expect production code to see the
patched value.  That only works while the reading functions look the name
up in the patched module's ``__dict__``: a function object carries the
``__globals__`` dict of the module it was *defined* in.  So for each patched
name the test scans *every function of the whole ``ampi`` package* (all
modules found by ``pkgutil.walk_packages``, methods of every class defined
there, unwrapping staticmethod/classmethod/property) and collects every
function whose code objects (including nested code objects in ``co_consts``,
which is where comprehensions and inner functions keep their names) read
the patched name with a ``LOAD_GLOBAL``/``LOAD_NAME`` instruction (operand
via ``ins.argval``).  Attribute reads (``LOAD_ATTR``, e.g. the sanctioned
facade-read pattern ``hub.QUEUE_START_GRACE_S`` / ``web.ClientSession``)
are *not* global reads and are not collected: they reach the patched
module attribute by construction.  Each true global reader must
have ``func.__globals__ is the patched module>.__dict__``.  Moving a reader into a new submodule
without keeping that identity breaks the patch silently (the reader would
consult the submodule's globals instead), so this test fails loudly instead.
Scanning the whole package (F1) is what catches a plain function --
e.g. a web handler -- moved into a submodule such as ``ampi.httproutes.*``:
its ``__module__`` and ``__globals__`` are the submodule's, so it is a stray
reader even though the patched module still has readers of its own.
Functions that merely *receive* the name as a parameter or attribute do not
perform a global load of it and are deliberately not collected.  An import
failure of any ``ampi`` module propagates and fails the test (F3), it never
skips: a broken new submodule must not pass green.

Browser scripts
---------------
``ampi/web/index.html`` loads classic scripts via ``<script src="/static/...">``
(no bundler, no build step).  Every such file must exist on disk, and every
``*.js`` file under ``ampi/web/`` except the service worker ``sw.js`` must be
referenced from ``index.html`` -- so a script file created during the split
cannot be forgotten, and a referenced file cannot go missing unnoticed.
"""

import dis
import importlib
import inspect
import pkgutil
import re
import types
from pathlib import Path

import pytest

import ampi
from ampi import hub as hub_module
from ampi import web as web_module
from ampi.httproutes import printcosts as printcosts_module

WEB_DIR = Path(__file__).resolve().parents[1] / "ampi" / "web"

# Sorted; regenerate as described in the module docstring.
HUB_NAMES = [
    "CheckBlocked",
    "Hub",
    "PendingAction",
    "no_upload",
    "with_reaction",
]
WEB_NAMES = [
    "ACTIONS",
    "COOKIE",
    "GUARD",
    "HUB",
    "PAIRING",
    "READ_ONLY_DENIED",
    "SECURITY_HEADERS",
    "WEB_DIR",
    "_loopback",
    "attachment",
    "create_app",
    "printer_snapshot",
    "stt",
    "tts_test",
]

# (module, patched name) pairs that tests monkeypatch at module level:
# - ampi.hub.QUEUE_START_GRACE_S: monkeypatch.setattr("ampi.hub.QUEUE_START_GRACE_S", ...)
# - ampi.hub.EMERGENCY_WAIT_S:    monkeypatch.setattr(ampi.hub, "EMERGENCY_WAIT_S", ...)
# - ampi.httproutes.printcosts.ClientSession: monkeypatch.setattr(cost_routes, "ClientSession", ...)
#   (until 0.15.0 ampi.web.ClientSession, while costs_rates was in web.py)
MONKEYPATCHED = [
    (hub_module, "QUEUE_START_GRACE_S"),
    (hub_module, "EMERGENCY_WAIT_S"),
    (printcosts_module, "ClientSession"),
]


@pytest.mark.parametrize("name", HUB_NAMES)
def test_hub_imported_name_stays_importable(name):
    assert hasattr(hub_module, name), f"ampi.hub.{name} is imported elsewhere but no longer exists"


@pytest.mark.parametrize("name", WEB_NAMES)
def test_web_imported_name_stays_importable(name):
    assert hasattr(web_module, name), f"ampi.web.{name} is imported elsewhere but no longer exists"


def test_name_lists_are_sorted_and_unique():
    # Guards the regeneration recipe: the lists are compared as sets via
    # parametrize, so keep them canonical and sorted for clean diffs.
    for names in (HUB_NAMES, WEB_NAMES):
        assert names == sorted(names) and len(names) == len(set(names))


def _global_names(code):
    """Names a code object reads as globals (LOAD_GLOBAL/LOAD_NAME), recursively.

    ``co_names`` is deliberately *not* used (F2): it also holds attribute
    names, so a facade read ``hub.QUEUE_START_GRACE_S`` (LOAD_ATTR) would be
    a false alarm against the pattern D2/D3 explicitly allow.
    """
    names = {
        ins.argval
        for ins in dis.get_instructions(code)
        if ins.opname in ("LOAD_GLOBAL", "LOAD_NAME") and isinstance(ins.argval, str)
    }
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            names |= _global_names(const)
    return names


def _unwrap(member):
    """Yield the plain functions behind a class-body member."""
    if isinstance(member, (staticmethod, classmethod)):
        yield member.__func__
    elif isinstance(member, property):
        for part in (member.fget, member.fset, member.fdel):
            if part is not None:
                yield part
    elif inspect.isfunction(member):
        yield member


def _functions_of_class(cls, seen_classes):
    if id(cls) in seen_classes:
        return
    seen_classes.add(id(cls))
    for member in vars(cls).values():
        yield from _unwrap(member)
        if inspect.isclass(member) and member.__module__ == cls.__module__:
            yield from _functions_of_class(member, seen_classes)


def _module_functions(module):
    """Every function/method *defined* in `module` (imported callables excluded)."""
    seen_classes = set()
    for obj in vars(module).values():
        if inspect.isfunction(obj) and obj.__module__ == module.__name__:
            yield obj
        elif inspect.isclass(obj) and obj.__module__ == module.__name__:
            yield from _functions_of_class(obj, seen_classes)


_ALL_FUNCTIONS = None


def _all_package_functions():
    """Every function defined anywhere in the ampi package (F1).

    Import failures propagate: a module that cannot be imported fails this
    net instead of being silently unscanned (F3 spirit).
    """
    global _ALL_FUNCTIONS
    if _ALL_FUNCTIONS is None:
        functions, seen = [], set()
        for info in pkgutil.walk_packages(ampi.__path__, prefix="ampi."):
            module = importlib.import_module(info.name)
            for func in _module_functions(module):
                if id(func) not in seen:
                    seen.add(id(func))
                    functions.append(func)
        _ALL_FUNCTIONS = functions
    return _ALL_FUNCTIONS


def _reader_functions(module, name):
    """Functions anywhere in the ampi package whose code reads `name` as a global."""
    return [f for f in _all_package_functions() if name in _global_names(f.__code__)]


@pytest.mark.parametrize("module,name", MONKEYPATCHED, ids=[f"{m.__name__}.{n}" for m, n in MONKEYPATCHED])
def test_monkeypatched_name_reaches_its_readers(module, name):
    assert name in module.__dict__, f"{module.__name__}.{name} must exist as a module-level name to patch"
    readers = _reader_functions(module, name)
    assert readers, (
        f"no function in the ampi package reads {name} as a global; the patch "
        f"target list is stale (or every reader now uses the facade-read pattern, "
        f"in which case {module.__name__}.{name} is no longer global-patched)"
    )
    stray = [f"{f.__module__}.{f.__qualname__}" for f in readers if f.__globals__ is not module.__dict__]
    assert not stray, (
        f"patching {module.__name__}.{name} would not reach: {stray}; "
        "the reading code must keep the patched module's __dict__ as its __globals__"
    )


def _static_scripts():
    page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    return re.findall(r'<script\b[^>]*\bsrc="(/static/[^"]+)"', page)


def test_every_script_referenced_by_index_html_exists():
    scripts = _static_scripts()
    assert scripts, "index.html references no /static/ script; the pattern or the page changed"
    missing = [src for src in scripts if not (WEB_DIR / src.removeprefix("/static/")).is_file()]
    assert not missing, f"<script src> targets missing under ampi/web/: {missing}"


def test_every_browser_script_is_referenced_by_index_html():
    referenced = {src.removeprefix("/static/") for src in _static_scripts()}
    on_disk = {
        str(path.relative_to(WEB_DIR)).replace("\\", "/")
        for path in WEB_DIR.rglob("*.js")
        if path.relative_to(WEB_DIR).as_posix() != "sw.js"
    }
    orphans = on_disk - referenced
    assert not orphans, (
        f"JavaScript files under ampi/web/ not loaded by index.html (add a <script src=\"/static/...\"> "
        f"tag or remove the file): {sorted(orphans)}"
    )
