"""Safety net (D8): relative imports resolve against the importing module's own package.

Step 0 of the modularisation, part 2.  When ``ampi/hub.py`` becomes the
package ``ampi/hub/`` its modules sit one level deeper, so a function-local
``from . import openai_oauth`` that used to mean ``ampi.openai_oauth`` would
suddenly mean ``ampi.hub.openai_oauth`` -- and would appear to work only
because the facade happens to import ``openai_oauth`` (round-2 hub pilot,
fixed upstream by ``bfcc937``; this net is the proof that applies at commit
``2ee41e2`` and any later regression).

The net walks the AST of every ``.py`` file of the ``ampi`` package --
top-level and function-local imports, at any nesting -- and for every
``ImportFrom`` with ``level >= 1``:

* resolves the target against the module's *own* package (level 1 is the
  containing package, each extra dot steps one package up; stepping above
  ``ampi`` is a finding);
* for ``from .X import Y`` (``node.module`` set): the resolved dotted path
  must name an existing module or package of the ``ampi`` package on disk;
* for ``from . import Y`` (``node.module`` is ``None``, ``from .. import Y``
  included): ``Y`` must either name an existing submodule of the resolved
  package, or a name the resolved package's own ``__init__.py`` *defines*
  (assignment, ``def``/``class``, or a name Python itself puts in a package
  namespace such as ``__file__``).  A name that exists in the package only
  because the package re-exports it from elsewhere is accepted for ordinary
  objects (classes, constants -- the facade pattern) but *flagged when ``Y``
  is a module*: a module reached only through a sibling package's re-export
  is exactly the ``openai_oauth`` trap, and the import must spell the
  package that really owns it (``from .. import openai_oauth``).

Everything is decided from the file tree and the AST -- no module is
imported -- so the net also sees function-local imports in modules that
are never imported at test time, and its verdict does not depend on import
order or on which names a facade happened to pull in first.
"""

import ast
from pathlib import Path

import ampi

_PACKAGE_DIR = Path(ampi.__file__).resolve().parent
_ROOT = _PACKAGE_DIR.parent

# Names Python puts in every package __init__ namespace itself.
_IMPLICIT_PACKAGE_NAMES = frozenset(
    {"__name__", "__doc__", "__package__", "__loader__", "__spec__", "__file__", "__cached__", "__builtins__"}
)


def _module_files():
    """(dotted name, is_package, path) for every .py file of the ampi package."""
    result = []
    for path in sorted(_PACKAGE_DIR.rglob("*.py")):
        parts = list(path.relative_to(_ROOT).parts)
        parts[-1] = parts[-1][:-3]  # strip .py
        is_package = parts[-1] == "__init__"
        if is_package:
            parts.pop()
        result.append((".".join(parts), is_package, path))
    return result


_MODULES = frozenset(dotted for dotted, _is_pkg, _path in _module_files())


def _is_submodule(dotted):
    """True when `dotted` is a module/package file inside the ampi package."""
    if dotted in _MODULES:
        return True
    # Namespace package directory without __init__.py (none today, keep honest).
    candidate = _ROOT.joinpath(*dotted.split("."))
    return candidate.is_dir()


def _resolve_relative(own_package_parts, level, module):
    """Dotted target of a relative import, or None when it steps above the top."""
    keep = len(own_package_parts) - (level - 1)
    if keep < 1:
        return None
    parts = list(own_package_parts[:keep])
    if module:
        parts += module.split(".")
    return ".".join(parts)


def _bound_target_names(target):
    """Names bound by an assignment/for/with target."""
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from _bound_target_names(elt)
    elif isinstance(target, ast.Starred):
        yield from _bound_target_names(target.value)


