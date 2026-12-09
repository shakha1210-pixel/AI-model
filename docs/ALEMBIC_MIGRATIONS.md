# Alembic database migrations

## Status

Alembic is introduced as a controlled migration foundation. The API does not
run migrations automatically. The existing `init_db()` startup behavior is
left unchanged in this release to avoid an unreviewed production cutover.

The initial revision creates the current schema only on an empty database.
It deliberately refuses to run against any existing unversioned schema.
This protects existing SQLite/PostgreSQL data from accidental table collisions
or an incorrect baseline.

## Fresh database

Install requirements, set `DATABASE_URL`, then run:

```bash
alembic upgrade head
alembic current
alembic check
```

For a disposable local database, inspect generated SQL first with:

```bash
alembic upgrade head --sql
```

## Existing databases — important

Do not run `alembic upgrade head` on an existing database that has no
`alembic_version` table. The initial revision intentionally stops if it finds
application tables. Do not bypass that guard with `stamp head`.

Before adoption:

1. Take a backup and verify that it can be restored.
2. Inspect the real schema, indexes, constraints, nullability, and data.
3. Compare the physical schema with the exact revision being adopted.
4. Reconcile any drift with a reviewed migration or a documented repair.
5. Only then perform an explicit, reviewed baseline-stamp operation.

A dedicated legacy-adoption command and representative production-schema
fixtures are still required before the app can switch away from `create_all()`.
Until that work is complete, keep the existing startup path unchanged.

## Release discipline

- Run migrations once as a release step, not from every API worker.
- Record the before/after revision and retain a verified backup.
- Test fresh installs and representative legacy SQLite copies in CI.
- PostgreSQL is not declared production-ready by this change; driver,
  concurrency, backup/restore, and real PostgreSQL migration coverage remain
  separate work.
- Never enable code execution or add sandbox job tables as part of this
  migration-foundation change.
