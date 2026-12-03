"""Guard tests: every file under ``application/service/<aggregate>/`` is exactly one use-case implementation.

Three rules, each checked by reading source with ``ast``:
  1. A service module holds one public definition, a class whose base is a
     ``*UseCase`` ABC of the inbound port of the same aggregate. Every package
     ``__init__.py`` of the service tree only imports and re-exports.
  2. Use-case ABCs and service classes pair one to one.
  3. Each ``service/shared/`` module is used by at least two use-case modules,
     directly or through another ``shared/`` module. ``service/shared/`` is flat,
     so no module escapes the count in a subfolder.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.architecture.contexts import context_dir, context_module, context_names
from tests.architecture.fixture_context import build_fixture_context
from tests.architecture.service_use_cases import (
    implementation_mismatches,
    lonely_shared_modules,
    shared_subfolders,
    stray_service_files,
    use_case_service_files,
)

if TYPE_CHECKING:
    from pathlib import Path

MIN_USE_CASE_FILES = 25

# --- Fixture context: one aggregate ``widget`` with use cases ``make_widget`` and ``scrap_widget`` ---

_PORT = "application/port/inbound/widget"
_SERVICE = "application/service/widget"
_SHARED = "application/service/shared"

_USE_CASE = '''"""Define the {name}UseCase port."""

from __future__ import annotations

from base import UseCase
from PKG.application.port.inbound.widget.{stem}.input import {name}UseCaseInput
from PKG.application.port.inbound.widget.{stem}.output import {name}UseCaseOutput


class {name}UseCase(UseCase[{name}UseCaseInput, {name}UseCaseOutput]):
    """{name}."""
'''
_INPUT = '''"""Define the {name}UseCaseInput."""

from __future__ import annotations

from base import UseCaseInput


class {name}UseCaseInput(UseCaseInput):
    """{name} input."""
'''
_OUTPUT = '''"""Define the {name}UseCaseOutput."""

from __future__ import annotations

from base import UseCaseOutput


class {name}UseCaseOutput(UseCaseOutput):
    """{name} output."""
'''
_SERVICE_SOURCE = '''"""Define the {service}."""

from __future__ import annotations

from PKG.application.port.inbound.widget import {name}UseCase
{imports}

class {service}({name}UseCase):
    """{service}."""
{extra}'''


def _port(stem: str, name: str) -> dict[str, str]:
    return {
        f"{_PORT}/{stem}/use_case.py": _USE_CASE.format(stem=stem, name=name),
        f"{_PORT}/{stem}/input.py": _INPUT.format(name=name),
        f"{_PORT}/{stem}/output.py": _OUTPUT.format(name=name),
    }


def _service(name: str, *, service: str | None = None, imports: str = "", extra: str = "") -> str:
    return _SERVICE_SOURCE.format(name=name, service=service or f"{name}Service", imports=imports, extra=extra)


_MAKE_PORT = _port("make_widget", "MakeWidget")
_SCRAP_PORT = _port("scrap_widget", "ScrapWidget")


def _widget_context(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    """Build a fixture context holding ``files``, with ``PKG`` in each source replaced by its package name."""
    package = build_fixture_context(tmp_path, dict.fromkeys(files, ""))
    root = tmp_path / package
    for relative, source in files.items():
        (root / relative).write_text(source.replace("PKG", package))
    return root, package


# --- Self-tests: stray service files ---


def test_a_use_case_file_is_not_stray(tmp_path: Path):
    """A service file defining only a service of its aggregate's use case is not stray."""
    root, package = _widget_context(tmp_path, {**_MAKE_PORT, f"{_SERVICE}/make_widget.py": _service("MakeWidget")})

    assert stray_service_files(root, package) == set()
    assert use_case_service_files(root, package) == {"widget/make_widget.py"}


def test_a_helper_function_file_is_stray(tmp_path: Path):
    """A service file holding a helper function is stray."""
    helper = (
        '"""Fields."""\n\nfrom __future__ import annotations\n\n\n'
        "def widget_fields(widget: object) -> dict:\n    return {}\n"
    )
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            f"{_SERVICE}/make_widget.py": _service("MakeWidget"),
            f"{_SERVICE}/widget_fields.py": helper,
        },
    )

    assert stray_service_files(root, package) == {"widget/widget_fields.py"}


