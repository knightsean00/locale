# db

Postgres (PostGIS, pg_trgm) schema for the pipeline and API.

- `migrations/`: numbered SQL migrations, applied with goose. Add a new numbered file for every schema change; do not edit applied ones.
- `queries/`: reserved for SQL query files; empty for now.

Targets: `make db-up`, `db-down`, `migrate`, `migrate-down`, `migrate-status`, `psql`.

Warning: `make check-sql` runs `make db-reset`, which does `docker compose down -v` and wipes the database volume before re-migrating. Do not run it while anything else is using the database.
