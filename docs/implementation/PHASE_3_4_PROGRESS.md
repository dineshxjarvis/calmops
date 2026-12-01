# CalmOps Phase 3.4 Progress

Last updated: 2026-11-26

This tracker records completed infrastructure and Service, Incident, and
Evidence API work.

## Status summary

| Task ID | Description | Status |
| --- | --- | --- |
| P3.4.1-01 | Inspect backend, verify infrastructure, and prepare architecture proposal | COMPLETED |
| P3.4.1-02 | Align pg8000 and declare test dependencies | COMPLETED |
| P3.4.1-03 | Create isolated test database and prepare its schema | COMPLETED |
| P3.4.2-01 | Service CRUD APIs and list filters | COMPLETED |
| P3.4.2-02 | Incident create, list, and retrieve APIs | COMPLETED |
| P3.4.2-03 | Attach and retrieve incident evidence | COMPLETED |
| P3.4.2-04 | PostgreSQL integration tests | COMPLETED |

## P3.4.1-01 - Inspection and architecture proposal

- **Description:** Inspect the existing backend and database, verify current
  framework patterns, and propose the Phase 3.4 API and implementation sequence.
- **Status:** COMPLETED (inspection and proposal only; implementation awaits
  approval).
- **Files involved:** `backend/app/main.py`; `backend/app/core/config.py`;
  `backend/app/core/database.py`; `backend/app/models/`; `backend/requirements.txt`;
  `backend/alembic.ini`; `backend/migrations/`; `backend/Dockerfile`;
  `backend/.env.example`; `.github/copilot-instructions.md`;
  `docs/implementation/PHASE_3_4_PROGRESS.md`.
- **MCP tools used:** Context7 `resolve-library-id` for FastAPI, Pydantic,
  SQLAlchemy, and Alembic; Context7 `query-docs` for FastAPI routing and
  response models, SQLAlchemy 2.x queries and relationships, and Pydantic v2
  ORM validation; PostgreSQL MCP `db_context` (public schema) and read-only
  `query` (Alembic revision). Exa and Sentry were not needed for this inspection.
- **Verification method:** Read backend source/configuration and migration
  history; inspect live public-schema DDL through the read-only PostgreSQL MCP
  profile; query `public.alembic_version`; compare actual files and installed
  root-venv runtime with the supplied project assumptions.
- **Test results:** No tests run. This task made no application-code changes;
  no application test files currently exist.
- **Blockers / remaining issues:** Approval is required before implementation.
  At the time of this inspection, the repository configured
  `postgresql+psycopg` and the test dependencies were not declared. These
  prerequisites are tracked and updated in P3.4.1-02 below.

## P3.4.1-02 - Driver and test dependency alignment

- **Description:** Declare pg8000 and the test client/runner dependencies,
  align the default, example, and local database URLs, and verify them in the
  root virtual environment.
- **Status:** COMPLETED.
- **Files involved:** `backend/requirements.txt`;
  `backend/app/core/config.py`; `backend/.env.example`;
  `backend/.env`; `.github/copilot-instructions.md`.
  `backend/app/core/database.py` was inspected and left unchanged because it
  passes the configured URL to SQLAlchemy without hard-coding a driver.
- **MCP tools used:** Context7 documentation lookup for SQLAlchemy's
  `postgresql+pg8000` URL format and FastAPI's HTTPX testing client.
- **Verification method:** Inspect dependency declarations and URL schemes;
  import SQLAlchemy, pg8000, pytest, and HTTPX from the root `.venv`; inspect
  the configured SQLAlchemy engine dialect; connect through the updated local
  configuration and execute `SELECT 1`.
- **Test results:** `pytest 9.2.0`, `httpx 0.28.1`, SQLAlchemy `2.1.9`, and
  pg8000 `1.31.6` import successfully. Default engine dialect is
  `postgresql+pg8000`. Manifest checks passed: pg8000, pytest, and HTTPX are
  declared, and psycopg is not declared. The local `.env` change was limited
  to the URL driver prefix; its credentials were not printed. The pg8000
  `SELECT 1` connection passed. No application tests were run because the
  backend currently has no test source files.
- **Blockers / remaining issues:** None for this prerequisite. The root
  virtual environment is Python 3.12.10 rather than the documented Python
  3.11.

## P3.4.1-03 - Isolated test database

- **Description:** Create a dedicated least-privilege test login and
  `calmops_test` database, then apply the existing Alembic migrations only to
  that database.
- **Status:** COMPLETED.
- **Files involved:** No application or migration files changed. Credentials
  must remain outside source control.
- **MCP tools used:** PostgreSQL MCP read-only queries verified development
  privileges and revision. The test database was verified through pg8000
  read-only queries because the configured MCP profile lacks CONNECT to
  `calmops_test`.
- **Verification method:** Assert the pg8000 connection's current database
  and role before invoking Alembic; apply the existing upgrade only after that
  assertion; query the test revision and table list; use read-only PostgreSQL
  checks for development privileges/revision; verify HBA rejection over local
  socket and IPv4 TCP.