def _top_level_statements(tree):
    """Statements executed at module/package level (not inside def/class bodies)."""
    stack = list(tree.body)
    while stack:
        stmt = stack.pop(0)
        yield stmt
        if isinstance(stmt, (ast.If, ast.Try, getattr(ast, 'TryStar', ast.Try))):
            stack[0:0] = list(stmt.body) + list(stmt.orelse) + list(getattr(stmt, "finalbody", []))
            for handler in getattr(stmt, "handlers", []):
                stack[0:0] = list(handler.body)
        elif isinstance(stmt, (ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
            stack[0:0] = list(stmt.body) + list(stmt.orelse)


class _PackageNames:
    """Names a package's __init__.py defines itself vs. merely re-exports."""

    def __init__(self, dotted):
        self.defined = set(_IMPLICIT_PACKAGE_NAMES)
        self.reexported_modules = set()
        self.imported = set()
        init_path = _ROOT.joinpath(*dotted.split("."), "__init__.py")
        if not init_path.is_file():
            return
        tree = ast.parse(init_path.read_bytes(), filename=str(init_path))
        own_parts = dotted.split(".")
        for stmt in _top_level_statements(tree):
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.defined.add(stmt.name)
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    self.defined.update(_bound_target_names(target))
            elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
                self.defined.update(_bound_target_names(stmt.target))
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                self.defined.update(_bound_target_names(stmt.target))
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        self.defined.update(_bound_target_names(item.optional_vars))
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    imported = alias.name if alias.asname else alias.name.split(".")[0]
                    self.imported.add(bound)
                    if _is_submodule(imported):
                        self.reexported_modules.add(bound)
            elif isinstance(stmt, ast.ImportFrom):
                if stmt.level:
                    source = _resolve_relative(own_parts, stmt.level, stmt.module)
                else:
                    source = stmt.module or ""
                for alias in stmt.names:
                    bound = alias.asname or alias.name
                    imported = f"{source}.{alias.name}" if source else alias.name
                    self.imported.add(bound)
                    if _is_submodule(imported):
                        self.reexported_modules.add(bound)


_PACKAGE_CACHE = {}


def _package_names(dotted):
    if dotted not in _PACKAGE_CACHE:
        _PACKAGE_CACHE[dotted] = _PackageNames(dotted)
    return _PACKAGE_CACHE[dotted]


def relative_import_findings():
    """One finding string per relative import that resolves wrongly (D8)."""
    findings = []
    for dotted, is_package, path in _module_files():
        own_parts = dotted.split(".") if is_package else dotted.split(".")[:-1]
        try:
            tree = ast.parse(path.read_bytes(), filename=str(path))
        except SyntaxError as exc:
            findings.append(f"{dotted}: cannot parse ({exc.__class__.__name__}: {exc}); relative imports unchecked")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.level:
                continue
            target = _resolve_relative(own_parts, node.level, node.module)
            where = f"{dotted}:{node.lineno}"
            if target is None:
                findings.append(f"{where}: 'from {'.' * node.level}{node.module or ''} import ...' steps above the top-level package")
                continue
            if node.module is not None:
                if not _is_submodule(target):
                    findings.append(
                        f"{where}: relative import resolves to {target!r}, which is not a module "
                        f"of this package (own package is {'.'.join(own_parts)!r})"
                    )
                continue
            names = _package_names(target)
            for alias in node.names:
                if alias.name == "*":
                    findings.append(f"{where}: 'from {target} import *' cannot be resolved statically")
                elif _is_submodule(f"{target}.{alias.name}"):
                    continue
                elif alias.name in names.defined:
                    continue
                elif alias.name in names.reexported_modules:
                    findings.append(
                        f"{where}: 'from {target} import {alias.name}' only works because {target} re-exports "
                        f"the module {alias.name!r} from elsewhere; import it from the package that owns it"
                    )
                elif alias.name in _package_reexported_names(names):
                    continue  # re-exported ordinary object (class/constant): the facade pattern, D8 allows it
                else:
                    findings.append(
                        f"{where}: 'from {target} import {alias.name}' names neither a submodule of {target} "
                        f"nor a name {target}'s own __init__.py defines"
                    )
    return findings


def _package_reexported_names(names):
    """Names a package binds by import at top level (any object).

    Only module re-exports are findings (see relative_import_findings), and
    those are tracked separately on the _PackageNames object; for ordinary
    objects any top-level import binding counts, re-derived here from the
    same __init__ the _PackageNames already parsed is avoided by keeping
    the full imported set on the object.
    """
    return getattr(names, "imported", set())


def test_relative_imports_resolve_against_own_package():
    findings = relative_import_findings()
    assert not findings, "relative imports that do not resolve against their own package (D8):\n" + "\n".join(findings)