def test_a_second_public_class_makes_a_use_case_file_stray(tmp_path: Path):
    """A service with a second public class is stray; a private second class is allowed."""
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            **_SCRAP_PORT,
            f"{_SERVICE}/make_widget.py": _service("MakeWidget", extra="\n\nclass Outcome:\n    pass\n"),
            f"{_SERVICE}/scrap_widget.py": _service("ScrapWidget", extra="\n\nclass _Outcome:\n    pass\n"),
        },
    )

    assert stray_service_files(root, package) == {"widget/make_widget.py"}


def test_a_class_with_another_base_is_stray(tmp_path: Path):
    """A lone public class that implements no use case of its aggregate is stray."""
    decider = '"""Decide."""\n\nfrom __future__ import annotations\n\n\nclass WidgetDecider:\n    pass\n'
    root, package = _widget_context(tmp_path, {**_MAKE_PORT, f"{_SERVICE}/widget_decider.py": decider})

    assert stray_service_files(root, package) == {"widget/widget_decider.py"}


def test_a_service_of_another_aggregates_use_case_is_stray(tmp_path: Path):
    """A service filed under ``widget/`` that implements a ``gadget`` use case is stray."""
    gadget_port = {
        key.replace("/widget/make_widget/", "/gadget/make_gadget/"): source.replace(
            "widget.make_widget", "gadget.make_gadget"
        ).replace("MakeWidget", "MakeGadget")
        for key, source in _MAKE_PORT.items()
    }
    service = _service("MakeGadget").replace("inbound.widget import", "inbound.gadget import")
    root, package = _widget_context(tmp_path, {**gadget_port, f"{_SERVICE}/make_gadget.py": service})

    assert stray_service_files(root, package) == {"widget/make_gadget.py"}


@pytest.mark.parametrize(
    "alias",
    [
        "Outcome = MakeWidgetService\n",
        "Outcome: type[MakeWidgetService] = MakeWidgetService\n",
        "type Outcome = MakeWidgetService\n",
        "Outcome, _Spare = MakeWidgetService, MakeWidgetService\n",
    ],
    ids=["assign", "annotated-assign", "type-alias", "unpacked-assign"],
)
def test_a_public_module_level_name_makes_a_use_case_file_stray(tmp_path: Path, alias: str):
    """A public alias, annotated name or ``type`` alias beside the service is a second public definition."""
    root, package = _widget_context(
        tmp_path, {**_MAKE_PORT, f"{_SERVICE}/make_widget.py": _service("MakeWidget", extra=f"\n\n{alias}")}
    )

    assert stray_service_files(root, package) == {"widget/make_widget.py"}


def test_a_logger_all_and_private_names_do_not_make_a_use_case_file_stray(tmp_path: Path):
    """``logger``, ``__all__`` and names starting with ``_`` are allowed beside the service."""
    extra = '\n\nlogger = logging.getLogger(__name__)\n_PRIVATE = 1\n__all__ = ["MakeWidgetService"]\n'
    service = _service("MakeWidget", imports="import logging\n", extra=extra)
    root, package = _widget_context(tmp_path, {**_MAKE_PORT, f"{_SERVICE}/make_widget.py": service})

    assert stray_service_files(root, package) == set()


@pytest.mark.parametrize(
    ("imports", "base"),
    [
        ("from PKG.application.port.inbound.widget import MakeWidgetUseCase", "MakeWidgetUseCase[int]"),
        ("from PKG.application.port.inbound import widget", "widget.MakeWidgetUseCase"),
    ],
    ids=["subscript", "attribute"],
)
def test_a_base_the_scan_cannot_resolve_is_reported(tmp_path: Path, imports: str, base: str):
    """A service whose base is not a plain imported name is stray, and its use case counts no service."""
    service = (
        f'"""Define the MakeWidgetService."""\n\nfrom __future__ import annotations\n\n{imports}\n\n\n'
        f"class MakeWidgetService({base}):\n    pass\n"
    )
    root, package = _widget_context(tmp_path, {**_MAKE_PORT, f"{_SERVICE}/make_widget.py": service})

    assert stray_service_files(root, package) == {"widget/make_widget.py"}
    assert implementation_mismatches(root, package) == ["widget/make_widget: MakeWidgetUseCase has 0 services"]