- **Test results:** The `calmops_test_rw` role and `calmops_test` database
  were created with the approved SQL. The role is not superuser and cannot
  create databases/roles; it owns `calmops_test`. Read-only checks show no
  effective CREATE or table INSERT/UPDATE/DELETE privileges for that role in
  `calmops`; the approved HBA rules now reject the test role from `calmops`
  over local sockets and IPv4 TCP, while development database/schema CREATE
  and application-table INSERT/UPDATE/DELETE privileges remain false. The
  active HBA rules parsed without errors after reload. pg8000 connected to
  `calmops_test` as `calmops_test_rw`; the existing Alembic upgrade completed
  there at revision `59ebb7a59cce`. The `services`, `incidents`, and `evidence`
  tables exist. A post-migration read-only check confirmed the development
  database remains at revision `59ebb7a59cce`; no development schema or data
  was changed. The connection URL was used only in the current process and was
  not written to the local environment file or source control.
- **Blockers / remaining issues:** None for database preparation. The test URL
  is stored outside the repository at
  `%LOCALAPPDATA%\CalmOps\calmops-test.env`; it is not tracked by source control.

## P3.4.2-01 - Service API

- **Description:** Implement service registration, listing, retrieval, partial
  update, explicit deactivation, and optional listing filters.
- **Status:** COMPLETED.
- **Files involved:** `backend/app/api/v1/services.py`;
  `backend/app/schemas/service.py`; `backend/app/repositories/service.py`;
  `backend/app/services/service.py`; `backend/app/tests/conftest.py`;
  `backend/app/tests/test_services_api.py`; `backend/app/main.py`;
  `backend/requirements.txt`.
- **MCP tools used:** Context7 documentation lookup for FastAPI routing,
  optional query parameters, SQLAlchemy filtering, and Starlette TestClient
  compatibility;
  PostgreSQL MCP `db_context` with the read-only profile to inspect the live
  `public.services` table and unique indexes; Pylance MCP runtime snippet to
  verify the external test URL targets `calmops_test` as `calmops_test_rw`
  without printing its secret. Sentry and Exa were not needed.
- **Verification method:** Run the focused suite with the root `.venv`:
  `python -m pytest app\tests\test_services_api.py -q` from `backend`;
  compile backend sources with `python -m compileall -q app`; verify the live
  service table and unique indexes through read-only PostgreSQL MCP inspection.
  The fixture validates the pg8000 URL's database and role, binds the app
  engine to the isolated test URL before importing the app, and checks
  `current_database()` and `current_user` before each test's writes.
- **Test results:** The focused PostgreSQL suite passed: 20 passed, no
  warnings. Tests cover create/retrieve, pagination and both filters alone and
  combined, partial update, duplicate conflicts, explicit/idempotent
  deactivation, missing/invalid IDs, request validation, immutable fields,
  uniqueness constraints, OpenAPI, and existing health routes.
  `python -m compileall -q app` passed, and `python -m pip check` reported no
  broken requirements.
- **TestClient compatibility:** Context7 docs and the installed Starlette
  1.10.0 source confirm that `TestClient` prefers `httpx2`; plain `httpx`
  remains supported but deprecated. Added `httpx2>=2,<3` alongside
  `httpx>=0.27,<1` to avoid the warning on current Starlette while retaining
  compatibility with older supported Starlette versions. The suite passed
  without the warning after installing the declared dependency.
- **Environment policy:** Environment values remain non-empty strings up to
  50 characters. The suggested `development`/`staging`/`production`/`test`
  allowlist was not added because the supported values have not been confirmed.
- **Blockers:** None for the Service API. Pylance still reports missing
  dependency imports because its selected interpreter remains the separate
  uv Python 3.11 environment; runtime tests and compilation used the root
  `.venv` (Python 3.12.10).

## P3.4.2-02 - Incident API

- **Description:** Implement incident creation, listing, retrieval, filtering,
  and pagination.
- **Status:** COMPLETED.
- **Files involved:** `backend/app/api/v1/incidents.py`;
  `backend/app/schemas/incident.py`; `backend/app/repositories/incident.py`;
  `backend/app/services/incident.py`; `backend/app/tests/test_incidents_api.py`;
  `backend/app/main.py`; `backend/app/repositories/service.py`;
  `backend/app/services/service.py`.
- **MCP tools used:** Context7 documentation for FastAPI request/response
  handling, Pydantic Literal input/output validation, and SQLAlchemy
  transaction patterns. PostgreSQL MCP read-only `db_context` and `query`
  inspected the existing `incidents` schema and confirmed the development
  connection uses the read-only role. Sentry and Exa were not needed.
