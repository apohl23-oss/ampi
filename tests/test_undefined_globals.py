"""Safety net: functions must not read names that are neither module globals nor builtins.

Step 0 of the modularisation (D1).  Moving a method into a new module easily
leaves it reading a name (``log``, ``Hub``, a constant, ...) that the new
module does not define.  Python only notices at call time -- and often no
test calls that path -- so this test walks the bytecode instead.

For every module of the ``ampi`` package (``pkgutil.walk_packages`` over
``ampi.__path__``):

* import the module.  A module whose import fails *fails* its parametrized
  test (F3): a skip would let a step commit go green with a broken new
  submodule sitting in the package, especially an orphaned one that no
  other test imports;
* collect every function/method defined in it, recursing into nested
  classes, static/class methods and properties;
* walk every code object recursively (``co_consts`` -- nested functions,
  lambdas and comprehensions live there) and check each ``LOAD_GLOBAL`` /
  ``LOAD_NAME`` operand (``ins.argval``, portable across 3.11-3.14 -- never
  ``argrepr``) against the function's module globals and ``builtins``;
* additionally walk the compiled module code: code objects built under
  ``LOAD_BUILD_CLASS`` are class bodies, whose ``LOAD_NAME`` operands may
  also resolve to names assigned in the class body itself (collected from
  the body's ``STORE_NAME`` operands).

A name is allowed only as a module global, a builtin, a class-body-local
name, or a name on the short ALLOW_LIST below.  The list is empty on purpose
on ``main``: names behind ``try: ... except ImportError:`` fallbacks are real
module globals once the fallback ran, so they need no entry.  Add an entry
only with a comment naming the module and why the name legitimately has no
module global (for example a name injected by a plugin loader); never to
silence a real finding -- a moved function reading ``log`` or ``Hub`` must
fail here.
"""

import builtins
import dis
import importlib
import inspect
import pkgutil
import types
from pathlib import Path

import pytest

import ampi

# Short, documented allow-list: (module name, global name) -> reason.
# Empty on main (see module docstring); keep it that way unless justified.
ALLOW_LIST = {
    # ("ampi.example", "some_name"): "only set by the plugin loader at runtime",
}

BUILTIN_NAMES = frozenset(dir(builtins))


def _module_names():
    return sorted(
        info.name
        for info in pkgutil.walk_packages(ampi.__path__, prefix="ampi.")
    )


def _code_objects(code):
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from _code_objects(const)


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


def _functions_of_class(cls, prefix, seen_classes):
    if id(cls) in seen_classes:
        return
    seen_classes.add(id(cls))
    for name, member in vars(cls).items():
        for fn in _unwrap(member):
            yield f"{prefix}.{name}", fn
        # nested class defined in this class body
        if inspect.isclass(member) and member.__module__ == cls.__module__:
            yield from _functions_of_class(member, f"{prefix}.{name}", seen_classes)


def _module_functions(module):
    """(qualname, function) for every function defined in `module`."""
    seen_classes = set()
    for obj in vars(module).values():
        if inspect.isfunction(obj) and obj.__module__ == module.__name__:
            yield obj.__qualname__, obj
        elif inspect.isclass(obj) and obj.__module__ == module.__name__:
            yield from _functions_of_class(obj, obj.__qualname__, seen_classes)


def _class_body_codes(code):
    """Yield (code, defined_names) for class-body code objects in a tree.

    A class body is the code constant loaded right after LOAD_BUILD_CLASS
    (LOAD_BUILD_CLASS; LOAD_CONST <body>; MAKE_FUNCTION; CALL) -- not just
    any sibling constant of a code object that contains LOAD_BUILD_CLASS.
    Names assigned in the body are its STORE_NAME operands (methods and
    class attributes stored while the body runs); LOAD_NAME in the body
    resolves against them first.
    """
    instructions = list(dis.get_instructions(code))
    for index, ins in enumerate(instructions[:-1]):
        if ins.opname != "LOAD_BUILD_CLASS":
            continue
        following = instructions[index + 1]
        if following.opname == "LOAD_CONST" and isinstance(following.argval, types.CodeType):
            body = following.argval
            defined = {
                item.argval
                for item in dis.get_instructions(body)
                if item.opname == "STORE_NAME" and isinstance(item.argval, str)
            }
            yield body, defined
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from _class_body_codes(const)


def _line(ins):
    positions = getattr(ins, "positions", None)
    return positions.lineno if positions is not None else "?"


def undefined_names(module_name):
    """List of 'module: qualname line N reads undefined global X' findings."""
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:  # importing must be side-effect free; a failure is a finding, never a skip (F3)
        return [f"{module_name}: import failed ({type(exc).__name__}: {exc})"]

    findings = []

    def check(code, qualname, globals_dict, extra_allowed=()):
        allowed = globals_dict
        for ins in dis.get_instructions(code):
            if ins.opname not in ("LOAD_GLOBAL", "LOAD_NAME"):
                continue
            name = ins.argval  # str operand; portable 3.11-3.14 (not argrepr)
            if not isinstance(name, str):
                continue
            if name in allowed or name in BUILTIN_NAMES or name in extra_allowed:
                continue
            if (module_name, name) in ALLOW_LIST:
                continue
            text = f"{module_name}: {qualname} line {_line(ins)} reads undefined global {name!r}"
            if text not in findings:
                findings.append(text)

    # Every function/method and everything nested in it (co_consts recursion).
    # Only functions whose __globals__ IS this module's dict belong to it:
    # imported callables and dataclass-generated methods read their defining
    # module's globals, not this one.
    seen = set()
    for qualname, fn in _module_functions(module):
        if id(fn) in seen or fn.__globals__ is not module.__dict__:
            continue
        seen.add(id(fn))
        allowed_names = set(module.__dict__) | {
            name for (mod, name) in ALLOW_LIST if mod == module_name
        }
        for code in _code_objects(fn.__code__):
            check(code, qualname, allowed_names)

    # Class bodies (LOAD_NAME against the class namespace), from a fresh
    # compile of the module source so qualnames/lines match the file.
    module_file = getattr(module, "__file__", None)
    if module_file and Path(module_file).suffix == ".py":
        source = Path(module_file).read_bytes()
        compiled = compile(source, module_file, "exec", dont_inherit=True)
        # Names Python itself puts in a class namespace before the body runs.
        implicit = {"__annotations__", "__module__", "__qualname__"}
        for body, defined in _class_body_codes(compiled):
            qualname = getattr(body, "co_qualname", body.co_name) or body.co_name
            # Only the body itself: nested functions/methods in it were
            # already checked above via LOAD_GLOBAL with the same globals.
            # The body additionally allows the names it assigns itself.
            check(body, qualname, module.__dict__, extra_allowed=defined | implicit)

    return findings


@pytest.mark.parametrize("module_name", _module_names())
def test_no_undefined_globals(module_name):
    findings = undefined_names(module_name)
    assert not findings, (
        "names read as globals that the module does not define (a moved "
        "function kept reading a name from its old module?):\n" + "\n".join(findings)
    )
