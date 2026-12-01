# locale

## Python

- Before finishing any Python change, run `make typecheck` and `uv run pytest`.
- New and changed code must add no ty diagnostics. Fully annotate new functions.
- Do not grow `ty-baseline.txt`. `make typecheck-baseline` is for shrinking it after fixes, or a deliberate decision.
- Prefer real fixes over ignores. If one is genuinely needed, use `# ty: ignore[rule]` with a reason, never a blanket ignore.
- `src/locale_pipeline/adapters/{ents24,luma,sportas}` and `discovery` must stay clean; they are never baselined.

## Adapters

- Read docs/ADAPTERS.md before building or changing an adapter.

## Operations

- Run one city's harvest at a time: sources share hosts and the Ticketmaster daily quota. `make harvest-all` and `make harvest-cities` hold `var/harvest.lock` and refuse to start while another is running.

## Database

- `make check-sql` runs `make db-reset`, which wipes the database. Do not run it while anything else uses the DB.
