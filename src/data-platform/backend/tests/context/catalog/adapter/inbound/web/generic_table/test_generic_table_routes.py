"""Test the generic table routes."""

from __future__ import annotations

from typing import Any

from context.catalog.application.exceptions import ConflictError, NotFoundError
from context.catalog.application.port.inbound.generic_table import (
    CreateGenericTableUseCaseInput,
    CreateGenericTableUseCaseOutput,
    DeleteGenericTableUseCaseInput,
    DeleteGenericTableUseCaseOutput,
    GetGenericTableUseCaseInput,
    GetGenericTableUseCaseOutput,
    ListGenericTablesUseCaseInput,
    ListGenericTablesUseCaseOutput,
)
from context.catalog.application.service.generic_table import GetGenericTableService
from tests.context.catalog.adapter.inbound.web.web_test_support import StubUseCase, build_client
from tests.context.catalog.fakes.in_memory_generic_tables_repo import InMemoryGenericTablesRepo

BASE = "/v1/catalogs/sales/namespaces/retail/generic-tables"


def _fields() -> dict[str, Any]:
    """Return the fields of a generic table output, in the port's types."""
    return {
        "catalog": "sales",
        "namespace": ("retail",),
        "name": "events",
        "format": "delta",
        "base_location": "s3://w/events",
        "doc": "clicks",
        "properties": {"owner": "data-eng"},
    }


def _body() -> dict[str, Any]:
    """Return the JSON body the routes answer with for ``_fields()``."""
    return {**_fields(), "namespace": ["retail"]}


def test_get_generic_table_returns_its_fields():
    """Get returns format, base location, doc and properties."""
    stub = StubUseCase(GetGenericTableUseCaseOutput(**_fields()))

    response = build_client(get_generic_table=stub).get(f"{BASE}/events")

    assert (response.status_code, response.json()) == (200, _body())
    assert stub.requests == [GetGenericTableUseCaseInput(catalog="sales", namespace=("retail",), name="events")]


def test_get_generic_table_without_location_and_doc_has_nulls():
    """An absent base location and doc are null."""
    fields = _fields()
    fields["base_location"] = None
    fields["doc"] = None

    response = build_client(get_generic_table=StubUseCase(GetGenericTableUseCaseOutput(**fields))).get(f"{BASE}/events")

    assert (response.json()["base_location"], response.json()["doc"]) == (None, None)


def test_get_unknown_generic_table_returns_404():
    """A missing generic table is a 404 with the message."""
    client = build_client(get_generic_table=StubUseCase(error=NotFoundError("generic table events not found")))

    response = client.get(f"{BASE}/events")

    assert (response.status_code, response.json()) == (404, {"detail": "generic table events not found"})


def test_generic_table_route_splits_the_namespace_on_the_unit_separator():
    """``a%1Fb.c`` in the path is the parts a and b.c."""
    stub = StubUseCase(GetGenericTableUseCaseOutput(**_fields()))

    build_client(get_generic_table=stub).get("/v1/catalogs/sales/namespaces/a%1Fb.c/generic-tables/events")

    assert stub.requests == [GetGenericTableUseCaseInput(catalog="sales", namespace=("a", "b.c"), name="events")]


def test_list_generic_tables():
    """Listing returns the identifiers."""
    stub = StubUseCase(
        ListGenericTablesUseCaseOutput(
            items=(ListGenericTablesUseCaseOutput.GenericTable(catalog="sales", namespace=("retail",), name="events"),)
        )
    )

    response = build_client(list_generic_tables=stub).get(BASE)

    assert response.json() == [{"catalog": "sales", "namespace": ["retail"], "name": "events"}]
    assert stub.requests == [ListGenericTablesUseCaseInput(catalog="sales", namespace=("retail",))]


def test_create_generic_table_returns_201_and_passes_the_form():
    """Create passes name, format, base location, doc and properties."""
    stub = StubUseCase(CreateGenericTableUseCaseOutput(**_fields()))

    response = build_client(create_generic_table=stub).post(
        BASE,
        json={
            "name": "events",
            "format": "delta",
            "base_location": "s3://w/events",
            "doc": "clicks",
            "properties": {"owner": "data-eng"},
        },
    )

    assert (response.status_code, response.json()) == (201, _body())
    assert stub.requests == [
        CreateGenericTableUseCaseInput(
            catalog="sales",
            namespace=("retail",),
            name="events",
            format="delta",
            base_location="s3://w/events",
            doc="clicks",
            properties={"owner": "data-eng"},
        )
    ]


def test_create_generic_table_needs_a_format_and_rejects_unknown_fields():
    """A body without a format, or with a field the form does not have, is refused."""
    stub = StubUseCase()
    client = build_client(create_generic_table=stub)

    assert client.post(BASE, json={"name": "events"}).status_code == 422
    assert client.post(BASE, json={"name": "events", "format": "delta", "schema": []}).status_code == 422
    assert stub.requests == []


def test_create_generic_table_conflict_is_409():
    """A taken name is a 409."""
    client = build_client(create_generic_table=StubUseCase(error=ConflictError("exists")))

    response = client.post(BASE, json={"name": "events", "format": "delta"})

    assert (response.status_code, response.json()) == (409, {"detail": "exists"})


def test_delete_generic_table_returns_204():
    """Delete returns 204 with no body."""
    stub = StubUseCase(DeleteGenericTableUseCaseOutput())

    response = build_client(delete_generic_table=stub).delete(f"{BASE}/events")

    assert (response.status_code, response.content) == (204, b"")
    assert stub.requests == [DeleteGenericTableUseCaseInput(catalog="sales", namespace=("retail",), name="events")]


def test_blank_generic_table_name_answers_422_with_the_reason():
    """A blank generic table name in the path answers 422 with the id rule's text, through the real use case."""
    client = build_client(get_generic_table=GetGenericTableService(InMemoryGenericTablesRepo()))

    response = client.get(f"{BASE}/%20")

    assert (response.status_code, response.json()) == (422, {"detail": "generic table name must not be blank"})
