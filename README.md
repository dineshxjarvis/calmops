# CalmOps

## 1. Connect the four MCP servers in VS Code

This project uses the native Copilot MCP format in the workspace-root
[`.mcp.json`](./.mcp.json) file.
It does not use the older VS Code editor-managed `.vscode/mcp.json` format.

| MCP server | When Copilot should use it |
| --- | --- |
| Context7 | Before implementing or changing framework/library-specific code, retrieve current documentation. |
| Sentry | Investigate application exceptions, stack traces, and runtime failures after connecting and authorizing Sentry. |
| PostgreSQL | Inspect tables, columns, indexes, constraints, and verify database state. |
| Exa | Search the web and fetch current external information when research is needed. |

### Setup

1. Open this repository as a workspace in VS Code and select the **Copilot**
   harness. The workspace-root `.mcp.json` is available to Copilot sessions.
2. Ensure Node.js 22 or newer and npm are installed; VS Code uses `npx` to
   launch Microsoft's PostgreSQL MCP server.
3. In Copilot's **MCP Servers** customization, start or authenticate Context7,
   Sentry, and Exa as prompted. Sentry uses OAuth; Context7 may offer
   authentication, and Exa supports keyless use with service limits.
4. Start infrastructure using the approved identities:
   - After cutover, start the retained TimescaleDB container with
     `docker start calmops-timescale-glibc-candidate`. This reuses the existing
     container and volume; do not recreate it to change its name or port.
   - Redis configuration changes are approval-gated. Do not run Compose for
     the development Redis service until its protected credentials, volume
     backup, downtime and rollback procedure have been reviewed and explicitly
     approved.
   - Do not start the legacy `calmops-postgres` service during normal
     TimescaleDB operation. Starting it is reserved for an explicitly approved
     rollback or read-only verification.
   - The legacy Compose service requires
     `CALMOPS_LEGACY_POSTGRES_PASSWORD` from the shell or a private environment
     file; it must never be committed or placed in Compose source.
5. Configure `backend\.env` from the protected private configuration using
   [backend/.env.example](./backend/.env.example) as the non-secret template.
   The application target is `127.0.0.1:5434` with `calmops_app_rw`;
   migrations use the separate `MIGRATION_DATABASE_URL` and
   `calmops_migrator`; tests use
   `CALMOPS_TEST_DATABASE_URL` with `calmops_test_rw` on `calmops_test`.
   Redis Streams remains disabled until `REDIS_ENABLED=true` and the
   `calmops_app` ACL password file created by
   `infrastructure\redis\provision-credentials.ps1` is available. The Redis
   password stays in protected local configuration, not in this file or a
   Redis URL.
   Keep actual passwords out of the repository. Run the application from the
   backend directory so its `.env` loading is deterministic:
   `Set-Location backend`
   `..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
   After an approved cutover, run
   `.\infrastructure\timescaledb\verify-readiness.ps1 -SchemaStage Telemetry -PostCutover`
    to verify normal operational readiness without connecting to the legacy
    database. `Telemetry` is the normal stage because both permanent databases
    are frozen at revision `3c8d9f4e6a10`. Use `-SchemaStage Base` only for
    historical/pre-migration `59ebb7a59cce` validation. The stage is never inferred
   from the observed revision. The operational wrapper invokes the selected
   stage against both permanent databases, so `calmops` and `calmops_test` must
   both be at the expected revision for that stage before the wrapper is considered
   operationally ready. Historical
   cutover data parity is a separate rollback gate and is not required to remain
   unchanged during ordinary post-cutover operation.
   Both permanent databases are now frozen at Alembic revision
   `3c8d9f4e6a10`: development preserves `1/1/1` services/incidents/evidence,
   and permanent test remains empty.
6. Before querying PostgreSQL, create a saved read-only connection profile using the
   Microsoft server's connection tools or CLI. Use a dedicated PostgreSQL role
   with read-only database privileges as `calmops_mcp_ro` (not the development
   container's `calmops` superuser). Point the active candidate profile to
   `127.0.0.1:5434`. For a local database, add its profile without putting
   the password in the URI:
   `npx -y @microsoft/postgres-mcp connection add calmops-timescale-readonly "host=127.0.0.1 port=5434 user=calmops_mcp_ro dbname=calmops" --access-mode ro`
   Then store its password in the OS keyring with
   `npx -y @microsoft/postgres-mcp connection set-password calmops-timescale-readonly`. The server's
   `run` command does not embed database credentials in `.mcp.json`.
7. Verify each connection with a low-impact request in Copilot Chat - for example,
   ask Context7 for a library API reference, Sentry for recent project errors,
   PostgreSQL to list schemas, and Exa to search for a current topic.

The MCP configuration contains no database password or API key. Keep database
credentials in the OS keyring, and use a dedicated read-only role for inspection.

## Redis Streams test instance

The Redis integration tests use only the isolated `calmops-redis-test`
container at `127.0.0.1:6380`, with its own named volume and network. Provision
its protected ACL/password files with
`.\infrastructure\redis\provision-credentials.ps1 -Environment Test`, then
start only that service:

```powershell
$redisTestEnv = Join-Path $env:LOCALAPPDATA 'CalmOps\redis\test\compose.env'
docker compose --env-file $redisTestEnv -f infrastructure\docker-compose.redis-test.yml -p calmops-redis-test up -d redis-test
$env:CALMOPS_REDIS_TEST_PASSWORD_FILE = Join-Path $env:LOCALAPPDATA 'CalmOps\redis\test\app-password.txt'
$env:CALMOPS_REDIS_TEST_ADMIN_PASSWORD_FILE = Join-Path $env:LOCALAPPDATA 'CalmOps\redis\test\admin-password.txt'
Set-Location backend
..\.venv\Scripts\python.exe -m pytest tests\test_redis_streams.py
```

The graceful-restart test restarts only this test container. It does not test
crash durability or imply zero event loss; PostgreSQL remains the system of
record. Do not use `FLUSHALL` or `FLUSHDB` against development Redis.