def test_a_shared_module_is_never_stray(tmp_path: Path):
    """``service/shared/`` holds helpers by design, so its modules are not scanned as use cases."""
    loader = '"""Load."""\n\nfrom __future__ import annotations\n\n\ndef widget_loader() -> None:\n    pass\n'
    root, package = _widget_context(tmp_path, {**_MAKE_PORT, f"{_SHARED}/widget_loader.py": loader})

    assert stray_service_files(root, package) == set()


@pytest.mark.parametrize(
    "definition",
    [
        "def stray_helper(x: int) -> int:\n    return x\n",
        "async def stray_helper() -> None:\n    pass\n",
        "class StrayHelper:\n    pass\n",
        "STRAY = 1\n",
        "stray: int = 1\n",
        "type Stray = int\n",
        "logger = None\n",
    ],
    ids=["def", "async-def", "class", "assign", "annotated-assign", "type-alias", "logger"],
)
def test_a_public_definition_in_an_aggregate_init_is_stray(tmp_path: Path, definition: str):
    """A public ``def``, ``class`` or name bound in ``service/<aggregate>/__init__.py`` is reported."""
    init = f'"""Widget use cases."""\n\nfrom __future__ import annotations\n\n\n{definition}'
    root, package = _widget_context(
        tmp_path,
        {**_MAKE_PORT, f"{_SERVICE}/make_widget.py": _service("MakeWidget"), f"{_SERVICE}/__init__.py": init},
    )

    assert stray_service_files(root, package) == {"widget/__init__.py"}


def test_re_exports_and_private_names_in_an_aggregate_init_are_not_stray(tmp_path: Path):
    """Imports, ``__all__`` and private names in ``service/<aggregate>/__init__.py`` are allowed."""
    init = (
        '"""Widget use cases."""\n\nfrom __future__ import annotations\n\n'
        "from PKG.application.service.widget.make_widget import MakeWidgetService\n\n"
        '_PRIVATE = 1\n\n__all__ = ["MakeWidgetService"]\n'
    )
    root, package = _widget_context(
        tmp_path,
        {**_MAKE_PORT, f"{_SERVICE}/make_widget.py": _service("MakeWidget"), f"{_SERVICE}/__init__.py": init},
    )

    assert stray_service_files(root, package) == set()


@pytest.mark.parametrize(
    ("init", "reported"),
    [
        (f"{_SHARED}/__init__.py", "shared/__init__.py"),
        ("application/service/__init__.py", "__init__.py"),
    ],
    ids=["shared", "service"],
)
def test_a_helper_in_the_shared_or_service_init_is_stray(tmp_path: Path, init: str, reported: str):
    """A public ``def`` in ``service/shared/__init__.py`` or ``service/__init__.py`` is reported too."""
    source = '"""Use cases."""\n\nfrom __future__ import annotations\n\n\ndef shared_helper() -> None:\n    pass\n'
    root, package = _widget_context(
        tmp_path, {**_MAKE_PORT, f"{_SERVICE}/make_widget.py": _service("MakeWidget"), init: source}
    )

    assert stray_service_files(root, package) == {reported}


def test_re_exports_in_the_shared_and_service_inits_are_not_stray(tmp_path: Path):
    """``service/shared/__init__.py`` and ``service/__init__.py`` may import, re-export and set ``__all__``."""
    shared_init = (
        'from PKG.application.service.shared.widget_loader import widget_loader\n\n__all__ = ["widget_loader"]\n'
    )
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            f"{_SHARED}/widget_loader.py": _LOADER,
            f"{_SHARED}/__init__.py": shared_init,
            "application/service/__init__.py": '"""Use case implementations."""\n',
            f"{_SERVICE}/make_widget.py": _service("MakeWidget"),
        },
    )

    assert stray_service_files(root, package) == set()