- **Verification method:** Run the full suite with the root `.venv` from
  `backend` using `python -m pytest -q`; run `python -m compileall -q app` and
  `python -m pip check`. Tests reuse the shared fixture, which asserts
  `current_database() = calmops_test` and
  `current_user = calmops_test_rw` before writes and rolls back each test.
  Post-test pg8000 read-only verification checked the test database identity,
  revision, and persisted incident count. PostgreSQL MCP read-only checks
  verified the development database identity and revision.
- **Test results:** Full suite passed: 40 passed (20 Service regression tests
  and 20 Incident tests), no warnings. `compileall` passed and `pip check`
  reported no broken requirements. Test DB verification returned
  `calmops_test` / `calmops_test_rw`, revision `59ebb7a59cce`, and zero
  persisted incident rows after test rollback. Read-only PostgreSQL MCP
  verification returned `calmops` / `calmops_mcp_ro`, revision
  `59ebb7a59cce`, and zero development incident rows.
- **Incident value policy:** User-approved severity values are `low`, `medium`,
  `high`, and `critical`; status values are `open`, `acknowledged`,
  `investigating`, `resolved`, and `closed`. Creation now accepts only `open`;
  other status values return 422. Responses and listing filters validate/use
  the full approved severity and status sets. `medium` and `open` remain
  defaults. Status transitions and `resolved_at` updates are deferred until
  lifecycle operations are implemented.
- **Blockers / remaining issues:** No Incident API blockers. Pylance still
  reports missing imports because its selected interpreter remains the
  separate uv Python 3.11 environment; compile and runtime verification used
  the root `.venv` (Python 3.12.10). Evidence API implementation is tracked
  under P3.4.2-03 below.

## P3.4.2-03 - Evidence API

- **Description:** Attach evidence to incidents and retrieve evidence for an
  incident.
- **Status:** COMPLETED.
- **Files involved:** `backend/app/api/v1/evidence.py`;
  `backend/app/schemas/evidence.py`;
  `backend/app/repositories/evidence.py`;
  `backend/app/services/evidence.py`;
  `backend/app/tests/test_evidence_api.py`; `backend/app/main.py`.
- **Implementation:** Added paginated evidence retrieval, deterministic
  ordering, parent-incident existence checks, and safe FK error mapping.
  Input schemas forbid extra/server-managed fields, bound required strings and
  content, and validate bounded JSON-compatible metadata. No migrations,
  arbitrary uploads, deletion, or modification operations were added.
- **MCP tools used:** Context7 `context7-resolve-library-id` for FastAPI,
  Pydantic, and SQLAlchemy; Context7 `context7-query-docs` for routing and
  response models, Pydantic input/ORM/JSON validation, and SQLAlchemy
  transactions and deterministic pagination. PostgreSQL MCP
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_db_context` (public
  tables and indexes), and `postgres-postgres_mcp_query` (read-only database
  identity, revision, and evidence-row verification). Pylance
  `pylance-mcp-server-pylanceFileSyntaxErrors` checked the new Python files.
  Sentry and Exa were not used.
- **Verification method:** From `backend` using the root `.venv`, run
  `python -m pytest -q`, `python -m compileall -q app`, and
  `python -m pip check`. The shared fixture asserts
  `current_database() = calmops_test` and
  `current_user = calmops_test_rw` before test writes, and rolls back its
  outer transaction. Post-test pg8000 verification checked the test database
  identity, revision, and application-table row counts. PostgreSQL MCP checks
  used only the read-only `calmops-readonly` profile.
- **Test results:** Full suite passed: 64 tests (20 Service, 20 Incident, and
  24 Evidence), no warnings. `compileall` passed and `pip check` reported no
  broken requirements. The test database verified as
  `calmops_test` / `calmops_test_rw`, revision `59ebb7a59cce`, with zero
  persisted service, incident, or evidence rows. Read-only PostgreSQL MCP
  verification returned `calmops` / `calmops_mcp_ro`, revision
  `59ebb7a59cce`, and zero evidence rows.
- **Blockers:** None for Evidence attachment and retrieval.

## P3.4.2-04 - Integration tests

- **Description:** Add PostgreSQL-backed API tests for successful and invalid
  requests, missing records, UUID validation, uniqueness, and foreign keys
  across the full Phase 3.4 API scope.
- **Status:** COMPLETED.
- **Files involved:** `backend/app/tests/conftest.py`;
  `backend/app/tests/test_services_api.py`;
  `backend/app/tests/test_incidents_api.py`;
  `backend/app/tests/test_evidence_api.py`; testing dependencies are declared in
  `backend/requirements.txt`.
- **MCP tools used:** PostgreSQL MCP read-only schema inspection and
  verification; Context7 documentation for SQLAlchemy transaction/savepoint
  testing.
- **Verification method:** Service and Incident integration suites use the
  isolated `calmops_test` database with the `calmops_test_rw` role, assert
  identity before writes, and roll each test back. Do not run writes through
  the read-only `calmops-local` profile or against development data.
- **Test results:** Service, Incident, and Evidence API suites: 64 passed
  together. Test database identity was verified and test rows were rolled
  back.
- **Blockers:** None.
