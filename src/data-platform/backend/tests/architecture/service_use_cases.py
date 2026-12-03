"""Read a context's ``application/service`` tree with ``ast`` and tell which files are use cases.

Every function takes a context root ``Path`` and the dotted package it is imported as,
so the self-tests can point it at a throwaway fixture context. Nothing scanned is imported.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

SERVICE_ROOTS = ("application", "service")
INBOUND_PORT_ROOTS = ("application", "port", "inbound")
SHARED = "shared"
USE_CASE_SUFFIX = "UseCase"
MIN_SHARED_USERS = 2
USE_CASE_FILE_DEPTH = 3
ALLOWED_MODULE_NAMES = frozenset({"logger", "__all__"})
ALLOWED_INIT_NAMES = frozenset({"__all__"})
INIT = "__init__.py"

type _Definition = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text())


def _modules_below(directory: Path) -> dict[str, Path]:
    """Return every module under ``directory`` but ``__init__.py``, keyed by its path relative to it."""
    if not directory.is_dir():
        return {}
    return {
        path.relative_to(directory).as_posix(): path
        for path in sorted(directory.rglob("*.py"))
        if path.name != INIT and "__pycache__" not in path.parts
    }


def _service_modules(root: Path) -> dict[str, Path]:
    """Return every service module, ``shared/`` included, keyed ``"<aggregate>/<file>.py"``."""
    return _modules_below(root.joinpath(*SERVICE_ROOTS))


def _aggregate_modules(root: Path) -> dict[str, Path]:
    """Return the service modules under ``service/<aggregate>/``, leaving out ``shared/``."""
    return {key: path for key, path in _service_modules(root).items() if key.partition("/")[0] != SHARED}


def _service_inits(root: Path) -> dict[str, Path]:
    """Return every ``__init__.py`` of the service tree, ``service/`` and ``shared/`` included, keyed by path.

    The keys are relative to ``service/``: ``"__init__.py"``, ``"shared/__init__.py"`` and
    ``"<aggregate>/__init__.py"``.
    """
    service_root = root.joinpath(*SERVICE_ROOTS)
    if not service_root.is_dir():
        return {}
    return {
        path.relative_to(service_root).as_posix(): path
        for path in sorted(service_root.rglob(INIT))
        if "__pycache__" not in path.parts
    }


def _public_definitions(tree: ast.Module) -> list[_Definition]:
    return [
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and not node.name.startswith("_")
    ]


def _public_assigned_names(tree: ast.Module, allowed: frozenset[str] = ALLOWED_MODULE_NAMES) -> list[str]:
    """Return the public names bound at module level by assignment or ``type``, beyond the allowed ones."""
    targets: list[ast.expr] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets.extend(node.targets)
        elif isinstance(node, ast.AnnAssign | ast.TypeAlias):
            targets.append(node.target if isinstance(node, ast.AnnAssign) else node.name)
    names = [
        name.id
        for target in targets
        for name in ast.walk(target)
        if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)
    ]
    return [name for name in names if not name.startswith("_") and name not in allowed]


def _imports_from(tree: ast.Module, package: str) -> dict[str, tuple[str, str]]:
    """Map each local name imported from ``package`` or a module under it to (module, imported name)."""
    found: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.module is None:
            continue
        if node.module == package or node.module.startswith(f"{package}."):
            for alias in node.names:
                found[alias.asname or alias.name] = (node.module, alias.name)
    return found


def _use_case_bases(cls: ast.ClassDef, tree: ast.Module, package: str) -> list[tuple[str, str]]:
    """Return (aggregate, ABC name) for each base of ``cls`` imported as a ``*UseCase`` from an inbound port."""
    inbound = ".".join((package, *INBOUND_PORT_ROOTS))
    imported = _imports_from(tree, inbound)
    found: list[tuple[str, str]] = []
    for base in cls.bases:
        if not isinstance(base, ast.Name) or base.id not in imported:
            continue
        module, name = imported[base.id]
        if module != inbound and name.endswith(USE_CASE_SUFFIX):
            found.append((module.removeprefix(f"{inbound}.").partition(".")[0], name))
    return found


def _is_use_case_module(key: str, tree: ast.Module, package: str) -> bool:
    """Tell whether the module holds one public definition, a service of its own aggregate's use case."""
    definitions = _public_definitions(tree)
    if len(definitions) != 1 or not isinstance(definitions[0], ast.ClassDef) or _public_assigned_names(tree):
        return False
    aggregate = key.partition("/")[0]
    return any(base_aggregate == aggregate for base_aggregate, _ in _use_case_bases(definitions[0], tree, package))


def use_case_service_files(root: Path, package: str) -> set[str]:
    """Return ``"<aggregate>/<file>.py"`` for each service module that is exactly one use-case implementation."""
    return {key for key, path in _aggregate_modules(root).items() if _is_use_case_module(key, _parse(path), package)}


def _defines_something(tree: ast.Module) -> bool:
    """Tell whether a package ``__init__`` defines a public name, beyond imports and ``__all__``."""
    return bool(_public_definitions(tree) or _public_assigned_names(tree, ALLOWED_INIT_NAMES))


