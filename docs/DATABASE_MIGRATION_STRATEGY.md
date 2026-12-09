# Database Migration Strategy

Status: **Preparation guidance — no migration framework or schema change is introduced by this document.**

This plan is required before adding persistent sandbox jobs or other security-sensitive tables. It is based on the current repository implementation and should be reviewed before any migration is executed against a production database.

## 1. Current repository behavior

The current `database.py`:

- Builds a SQLAlchemy engine from `DATABASE_URL` (defaulting to a local SQLite file).
- Defines tables through SQLAlchemy `DeclarativeBase` models.
- Runs `Base.metadata.create_all(bind=engine)` from `init_db()`.
- Then runs a small hand-written compatibility migration for `sessions.project_id`, `users.terms_accepted_at`, and `users.email_verified`.

SQLAlchemy `create_all` creates missing tables; it does not evolve existing tables to match changed model definitions. The hand-written `ALTER TABLE` statements are therefore not a general schema-versioning system. There is currently no Alembic migration history in the repository.

Do not treat successful application startup or the existence of a model class as proof that every deployed database has the intended schema.

## 2. Recommended migration framework

Adopt Alembic as the single schema migration system before introducing the sandbox job tables.

- Add Alembic as a pinned/controlled dependency and commit its configuration.
- Configure Alembic to import the repository's SQLAlchemy `Base.metadata` and use the same database URL resolution as the application without logging credentials.
- Keep migration files in a conventional `alembic/versions/` directory.
- Give every revision a unique revision ID, a descriptive purpose, and a tested `upgrade()` and `downgrade()` where downgrade is safe.
- Keep migrations deterministic and independent of application startup side effects.
- Do not run schema upgrades automatically from every API process at startup. Run them as a deliberate, single deployment/release step with a backup and rollback plan.

Avoid a second, competing collection of ad-hoc schema alterations. Once a safe Alembic baseline exists, remove or retire the corresponding manual alterations in a separately tested change.

## 3. Existing database adoption

Existing installations may already have tables created by `create_all` and the manual alterations described above. Do not blindly run an initial migration against them.

For each deployment database:

1. Take and verify a restorable backup.
2. Inspect the actual schema, indexes, constraints, nullability, and data types.
3. Compare it against the exact SQLAlchemy metadata and the proposed baseline.
4. Identify databases with missing, extra, or partially applied columns.
5. Prepare an explicit adoption procedure for each supported database state.
6. Only stamp a database at the baseline revision after verifying that its physical schema matches that baseline.
7. If it does not match, apply a reviewed reconciliation migration or a documented manual repair before stamping.

Never use Alembic `stamp head` as a shortcut to conceal schema drift. Test the adoption procedure against copies of representative old SQLite databases and any supported PostgreSQL database before production use.

## 4. Sandbox job schema requirements

The future job model must be introduced through a versioned migration, not by relying solely on `create_all`.

At minimum, review:

- Primary key and unique constraints for opaque job IDs and owner-scoped idempotency.
- Foreign key from the owner field to `users.id`, with an explicit deletion/retention policy.
- Bounded state, protocol version, language/profile, timestamps, lease generation, and attempt count.
- Indexes for owner/job lookup, queued-job selection, expiry cleanup, and lease recovery.
- Uniqueness and transaction semantics needed for atomic idempotency and worker claims.
- Source and result storage references, hashes, byte lengths, and retention metadata.
- Whether payload bytes belong in the relational database or a separately secured object store.

Do not put user IDs or ownership claims in queue messages as a substitute for database authorization. Do not add queue wiring in the same change as an unreviewed schema migration.

## 5. SQLite and PostgreSQL compatibility

The current engine setup explicitly configures SQLite's `check_same_thread=False` and otherwise uses SQLAlchemy's default engine behavior. A future migration must not assume SQLite and PostgreSQL have identical DDL or locking semantics.

- Run migration tests against the SQLite version used in CI.
- If PostgreSQL is a supported deployment target, add and test its DB driver and run migration tests against an actual supported PostgreSQL version before documenting it as supported.
- Test transactional DDL assumptions, foreign keys, index creation, uniqueness races, and atomic claim/update queries on each supported database.
- SQLite deployments must account for persistent storage and single-instance write/locking limits; do not infer horizontal scalability from using SQLAlchemy.
- Do not claim PostgreSQL production readiness until driver, migrations, backup/restore, and CI coverage exist.

## 6. Deployment and operational controls

Every schema release should include:

1. A verified pre-migration backup and restore check.
2. A migration dry run / SQL review where supported.
3. A single migration job with a clear release identity.
4. A recorded before/after revision.
5. Health checks against the migrated schema before enabling dependent application behavior.
6. A rollback plan that does not require destructive data loss.
7. Monitoring for migration duration, lock contention, failures, and connection exhaustion.

For additive changes, prefer an expand/contract rollout: add nullable or safely defaulted structures first, deploy compatible application code, backfill in bounded batches if needed, then add stricter constraints in a later revision. Avoid long table locks and unbounded data rewrites in the API startup path.

## 7. Required tests before implementation

- Fresh database upgrade from an empty schema to head.
- Upgrade representative legacy SQLite snapshots to head.
- Upgrade and downgrade behavior for each reversible revision.
- Re-running upgrade is safe and reports the database is current.
- Missing or drifted schema is detected rather than silently stamped.
- Unique idempotency and atomic job-claim behavior under concurrent transactions.
- Foreign-key and cascade/retention behavior.
- SQLite and PostgreSQL migration tests when both are declared supported.
- Backup/restore rehearsal using a copy of a representative database.

## 8. Explicit non-goals

This document does not add Alembic, change `database.py`, create a sandbox job table, provision PostgreSQL, configure Render, add Redis/queue infrastructure, or enable code execution.

The existing sandbox runner remains validation-only and must continue returning `execution_disabled` for valid jobs until the independent isolation and production-readiness gates are satisfied.
