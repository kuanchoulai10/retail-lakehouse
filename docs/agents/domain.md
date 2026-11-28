# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

This repo is **multi-context**: one glossary per bounded context under `src/data-platform/backend/context/`.

## Before exploring, read these

- **`GLOSSARY-MAP.md`** at the repo root: it lists the contexts and points at one `GLOSSARY.md` per context. Read each one relevant to the topic.
- **Each context's `GLOSSARY.md`** lives in its domain model package, next to the aggregates: `src/data-platform/backend/context/<context>/application/domain/model/GLOSSARY.md`. Domain modeling happens there.
- **`docs/adr/`**: read the ADRs that touch the area you're about to work in. All ADRs live here (system-wide and context-specific). There is no per-context `docs/adr/`.

If any of these files don't exist, **proceed silently**. Don't flag their absence, and don't suggest creating them upfront. The `/domain-modeling` skill creates a context's `GLOSSARY.md` lazily, when its first term is resolved.

## File structure

```
/
├── GLOSSARY-MAP.md
├── docs/adr/                                        ← all ADRs
└── src/data-platform/backend/context/
    ├── table_maintenance/application/domain/model/
    │   └── GLOSSARY.md
    └── catalog/application/domain/model/
        └── GLOSSARY.md
```

## Pick the right context

`Catalog`, `Namespace` and `Table` exist in both contexts and mean different things (see `GLOSSARY-MAP.md`). Infer the context from the code you're touching. If the topic is unclear, ask which context is meant. Never merge the two meanings into one term.

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as that context's `GLOSSARY.md` defines it. Don't drift to synonyms the glossary explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-0005 (bounded contexts), but worth reopening because…_