def stray_service_files(root: Path, package: str) -> set[str]:
    """Return ``"<aggregate>/<file>.py"`` for each module under ``service/<aggregate>/`` that is not a use case.

    A use-case module has exactly one public top-level definition, a class whose base is a
    ``*UseCase`` ABC imported from ``<package>.application.port.inbound.<same aggregate>``.
    A public name bound by assignment or ``type`` counts as a definition too. Private (``_``)
    names, ``logger`` and ``__all__`` are allowed beside it. ``shared/`` is not scanned.
    Any ``__init__.py`` of the service tree (``service/``, ``shared/`` or an aggregate's) is
    stray when it defines a public ``def``, ``class`` or name other than ``__all__``; imports
    and re-exports are allowed.
    """
    stray_inits = {key for key, path in _service_inits(root).items() if _defines_something(_parse(path))}
    return set(_aggregate_modules(root)) - use_case_service_files(root, package) | stray_inits


def _use_case_abcs(root: Path) -> dict[tuple[str, str], str]:
    """Map (aggregate, ABC name) of each ``port/inbound/<agg>/<uc>/use_case.py`` class to ``"<agg>/<uc>"``."""
    found: dict[tuple[str, str], str] = {}
    for key, path in _modules_below(root.joinpath(*INBOUND_PORT_ROOTS)).items():
        parts = key.split("/")
        if len(parts) != USE_CASE_FILE_DEPTH or parts[2] != "use_case.py":
            continue
        for node in _public_definitions(_parse(path)):
            if isinstance(node, ast.ClassDef) and node.name.endswith(USE_CASE_SUFFIX):
                found[(parts[0], node.name)] = f"{parts[0]}/{parts[1]}"
    return found


def implementation_mismatches(root: Path, package: str) -> list[str]:
    """Return a line for each use-case ABC without exactly one service, and each service of several ABCs."""
    abcs = _use_case_abcs(root)
    services: dict[tuple[str, str], list[str]] = {abc: [] for abc in abcs}
    found: list[str] = []
    for key, path in _service_modules(root).items():
        tree = _parse(path)
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            implemented = [abc for abc in _use_case_bases(node, tree, package) if abc in abcs]
            for abc in implemented:
                services[abc].append(f"{key}:{node.name}")
            if len(implemented) > 1:
                names = ", ".join(sorted(name for _, name in implemented))
                found.append(f"{key}: {node.name} implements {len(implemented)} use cases: {names}")
    mismatched = [
        f"{abcs[abc]}: {abc[1]} has {len(users)} services" + (f": {', '.join(sorted(users))}" if users else "")
        for abc, users in sorted(services.items(), key=lambda item: abcs[item[0]])
        if len(users) != 1
    ]
    return mismatched + found


def _shared_module_of(name: str, stems: set[str]) -> str:
    """Return the ``shared/`` module whose primary export ``name`` is, by the boundary's stem rule."""
    flat = name.lower().replace("_", "")
    for stem in stems:
        if stem.replace("_", "") == flat:
            return stem
    msg = f"{name} is imported from service/shared but no shared module is named after it"
    raise LookupError(msg)


def _shared_imports(tree: ast.Module, shared_package: str, stems: set[str]) -> set[str]:
    """Return the ``shared/`` modules a module imports, through the package or a module of it."""
    found: set[str] = set()
    for module, name in _imports_from(tree, shared_package).values():
        if module == shared_package:
            found.add(_shared_module_of(name, stems))
        else:
            found.add(module.removeprefix(f"{shared_package}.").partition(".")[0])
    return found


def lonely_shared_modules(root: Path, package: str) -> dict[str, int]:
    """Return the stem and user count of each ``service/shared/`` module used by fewer than two use cases.

    A use-case module uses a shared module when it imports its export, directly or through
    another shared module. Stray helpers under ``service/<aggregate>/`` are not users.
    """
    shared_package = ".".join((package, *SERVICE_ROOTS, SHARED))
    shared = {
        key.removesuffix(".py"): path
        for key, path in _modules_below(root.joinpath(*SERVICE_ROOTS, SHARED)).items()
        if "/" not in key
    }
    stems = set(shared)
    reaches = {stem: _shared_imports(_parse(path), shared_package, stems) for stem, path in shared.items()}
    users = dict.fromkeys(stems, 0)
    service_root = root.joinpath(*SERVICE_ROOTS)
    for key in use_case_service_files(root, package):
        pending = list(_shared_imports(_parse(service_root / key), shared_package, stems))
        used: set[str] = set()
        while pending:
            stem = pending.pop()
            if stem not in used:
                used.add(stem)
                pending.extend(reaches.get(stem, set()))
        for stem in used & stems:
            users[stem] += 1
    return {stem: count for stem, count in sorted(users.items()) if count < MIN_SHARED_USERS}


def shared_subfolders(root: Path) -> set[str]:
    """Return the path, relative to ``service/shared/``, of each subfolder of it that holds a module.

    ``service/shared/`` is flat: the shared rule counts users of its top-level modules only,
    so a module in a subfolder would escape it. An ``__init__.py`` counts as a module here.
    """
    shared_root = root.joinpath(*SERVICE_ROOTS, SHARED)
    if not shared_root.is_dir():
        return set()
    return {
        path.parent.relative_to(shared_root).as_posix()
        for path in shared_root.rglob("*.py")
        if path.parent != shared_root and "__pycache__" not in path.parts
    }
