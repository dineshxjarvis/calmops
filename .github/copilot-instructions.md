# CalmOps — GitHub Copilot Project Instructions

## 1. Project identity

Project: CalmOps
Description: Cost- and Risk-Aware AI-Assisted Incident Management and Controlled Recovery Platform.

Current development phase: P3.5.1-08 — final foundation verification and
architecture freeze. P3.5.1-08 is blocked on a version-aware post-migration
readiness contract; do not start P3.5.2 until that gate is resolved.

Backend:
- Python 3.12.10 (verified root .venv)
- FastAPI
- Pydantic
- SQLAlchemy 2.x
- PostgreSQL 17
- pg8000 database driver
- Alembic
- Redis
- pytest

Development environment:
- Windows 11
- VS Code
- PowerShell
- Docker Compose

Project root:
C:\Users\DELL\Desktop\calmops

Backend directory:
C:\Users\DELL\Desktop\calmops\backend

Use the root virtual environment:
.venv

Never switch to backend/.venv.

## 2. Existing verified infrastructure

PostgreSQL/TimescaleDB:
- Active container: calmops-timescale-glibc-candidate
- Host endpoint: 127.0.0.1:5434
- Development database: calmops, PostgreSQL 17.12, TimescaleDB 2.32.1
- Permanent test database: calmops_test; use only protected calmops_test_rw credentials.
- Both permanent databases remain at Alembic revision 59ebb7a59cce.
- Telemetry migration head: 3c8d9f4e6a10; tested only on run-unique disposable databases.
- Legacy calmops-postgres remains stopped. Never start it during normal operation.
- Separate Alpine calmops-timescale-candidate on 127.0.0.1:5433 is not an application target.

Redis:
- Container: calmops-redis
- Port: 6379
- Isolated integration-test container: calmops-redis-test on port 6380.

Existing database tables:
- services
- incidents
- evidence
- alembic_version

Existing SQLAlchemy models:
- app.models.service.Service
- app.models.incident.Incident
- app.models.evidence.Evidence

Approved database URL driver:
postgresql+pg8000

Do not declare or install psycopg. Windows Application Control blocks the
psycopg native extension. The protected local `backend/.env` currently targets
the approved pg8000 development endpoint; never reveal its contents or edit
credentials without explicit approval.

## 3. Mandatory MCP usage

Context7:
- Retrieve current documentation before framework-specific implementation.
- Verify FastAPI, Pydantic and SQLAlchemy APIs.
- Do not assume outdated API patterns.

PostgreSQL MCP:
- Use only the dedicated read-only CalmOps profile.
- Inspect schema and verify database state.
- Never use MCP write tools.
- Never modify schema through MCP.
- Schema changes must use Alembic migrations.

Sentry:
- Use only for actual application runtime exceptions when configured with
  access to the relevant project events.
- Investigate real exceptions and stack traces. Do not invent errors or claim
  Sentry verification without retrieving relevant events.
- Do not claim an issue is fixed until reproduced or tested.

Exa:
- Research external technical references when necessary.
- Prefer official documentation and primary sources.
- Do not copy unverified code from search results.

MCP usage reporting:
- Report the exact MCP tools actually used, not just the server names.
- Never claim a tool was used unless it was invoked during the task.
- Do not perform unnecessary external searches or claim Sentry verification
  without retrieving relevant application events.

If an MCP is unavailable:
- Report the unavailable server.
- Do not pretend it was used.
- Continue only when the missing MCP is not essential.

## 4. Architecture rules

Follow:
- Router → Service → Repository → Database
- Pydantic schemas for API request and response validation.
- SQLAlchemy ORM for persistence.
- Dependency injection for database sessions.
- UUID primary keys.
- UTC-aware timestamps.
- Explicit HTTP status codes.
- Consistent error handling.
- Type hints throughout.

Do not place database queries directly inside route handlers.

Do not expose SQLAlchemy ORM objects directly as API responses.

## 5. Phase 3.4 scope

Implement:

1. Service registration.
2. List services.
3. Retrieve service by ID.
4. Update service.
5. Deactivate service.
6. Create incidents.
7. List and retrieve incidents.
8. Attach evidence to incidents.
9. Retrieve incident evidence.
10. Database integration tests.

Suggested API prefix:
 /api/v1

Suggested routers:
- services
- incidents
- evidence

Suggested directories:
- app/api/v1/
- app/schemas/
- app/services/
- app/repositories/
- app/tests/

Inspect the existing project before creating directories or files.
Do not duplicate existing implementations.

## 6. Safety and security

- Never implement arbitrary shell execution.
- Never expose database passwords in source code.
- Never commit .env files.
- Validate all incoming data.
- Enforce foreign-key relationships.
- Return 404 for nonexistent resources.
- Prevent invalid state transitions.
- Avoid exposing internal exception traces to API clients.
- Do not silently delete services with associated incidents.
- Use deactivation instead of destructive deletion.

## 7. Migration rules

- Never delete the existing migration history.
- Never regenerate the initial migration unnecessarily.
- Never modify an applied migration.
- Use new Alembic revisions for future schema changes.
- Review generated migrations before applying them.
- Never run destructive migrations without explicit approval.

## 8. Testing rules

For every implementation:
- Add unit tests where applicable.
- Add PostgreSQL integration tests.
- Test successful and failed requests.
- Test invalid UUIDs and missing records.
- Test foreign-key constraints.
- Verify API responses.
- Run pytest before declaring completion.

Do not claim tests passed unless they were actually executed.

## 9. Development workflow

For every task:

1. Inspect existing code.
2. Explain the proposed changes.
3. Identify relevant MCP tools.
4. Retrieve documentation when needed.
5. Implement one logical task.
6. Run syntax and type checks.
7. Run relevant tests.
8. Inspect database state using read-only PostgreSQL MCP.
9. Update the progress tracker.
10. Report changed files and actual test results.

Do not implement the entire phase in one uncontrolled operation.

Ask for approval before destructive changes, migrations, or infrastructure
changes. Never apply telemetry revision `3c8d9f4e6a10` to `calmops` or
`calmops_test` without separate explicit approval. The existing readiness SQL
and PowerShell wrapper only validate base revision `59ebb7a59cce`; a tested
post-migration readiness contract is required before any permanent migration.

## 10. Progress reporting

Maintain:
docs/implementation/PHASE_3_5_PROGRESS.md

For every completed task record:
- Task ID
- Feature
- Files changed
- MCP servers used
- Tests executed
- Test results
- Remaining issues
- Completion status

Use these statuses:
NOT STARTED
IN PROGRESS
BLOCKED
COMPLETED

Never mark a task completed without verification.