# --- Self-tests: use cases and services pair one to one ---


def test_a_port_without_a_service_is_a_mismatch(tmp_path: Path):
    """A use-case ABC that no service implements is reported."""
    root, package = _widget_context(
        tmp_path, {**_MAKE_PORT, **_SCRAP_PORT, f"{_SERVICE}/make_widget.py": _service("MakeWidget")}
    )

    assert implementation_mismatches(root, package) == ["widget/scrap_widget: ScrapWidgetUseCase has 0 services"]


def test_two_services_of_one_port_are_a_mismatch(tmp_path: Path):
    """A use-case ABC that two services implement is reported, naming both."""
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            f"{_SERVICE}/make_widget.py": _service("MakeWidget"),
            f"{_SERVICE}/make_widget_again.py": _service("MakeWidget", service="MakeWidgetAgainService"),
        },
    )

    assert implementation_mismatches(root, package) == [
        "widget/make_widget: MakeWidgetUseCase has 2 services: "
        "widget/make_widget.py:MakeWidgetService, widget/make_widget_again.py:MakeWidgetAgainService"
    ]


def test_one_service_of_two_ports_is_a_mismatch(tmp_path: Path):
    """A service class that implements two use-case ABCs is reported."""
    both = (
        '"""Both."""\n\nfrom __future__ import annotations\n\n'
        "from PKG.application.port.inbound.widget import MakeWidgetUseCase, ScrapWidgetUseCase\n\n\n"
        "class MakeAndScrapWidgetService(MakeWidgetUseCase, ScrapWidgetUseCase):\n    pass\n"
    )
    root, package = _widget_context(
        tmp_path, {**_MAKE_PORT, **_SCRAP_PORT, f"{_SERVICE}/make_and_scrap_widget.py": both}
    )

    assert implementation_mismatches(root, package) == [
        "widget/make_and_scrap_widget.py: MakeAndScrapWidgetService implements 2 use cases: "
        "MakeWidgetUseCase, ScrapWidgetUseCase"
    ]


def test_matching_ports_and_services_are_not_a_mismatch(tmp_path: Path):
    """Each ABC with exactly one service, and each service with one ABC, gives no mismatch."""
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            **_SCRAP_PORT,
            f"{_SERVICE}/make_widget.py": _service("MakeWidget"),
            f"{_SERVICE}/scrap_widget.py": _service("ScrapWidget"),
        },
    )

    assert implementation_mismatches(root, package) == []


# --- Self-tests: shared modules are shared ---

_LOADER = '"""Load."""\n\nfrom __future__ import annotations\n\n\ndef widget_loader() -> None:\n    pass\n'
_CACHE = (
    '"""Cache."""\n\nfrom __future__ import annotations\n\n'
    "from PKG.application.service.shared.widget_loader import widget_loader\n\n\n"
    "class WidgetCache:\n    def load(self) -> None:\n        widget_loader()\n"
)


def test_a_shared_module_used_by_one_use_case_is_lonely(tmp_path: Path):
    """A shared module imported by a single use-case module is reported with its count."""
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            **_SCRAP_PORT,
            f"{_SHARED}/widget_loader.py": _LOADER,
            f"{_SERVICE}/make_widget.py": _service(
                "MakeWidget", imports="from PKG.application.service.shared import widget_loader\n"
            ),
            f"{_SERVICE}/scrap_widget.py": _service("ScrapWidget"),
        },
    )

    assert lonely_shared_modules(root, package) == {"widget_loader": 1}


def test_a_shared_module_used_through_another_shared_module_counts_both_users(tmp_path: Path):
    """A shared module reached only through another shared module counts that module's users."""
    imports = "from PKG.application.service.shared import WidgetCache\n"
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            **_SCRAP_PORT,
            f"{_SHARED}/widget_loader.py": _LOADER,
            f"{_SHARED}/widget_cache.py": _CACHE,
            f"{_SERVICE}/make_widget.py": _service("MakeWidget", imports=imports),
            f"{_SERVICE}/scrap_widget.py": _service("ScrapWidget", imports=imports),
        },
    )

    assert lonely_shared_modules(root, package) == {}


