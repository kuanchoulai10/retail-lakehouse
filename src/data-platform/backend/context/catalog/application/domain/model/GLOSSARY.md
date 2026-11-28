# Catalog

Shows and changes what the **Catalog service** holds: catalogs, namespaces, tables, generic tables and views. The **Catalog service** is the source of truth; this context keeps nothing of its own.

## Language

**Catalog service**:
The service that keeps every **Catalog** and everything in it, and is the source of truth for what exists.
_Avoid_: Catalog (for the service), Polaris (outside adapters)

**Catalog**:
A named container of **Namespaces**, such as `iceberg`.
_Avoid_: Warehouse, prefix

**Catalog object**:
Something a **Catalog** holds, or the **Catalog** itself. Each has a type: catalog, namespace, table, generic table, view, and later others such as functions.
_Avoid_: Entity, data asset

**Namespace**:
A named group inside a **Catalog** that holds **Tables**, **Generic tables**, **Views** and other **Namespaces**.
_Avoid_: Schema, database

**Level**:
One name in a **Namespace**'s path. A namespace nested two deep has two levels.
_Avoid_: Part, segment

**Table**:
An Iceberg table. A table is identified for good by its UUID; its name can change.
_Avoid_: Iceberg table (when unambiguous)

**Generic table**:
A non-Iceberg table that the **Catalog service** registers by its format and location. It is never called a **Table**.
_Avoid_: Table, external table

**View**:
An Iceberg view: a stored query with its versions.

**Property reference**:
The list of known Iceberg table properties with their defaults and meanings, used to show a **Table**'s properties.
_Avoid_: Catalogue, property catalog
