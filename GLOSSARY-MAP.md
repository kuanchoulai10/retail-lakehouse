# Glossary Map

The backend has one glossary per bounded context (ADR 0005). Each glossary sits next to the aggregates it names, in the context's domain model package. A glossary file is created when its first term is resolved, so a link below may not exist yet.

## Contexts

- [Table maintenance](./src/data-platform/backend/context/table_maintenance/application/domain/model/GLOSSARY.md): schedules Iceberg maintenance (compaction, snapshot expiry) and discovers tables. Our database is the source of truth.
- [Catalog](./src/data-platform/backend/context/catalog/application/domain/model/GLOSSARY.md): catalogs, namespaces, tables, generic tables and views. Polaris is the source of truth.

## Relationships

- **Both conform to Polaris, not to each other**: Polaris is the source of truth for what exists, and maintenance follows it (ADR 0003). Today neither context calls the other; each reads Polaris on its own. If one ever uses the other, it does so through its own outbound adapter, as an anti-corruption layer (ADR 0005).
- **Same words, different models**: both contexts have a `Catalog`, a `Namespace` and a `Table`. Maintenance's `Catalog` and `Namespace` hold discovery and maintenance policies (ADR 0018), and its `Table` holds maintenance state. They are linked to the catalog context's objects by identifier values, not shared classes: the Iceberg table UUID for tables (ADR 0014), and the path (catalog name, namespace levels) for catalogs and namespaces.
