# 19. The catalog holds its scan record

Date: 2026-11-28

Status: Accepted. Not implemented yet (see `docs/agents/known-follow-ups.md`).

## Context

Table maintenance has two aggregates keyed by the same catalog name. `Catalog` holds the catalog's discovery and maintenance policies, and a person changes it by attaching and detaching. `CatalogDiscovery` records when a **Catalog scan** last completed and why the last one failed, and discovery writes it in the background. Both describe the same catalog object, so a reader meets two names for one thing, and "catalog discovery" reads like the catalog's discovery settings rather than a record of its scans.

A `Catalog` row exists today only while the catalog itself holds a policy. A catalog scanned because a namespace or a table inside it holds a discovery policy has a `CatalogDiscovery` row and no `Catalog` row.

## Considered options

1. Keep both aggregates, and only rename `CatalogDiscovery` in the language (Catalog scan record).
2. Fold the scan record into `Catalog` as ordinary fields, saved with the aggregate's optimistic lock.
3. Fold the scan record into `Catalog` as observation fields, written by a narrow write that neither checks nor moves the version.

## Decision

Option 3. `CatalogDiscovery` goes. `Catalog` gains the time its last **Catalog scan** completed and its last scan failure, with the rules `CatalogDiscovery` enforces today: the completed time never moves back, an older failure never replaces a newer one, and a failure is current only while it is newer than the last completed scan.

The scan writes these fields through a narrow repository write, as `Table.last_committed_at` is written today. The write neither checks nor moves the version, so a scan never makes a person's attach fail with a lost race, and an attach never discards a scan's record. Option 2 was rejected for exactly that race: the scan writes on every catalog on every round, while attaches are rare, so they would lose races to each other for no reason.

Every scanned catalog has a `Catalog` record, and a scan creates one when none exists. So a `Catalog` record no longer implies that the catalog holds a policy.