def test_a_stray_helper_is_not_a_user_of_a_shared_module(tmp_path: Path):
    """Only use-case modules count as users; a stray helper importing a shared module does not."""
    helper = (
        '"""Fields."""\n\nfrom __future__ import annotations\n\n'
        "from PKG.application.service.shared import widget_loader\n\n\n"
        "def widget_fields() -> None:\n    widget_loader()\n"
    )
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            f"{_SHARED}/widget_loader.py": _LOADER,
            f"{_SERVICE}/make_widget.py": _service(
                "MakeWidget", imports="from PKG.application.service.shared import widget_loader\n"
            ),
            f"{_SERVICE}/widget_fields.py": helper,
        },
    )

    assert lonely_shared_modules(root, package) == {"widget_loader": 1}


def test_an_unused_shared_module_is_lonely_with_zero(tmp_path: Path):
    """A shared module nobody imports is reported with a count of zero."""
    root, package = _widget_context(
        tmp_path,
        {**_MAKE_PORT, f"{_SHARED}/widget_loader.py": _LOADER, f"{_SERVICE}/make_widget.py": _service("MakeWidget")},
    )

    assert lonely_shared_modules(root, package) == {"widget_loader": 0}


def test_a_shared_subfolder_holding_a_module_is_reported(tmp_path: Path):
    """``service/shared/`` is flat: a subfolder holding a module is reported, even when the module is re-exported."""
    root, package = _widget_context(
        tmp_path,
        {
            **_MAKE_PORT,
            f"{_SHARED}/sub/dead_helper.py": _LOADER,
            f"{_SHARED}/__init__.py": "from PKG.application.service.shared.sub.dead_helper import widget_loader\n",
            f"{_SERVICE}/make_widget.py": _service("MakeWidget"),
        },
    )

    assert shared_subfolders(root) == {"sub"}


def test_a_flat_shared_folder_has_no_subfolders(tmp_path: Path):
    """Modules directly in ``service/shared/`` report no subfolder."""
    root, package = _widget_context(tmp_path, {**_MAKE_PORT, f"{_SHARED}/widget_loader.py": _LOADER})

    assert shared_subfolders(root) == set()


# --- The real contexts ---


@pytest.mark.parametrize("context", context_names())
def test_the_scan_is_not_empty(context: str):
    """Each context has enough use-case service files that the scan cannot have silently missed them."""
    found = use_case_service_files(context_dir(context), context_module(context))
    assert len(found) >= MIN_USE_CASE_FILES, f"{context}: only {len(found)} use-case service files found"


@pytest.mark.parametrize("context", context_names())
def test_service_files_are_use_cases(context: str):
    """Every file under ``service/<aggregate>/`` is one use-case implementation."""
    stray = stray_service_files(context_dir(context), context_module(context))
    assert stray == set(), f"{context}: stray files {sorted(stray)}"


@pytest.mark.parametrize("context", context_names())
def test_use_cases_and_services_are_one_to_one(context: str):
    """Every use-case ABC has exactly one service, and every service implements exactly one ABC."""
    assert implementation_mismatches(context_dir(context), context_module(context)) == []


@pytest.mark.parametrize("context", context_names())
def test_shared_modules_are_shared(context: str):
    """Every ``service/shared/`` module is used by two or more use cases."""
    lonely = lonely_shared_modules(context_dir(context), context_module(context))
    assert lonely == {}, f"{context}: lonely shared modules {lonely}"


@pytest.mark.parametrize("context", context_names())
def test_shared_has_no_subfolders(context: str):
    """``service/shared/`` holds no subfolder with modules, which the shared rule would not scan."""
    nested = shared_subfolders(context_dir(context))
    assert nested == set(), f"{context}: shared subfolders {sorted(nested)}"
