# CalmOps Phase 3.5 Progress

Last updated: 2026-12-06

## Status summary

| Task ID | Description | Status |
| --- | --- | --- |
| P3.5.1-01 | Repository and infrastructure readiness audit | COMPLETED |
| P3.5.1-01-R1 | Resume blocked infrastructure verification | COMPLETED |
| P3.5.1-02A | TimescaleDB compatibility and safe migration planning | COMPLETED |
| P3.5.1-02B | Backup, restore and parallel candidate validation | COMPLETED |
| P3.5.1-02B-01 | Isolated TimescaleDB candidate provisioning and locale validation | COMPLETED |
| P3.5.1-02B-01-R1 | Debian/glibc alternative research and decision preparation | COMPLETED |
| P3.5.1-02B-01-R2 | Debian/glibc candidate implementation and runtime validation | COMPLETED |
| P3.5.1-02B-02 | Approved backup, restoration and candidate validation | COMPLETED |
| P3.5.1-02C | TimescaleDB infrastructure integration and automated validation | COMPLETED |
| P3.5.1-02D-01 | Least-privilege database roles and credential security | COMPLETED |
| P3.5.1-02D-01-R1 | Least-privilege implementation resume | COMPLETED |
| P3.5.1-02D-01-R2 | Source-data and schema parity readiness checks | COMPLETED |
| P3.5.1-02D-02 | Final quiesced source synchronization | COMPLETED |
| P3.5.1-02D | Application cutover and rollback readiness | COMPLETED |
| P3.5.1-02D-03 | Controlled TimescaleDB application cutover | COMPLETED |
| P3.5.1-03 | Redis Streams reliability foundation | COMPLETED |
| P3.5.1-04 | Low-level architecture and transaction design | COMPLETED |
| P3.5.1-05 | Telemetry contracts and validation implementation | COMPLETED |
| P3.5.1-06 | Tenant-scoped telemetry persistence foundation | COMPLETED |
| P3.5.1-07 | Deterministic detection algorithm foundation | COMPLETED |
| P3.5.1-08 | Final foundation verification and architecture freeze | COMPLETED |
| P3.5.2-04 | Transactional outbox publisher and retry controls | COMPLETED |
| P3.5.2-05 | Redis consumer and durable processing receipts | COMPLETED |
| P3.5.2-06 | Reconciliation and quarantine | COMPLETED |
| P3.5.2-07 | End-to-end pipeline regression | COMPLETED |
| P3.5.2 | Ingestion-to-processing operational acceptance | BLOCKED |
| P3.5.2-R1 | Reliability corrections and restricted credential provisioning | BLOCKED |

## Approved architecture decisions

- PostgreSQL 17.12 remains the compatibility baseline.
- TimescaleDB is the approved time-series extension.
- Redis Streams is the approved asynchronous delivery mechanism.
- PostgreSQL writes and transactional outbox records must be committed together.
- Delivery is at least once and consumers must be idempotent.
- Telemetry is OpenTelemetry-aligned.
- Detection uses event-time processing, bounded lateness and deterministic correlation.
- Incident lifecycle transitions require explicit state, hysteresis and cooldown rules.
- Evidence bundles and detection receipts must be immutable and reproducible.

## P3.5.1-01 - Repository readiness audit

- **Status:** COMPLETED.
- **Result:** Infrastructure was initially blocked by an unavailable Docker daemon.
- **Verified baseline:** Python 3.12.10, PostgreSQL 17.12, Redis 7.4.12,
  Docker 29.9.3, Alembic 59ebb7a59cce, and 64 passing Phase 3.4 tests.
- **At that checkpoint:** Redis AOF was disabled and TimescaleDB was not
  installed in the source application databases. The isolated candidate state
  is recorded under P3.5.1-02B-01 below.

## P3.5.1-01-R1 - Infrastructure resume audit

- **Status:** COMPLETED.
- **Verified infrastructure:** Existing PostgreSQL and Redis containers are
  healthy and expose ports 5432 and 6379.
- **Verified data state:** Development and test databases contain zero
  application records.
- **Verified test isolation:** The test role targets `calmops_test_rw` and
  `calmops_test`; development writes are denied.
- **Test results:** 64 tests passed in 8.29 seconds; compilation and
  `pip check` passed.

## P3.5.1-02A - TimescaleDB compatibility and migration plan

- **Status:** COMPLETED - preparation and source verification only.
- **Completed preparation:** Official image/release compatibility, licensing,
  and live infrastructure/database/HBA/locale inspection are complete.
  Backup, isolated provisioning, restore, cutover and rollback procedures are
  documented in
  [TIMESCALEDB_MIGRATION_PLAN.md](../architecture/phase_3_5/TIMESCALEDB_MIGRATION_PLAN.md).
- **Initial candidate recommendation (superseded):**
  `timescale/timescaledb:2.32.1-pg17` pinned to its verified Linux/amd64
  digest. The image was later provisioned and found to use Alpine/musl; it is
  not an approved source-data restore target.

## P3.5.1-02B-01 - Isolated candidate provisioning and locale validation

- **Status:** COMPLETED - candidate provisioned and runtime checks recorded.
- **Alpine candidate locale gate:** NOT PASSED. The current migration gate is
  still open; R1 identifies a Debian/glibc alternative, but no replacement
  candidate has been built or runtime-validated.
- **Image:** Pulled only after registry index verification mapped the pinned
  digest `sha256:e49b646d5accd64a9c9f672f314093cfb10476316b45a873d237cdf9ef0fe087`
  to `linux/amd64`. Local image ID matches the pinned digest.
- **Candidate identity:** `calmops-timescale-candidate`, PostgreSQL 17.12,
  TimescaleDB 2.32.1, Alpine Linux 3.24.4/musl 1.2.6, cluster system identifier
  `7712565741704159266`. It is healthy on `127.0.0.1:5433`, using
  `infrastructure_timescale_candidate_data` and
  `calmops-timescale-validation_net`.
- **Extension:** `shared_preload_libraries=timescaledb`; TimescaleDB 2.32.1
  initialized in `postgres` and `template1`. Reported license mode is
  `timescale` (Community/TSL).
- **Locale gate:** Exact UTF8/libc/en_US.utf8 database creation succeeded, but
  the candidate recorded/actual collation versions are null, versus source
  glibc 2.41. Candidate uses musl 1.2.6. Source and candidate comparison
  samples produced different ordering (`alpha`/`Alpha`, accented text,
  service-name punctuation/case and fingerprint-like hex case). Candidate
  service ordering was `Calm-API`, `calm-api`, `calm-api-α`, `calm.api`,
  `calm_api`; source ordering differed. Candidate fingerprint-like values
  ordered `A0FF` before `a0ff`, unlike the source. The candidate's `locale`
  utility was not installed, though the exact database locale could be tested.
  Requires explicit compatibility decision; no locale substitution was made.
- **Connectivity and isolation:** Root `.venv` SQLAlchemy 2.1.9/pg8000 1.31.6
  connected to the candidate. Candidate HBA rules parsed without errors; local
  and loopback rules use trust, while the general host rule uses SCRAM. The
  candidate network contains only this container. The bootstrap role is absent
  from source roles. Its password file is outside the repository with
  restrictive ACLs.
- **Disposable test cleanup:** The explicitly created locale-validation
  database was removed after testing. No disposable test objects remain.
  Hypertable, `time_bucket`, and hypertable-index tests were skipped because
  the locale gate did not pass.
- **Original infrastructure:** PostgreSQL and Redis remain healthy with their
  original image IDs and volumes. No source writes, backup, restore, application
  configuration change, extension installation in application databases,
  migration or cutover occurred.
- **Files:** Created
  [docker-compose.timescale-candidate.yml](../../infrastructure/docker-compose.timescale-candidate.yml);
  updated this tracker and the migration plan.
- **MCP tools:** PostgreSQL MCP
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, and `postgres-postgres_mcp_query` were used
  read-only; profile listing, connection to `calmops-readonly`, and source
  locale/version, text-ordering and role queries all succeeded. Context7, Exa
  and Sentry were not used for this task.
- **Remaining issue at this checkpoint:** Keep the candidate for inspection. Decide
  whether to approve an explicitly validated Debian/glibc-based pinned
  candidate. P3.5.1-02B-02 (source backup and restoration) remains NOT STARTED
  and requires separate approval after the locale decision.
- **Final verdict:** LOCALE DECISION REQUIRED.

## P3.5.1-02B-01-R1 - Debian/glibc alternative research

- **Status:** COMPLETED - research and decision preparation only.
- **Scope:** Official deployment/package research and documentation amendments.
  No image was pulled or built, no new container or volume was created, and no
  source infrastructure, database, application configuration or existing
  Alpine candidate was changed.
- **Recommended validation alternative:** Extend the official amd64
  `postgres:17.12-trixie` image, pinned to manifest
  `sha256:e711be2c7ff64c9eb8883fc87571621be6caa2f943d825a49e5d20ac5b0221d7`,
  with official TimescaleDB Debian 13/PostgreSQL 17 packages version
  `2.32.1~debian13-1712`. Registry metadata identifies the image base as
  Debian `trixie-slim`; package metadata declares PostgreSQL 17 >=17.12 and
  libc6 >=2.38 dependencies. The main package is 76.1 MB compressed / 473 MB
  installed. Tiger Data's general installation guide cautions that retaining
  an existing PostgreSQL installation can cause errors and recommends source
  builds in that case. This is a package-fit recommendation, not a vendor-
  verified container recipe or runtime compatibility proof; the isolated
  package transaction must be inspected before deciding whether binary
  layering is practical.
- **Other alternatives:** The official
  `timescale/timescaledb-ha:pg17.12-ts2.32.1` amd64 manifest was verified as
  `sha256:ec20214eb23b9320ac76e4dae9595874a353092bc67fbbab77d190e798bd88c9`;
  it is Ubuntu-based and includes HA tooling. Source build is feasible but
  brings toolchain and update-maintenance overhead. Accepting Alpine/musl
  collation semantics is not recommended without explicit approval and
  behavior-focused regression tests.
- **Decision:** ALTERNATIVE IDENTIFIED. Option B is recommended for a future
  isolated runtime validation task only. No migration or locale gate is passed.
- **Signing key:** Fingerprints computed from the official Packagecloud
  key bytes: primary
  `1005FB68604CE9B8F6879CF759F18EDF47F24417`; signing subkey
  `0641009A8366FDE4444A7B62E7391C94080429FF`. The subkey ID matches the
  Packagecloud key endpoint identifier.
- **Dockerfile:** Created
  [Dockerfile](../../infrastructure/timescaledb/Dockerfile) with pinned
  fingerprints, package checksums, apt transaction guards, and PostgreSQL /
  glibc version checks. The Compose-supplied fingerprint is required and must
  match the pinned signing-subkey fingerprint. It has not been built or executed.
- **Compose configuration:** Created
  [docker-compose.timescale-glibc.yml](../../infrastructure/docker-compose.timescale-glibc.yml)
  with distinct project/container/volume/network identities, loopback-only
  port 5434, SCRAM initialization, and a private password-file reference. It
  passed `docker compose config --quiet` using a non-secret placeholder path.
  No build or service start occurred; the actual password file was not created.
- **SQL smoke test:** Created
  [smoke-test.sql](../../infrastructure/timescaledb/smoke-test.sql) with
  extension/preload checks, disposable hypertable data, asserted UTC
  `time_bucket` results, and the hypertable unique-index restriction check.
  It was not executed: locale acceptance and candidate provisioning remain
  pending.
- **Pending validation:** Verify package bytes against published checksums;
  inspect the apt transaction; build/pull the isolated candidate only after
  separate approval; verify actual OS/libc/locale and collation
  metadata/order; run disposable TimescaleDB and pg8000 tests only if locale
  validation is acceptable.
- **Files changed:** This tracker,
  [TIMESCALEDB_MIGRATION_PLAN.md](../architecture/phase_3_5/TIMESCALEDB_MIGRATION_PLAN.md),
  [infrastructure/timescaledb/Dockerfile](../../infrastructure/timescaledb/Dockerfile),
  [docker-compose.timescale-glibc.yml](../../infrastructure/docker-compose.timescale-glibc.yml),
  and
  [infrastructure/timescaledb/smoke-test.sql](../../infrastructure/timescaledb/smoke-test.sql).
- **MCP/tools used:** Exa official-source search `exa-web_search_exa`
  (successful searches plus a later rate-limit failure); `functions.web_fetch`
  retrieved Packagecloud Trixie repository configuration, public key,
  TimescaleDB and loader package metadata, and Tiger Data install guidance.
  `functions.powershell` downloaded the public key to a temporary file and
  invoked root `.venv` Python's standard-library OpenPGP fingerprint
  calculation; the temporary file was removed. Docker `buildx imagetools
  inspect` verified registry manifests without pulling images. `docker compose
  config --quiet` validated the isolated Compose configuration with a
  non-secret placeholder path; no build or service start occurred. No
  PostgreSQL MCP, Context7 or Sentry tool was used for this research task.
- **Remaining tasks:** P3.5.1-02B-01-R2 (isolated Debian/glibc candidate
  runtime validation) requires separate approval. P3.5.1-02B-02 remains
  **NOT STARTED**; no backup or restoration is authorized.
- **Final verdict:** ALTERNATIVE IDENTIFIED.

## P3.5.1-02B-01-R2 - Debian/glibc candidate implementation and validation

- **Status:** COMPLETED - isolated candidate built, provisioned and validated.
- **Signing key and packages:** Verified the Packagecloud repository key
  against the publisher GPG page and Timescale's Debian APT issue/maintainer
  record. The built keyring contained exactly the approved primary key and
  signer subkey. Signed APT metadata verification passed. Package version
  `2.32.1~debian13-1712` matched both pinned SHA-256 values. The separately
  printed repository and local-package APT simulations contained only the
  two expected TimescaleDB packages; actual installation changed no
  PostgreSQL, libc or libpq packages. PostgreSQL 17.12 binary and `pg_config`
  paths remained unchanged.
- **Build and candidate:** The pinned `postgres:17.12-trixie` amd64 digest
  was reverified and the image built successfully. Candidate
  `calmops-timescale-glibc-candidate` is healthy on loopback-only port 5434,
  isolated on its own network and volume. Runtime: Debian 13.8, PostgreSQL
  17.12, glibc 2.41, TimescaleDB 2.32.1; system identifier
  `7712579221430718502`.
- **Locale and authentication:** The disposable database matched the source's
  UTF8/libc `en_US.utf8` locale and recorded/actual collation version 2.41.
  Reused case, service-name and fingerprint-like values; the accented set
  `cafe`, `café`, `Cafe`, `Café` was confirmed as the fallback because the
  exact prior accent values were not recorded. Ordering and tested equality
  results matched the read-only source query. The candidate unique index
  allowed distinct case/accent values and rejected an exact duplicate.
  Correct SCRAM credentials worked through pg8000; incorrect credentials were
  rejected with SQLSTATE `28P01`.
- **TimescaleDB smoke test:** The supplied script passed against the
  disposable database: extension 2.32.1, hypertable creation, four synthetic
  samples, correct one-minute buckets and averages 200/400, and rejection of
  an invalid unique index. Inspection showed this release reports SQLSTATE
  `TS103`; the smoke assertion was narrowed to that code. Transaction rollback
  left no schema/hypertable. SQLAlchemy 2.1.9/pg8000 1.31.6 verified
  `SELECT 1`, database/server identity and extension version before cleanup.
  The disposable database and temporary private psql environment file were
  removed. Runtime license mode is `timescale`; no TSL-only feature was used.
- **Original infrastructure:** PostgreSQL, Redis and the Alpine candidate
  remain healthy with their original image IDs and volumes. No source writes,
  backups, restoration, application configuration changes, migrations or
  cutover occurred.
- **Files changed:** Created
  [archive-keyring.gpg](../../infrastructure/timescaledb/archive-keyring.gpg);
  updated [Dockerfile](../../infrastructure/timescaledb/Dockerfile),
  [smoke-test.sql](../../infrastructure/timescaledb/smoke-test.sql), this
  tracker and the
  [migration plan](../architecture/phase_3_5/TIMESCALEDB_MIGRATION_PLAN.md).
  Existing Compose configuration was used unchanged.
- **MCP/tools used:** Exa `exa-web_search_exa` (two successful targeted
  searches); `functions.web_fetch` retrieved Packagecloud GPG guidance and
  Timescale issue/CI records. Unauthenticated Packagecloud API metadata
  requests returned HTTP 401 and were not relied upon. PostgreSQL MCP
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, and `postgres-postgres_mcp_query` were
  used read-only. Source `calmops` metadata, ordering and equality queries
  succeeded (one initial ordering query syntax error was corrected without
  changing data); read-only connection to `calmops_test` was denied by its
  database ACL. Context7 and Sentry were not used.
- **Tests and results:** Docker Compose `config --quiet`, the isolated
  signed-package preflight, `docker compose build`, `docker compose up -d`,
  runtime/version/HBA/locale checks, auth checks, smoke SQL and root `.venv`
  pg8000 checks all passed after the documented SQLSTATE correction. No
  application pytest suite was run because no application code changed.
- **Remaining issue at R2 closeout:** Representative locale parity and
  matching glibc/collation versions do not mathematically prove complete
  collation equivalence. P3.5.1-02B-02 was pending separate authorization at
  that checkpoint and is completed below.
- **R2 verdict:** READY FOR BACKUP AND RESTORE (readiness only; no backup,
  restore or cutover had yet been performed).

## P3.5.1-02B-02 - Protected backup, restoration and candidate validation

- **Status:** COMPLETED - authorized backup, restore, extension installation
  and regression validation on the isolated Debian/glibc candidate.
- **Backup location and handling:** Created a UTC timestamped directory under
  `%USERPROFILE%\CalmOpsBackups\P3.5.1-02B\` with inheritance disabled and
  access limited to the operator, SYSTEM and local Administrators. The
  directory is outside the Git repository. The archive and configuration
  files remain sensitive; `globals.sql` contains role password verifiers and
  the source Compose snapshot contains credential configuration. No
  credential value or verifier was recorded in this tracker.
- **Source backup:** PostgreSQL 17.12 `pg_dump` created custom-format,
  `--create` archives for `calmops` (9,629 bytes) and `calmops_test`
  (8,651 bytes); `pg_dumpall --globals-only` captured three login roles and
  their password verifiers. Protected snapshots include the source
  `postgresql.conf`, `postgresql.auto.conf`, `pg_hba.conf`, `pg_ident.conf`,
  source Compose configuration, and candidate HBA files before and after the
  isolation change. Source configuration files and candidate `pg_hba.conf`
  were owned by `postgres:postgres` with mode `0600`. Source-container
  temporary dumps were removed only after
  local and candidate-staging SHA-256 values matched. Candidate staging
  archives and the temporary test-role password file were removed after
  validation.
- **Backup verification:** Both custom archives passed `pg_restore --list`
  (32 and 26 TOC entries) and contained the expected `alembic_version`,
  `services`, `incidents` and `evidence` tables, constraints, indexes and
  relevant ACL/default-ACL entries. The protected
  [private backup manifest](<C:/Users/DELL/CalmOpsBackups/P3.5.1-02B/20261126T205026Z/backup-manifest.txt>)
  records file sizes and SHA-256 checksums; its SHA-256 is
  `66b548c7a7e90e2b3a08cc3e9785a4d1a2be6ee24bb2c3e2d181ecd3d6f261cd`.
- **Role and database restore:** Reviewed source roles did not conflict with
  the candidate bootstrap role. Restored `calmops`, `calmops_test_rw` and
  `calmops_mcp_ro`, including password verifiers, then restored both archives
  using `pg_restore --create --exit-on-error`. Database owners, table owners,
  ACLs and default privileges were verified. Both databases retain UTF8,
  libc `en_US.utf8`, recorded/actual collation version 2.41, and Alembic
  revision `59ebb7a59cce`; `services`, `incidents` and `evidence` each contain
  zero rows.
- **Candidate authentication:** Added the three `calmops_test_rw` rejection
  rules for `calmops` (local, IPv4 and IPv6) ahead of the existing SCRAM
  rules. HBA parsing reports zero errors. TCP authentication accepted the
  test role on `calmops_test`, rejected an incorrect password with SQLSTATE
  `28P01`, and rejected that role on `calmops` with SQLSTATE `28000`. Local
  socket testing accepted the test database and rejected the development
  database by HBA. ACL checks separately confirmed `CONNECT` is granted
  through `PUBLIC`, while the test role has no development database/schema
  creation or application-table write privileges.
- **TimescaleDB and regressions:** Installed TimescaleDB 2.32.1 in both
  restored application databases; `shared_preload_libraries=timescaledb`.
  Both databases have zero hypertables; no TSL-only functionality was used.
  The root `.venv` (`pytest` 9.2.0, SQLAlchemy 2.1.9, pg8000 1.31.6) ran all
  **64 tests successfully** in 11.69 seconds. The test URL was overridden
  only in the test process to target `127.0.0.1:5434` as
  `calmops_test_rw`; no application URL file or Compose configuration was
  changed. Post-test counts remain zero and the Alembic revision is unchanged.
- **Preservation:** The original PostgreSQL, Redis and Alpine candidate
  containers, image IDs and volumes remain healthy and unchanged. No source
  database writes, application cutover, persistent connection-URL change or
  Alembic migration occurred.
- **MCP/tools:** `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect` and `postgres-postgres_mcp_query` were used
  read-only. Profile listing, connection to `calmops-readonly`, source
  database metadata and application-row/revision queries succeeded. The MCP
  role could not query `pg_hba_file_rules` and the database-size query was
  denied for `calmops_test`; authorized local administrative read-only
  queries verified those details. No MCP write tool, Context7, Exa or Sentry
  tool was used.
- **Remaining work at this checkpoint:** P3.5.1-02C (telemetry/schema
  migration and candidate feature validation) and P3.5.1-02D (cutover/rollback)
  were **NOT STARTED**. Subsequent completion is recorded below.
- **Verdict:** P3.5.1-02B-02 COMPLETED; ready for separately approved
  P3.5.1-02C work. No cutover was performed.

## P3.5.1-02C - TimescaleDB infrastructure integration and automated validation

- **Status at this checkpoint:** Candidate readiness checks were complete;
  application cutover remained blocked pending security and synchronization.
  The later 02D sections record those prerequisites and cutover as completed.
- **Implementation:** Added
  [verify-readiness.sql](../../infrastructure/timescaledb/verify-readiness.sql)
  and
  [verify-readiness.ps1](../../infrastructure/timescaledb/verify-readiness.ps1).
  The SQL uses a read-only transaction and fails on unexpected database,
  server, extension, preload, locale, schema, revision, owner, privilege,
  HBA, hypertable or row-count state. The wrapper pins the approved candidate
  image/cluster/volume/network/loopback port, uses the mounted private
  administrator secret, and sets the test URL only in the pytest child process.
- **Candidate readiness:** The candidate remained healthy at
  `127.0.0.1:5434`, image
  `sha256:1ffef5d61cce5fd992f78fd9055340409e59ddcccbbf626c2219d4e3b3d44808`,
  cluster ID `7712579221430718502`, with the isolated volume and network.
  PostgreSQL 17.12 and TimescaleDB 2.32.1 were verified in both application
  databases. Both retained libc `en_US.utf8`, collation version 2.41 and
  Alembic revision `59ebb7a59cce`.
- **Schema, grants and persistence:** Both databases matched the expected
  public application table/column, constraint and index sets. Development
  tables are owned by `calmops`; test tables by `calmops_test_rw`. The
  `calmops_mcp_ro` role has read-only access to `calmops` and no connection
  privilege on `calmops_test`. Candidate HBA rules parsed without errors; the
  local, IPv4 and IPv6 `calmops_test_rw` rejection rules precede general SCRAM
  rules. Both application databases had zero hypertables and zero rows in
  `services`, `incidents` and `evidence` after testing.
- **Smoke and regression validation:** The existing smoke test ran only in
  disposable database `calmops_validation_p35102c`, then that database was
  removed. The test verified TimescaleDB extension/hypertable creation,
  four samples, the two expected one-minute buckets (3/200 and 1/400),
  rejection of a unique index missing the partition key (SQLSTATE `TS103`),
  and transaction rollback.   the root `.venv` run passed **64 tests in
  9.48 seconds**; `compileall` and `pip check` passed. SQLAlchemy/pg8000
  verified the host-mapped candidate and expected HBA rejection of the test
  role from `calmops`.
- **Preservation:** Source PostgreSQL and Redis remained healthy with their
  original images and volumes. Source MCP verification before and after the
  tests reported revision `59ebb7a59cce` and zero application rows. No source
  writes, persistent URL changes, migrations or cutover occurred.
- **Cutover consumers and outstanding concerns:** Runtime DB connections flow
  through `backend/app/core/config.py` and `backend/app/core/database.py`;
  Alembic reads the same setting through `backend/migrations/env.py`; tests
  use `backend/app/tests/conftest.py` and the private test URL file. The
  configured `calmops` application role is a PostgreSQL superuser with
  `CREATEDB`/`CREATEROLE`; replace it with an approved least-privilege runtime
  role before cutover. The existing private test URL file inherits a local
  Windows ACL granting read access to `CodexSandboxUsers`; review and restrict
  it before cutover. TSL-only features remain unapproved. The final quiesced
  source snapshot has not been synchronized; use a clean, separately named
  target or an independently reviewed reconciliation procedure, then repeat
  validation while writers remain quiesced.
- **MCP/tools:** Used read-only
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_db_context` and
  `postgres-postgres_mcp_query`. Source schema, ownership, indexes, defaults,
  revision and row counts were inspected. The read-only profile could not
  connect to `calmops_test`; candidate checks used the authorized local
  administrator. No MCP write tool, Context7, Exa or Sentry tool was used.
- **Verdict at this checkpoint:** P3.5.1-02C validation was complete, but cutover readiness was
  **BLOCKED** pending least-privilege runtime credentials, test-file ACL review,
  and final quiesced synchronization. P3.5.1-02D cutover remains not started;
  subtask 02D-01 is tracked as BLOCKED below.

## P3.5.1-02D-01 - Least-privilege database roles and credential security

- **Status at initial checkpoint (superseded by the completed R1/R2 and 02D
  sections below): BLOCKED. No database or credential mutations were performed.**
- **Preflight:** Docker CLI is present, but its Linux engine API was unavailable
  (`docker version`/`docker inspect` could not connect to
  `dockerDesktopLinuxEngine`). The approved candidate identity and live role,
  ownership, grants, default privileges, PUBLIC privileges and HBA state could
  not be checked. PostgreSQL MCP profile discovery was attempted with
  `postgres-postgres_mcp_list_connection_profiles`, but MCP lifecycle
  negotiation timed out before it initialized. No PostgreSQL MCP query ran.
- **Local configuration inspection:** Runtime configuration is centralized in
  `backend/app/core/config.py` and `backend/app/core/database.py`; Alembic
  currently reads the same `DATABASE_URL` through
  `backend/migrations/env.py`. Test configuration uses
  `CALMOPS_TEST_DATABASE_URL` or `%LOCALAPPDATA%\CalmOps\calmops-test.env`
  and validates `pg8000`, `calmops_test_rw`, and `calmops_test` in
  `backend/app/tests/conftest.py`. The inspected repository operations read
  application tables and create/update Service, Incident and Evidence rows;
  no application delete operation was found. These code facts do not replace
  candidate privilege verification.
- **Test credential ACL:** The private test URL file exists. Its ACL is not
  protected from inheritance and contains inherited entries only: current
  user SID `S-1-5-21-118719320-3705663633-477991084-1002` has FullControl;
  SYSTEM (`S-1-5-18`) and Administrators (`S-1-5-32-544`) have FullControl;
  SID `S-1-5-21-118719320-3705663633-477991084-1003`, resolved as
  `CodexSandboxUsers`, has ReadAndExecute. The same inherited rules were
  observed on its parent directories. The `CodexSandboxUsers` grant was not
  removed because its requirement for authorized development tooling could
  not be safely disproved. The candidate administrator credential ACL could
  not be inspected without Docker. No new credentials or files were created.
- **Code and readiness changes:** No role SQL, provisioning wrapper, runtime
  URL changes, or readiness-script changes were made: they cannot be safely
  provisioned or validated without candidate access. Existing readiness
  checks still expect prior ownership and only compare constraint/index names;
  disposable DB naming and cleanup are not run-unique/identity-gated. Strict
  credential ACL readiness is not implemented.
- **Files changed:** This progress tracker and
  [TIMESCALEDB_MIGRATION_PLAN.md](../architecture/phase_3_5/TIMESCALEDB_MIGRATION_PLAN.md)
  record this blocked attempt and its verified local findings.
- **Tests:** None run. The root `.venv` exists, but database-backed regression,
  runtime-role, migration-role, permission-denial and disposable API tests
  require the unavailable candidate. `compileall` and `pip check` were also
  not run because no code changes were made.
- **Preservation:** No source PostgreSQL, Redis, restored database, role,
  credential file, or candidate resource was intentionally modified.
  Infrastructure health and database revisions could not be re-verified.
- **MCP/tools:** `postgres-postgres_mcp_list_connection_profiles` was invoked
  and failed during MCP initialization; no PostgreSQL MCP data was retrieved.
  No Context7, Exa or Sentry tools were used.
- **Next step:** Restore Docker Linux-engine availability and authorized
  read-only PostgreSQL MCP access. Resolve the `CodexSandboxUsers` ACL
  dependency with the host/tooling owner before restricting the test file.
  Resume by re-verifying the exact candidate identity and current schema/roles;
  do not apply role changes until both blockers are resolved.
- **Verdict:** **SECURITY GATE BLOCKED**. Application cutover and final
  synchronization remain unauthorized and unperformed.

## P3.5.1-02D-01-R1 - Least-privilege resume

- **Status:** COMPLETED for candidate-only role separation and credential
  hardening. Application cutover and final synchronization remain NOT STARTED.
- **Candidate:** Docker Linux engine and candidate were restored and verified:
  system identifier `7712579221430718502`, PostgreSQL 17.12, TimescaleDB
  2.32.1, loopback port 5434, Alembic revision `59ebb7a59cce`.
- **Implementation:** Created [provision-roles.sql](../../infrastructure/timescaledb/provision-roles.sql),
  [verify-roles.sql](../../infrastructure/timescaledb/verify-roles.sql), and
  [provision-roles.ps1](../../infrastructure/timescaledb/provision-roles.ps1).
  `calmops_app_rw` is a login, non-superuser, non-DDL, non-privileged role.
  Effective table grants are Services `SELECT/INSERT/UPDATE`, Incidents
  `SELECT/INSERT`, Evidence `SELECT/INSERT`, and Alembic revision `SELECT`.
  `calmops_migrator` is separate, non-superuser and owns the four public
  application tables plus the public schema for controlled migrations.
- **Database boundaries:** The runtime role cannot connect to
  `calmops_test` or `postgres`; migrator cannot connect to `calmops_test` or
  `postgres`. HBA reject rules are present for both roles. There are no role
  memberships. PUBLIC lacks schema creation and runtime database TEMP access
  is denied. Default privileges from migrator do not grant runtime access.
- **Preservation:** Test-role isolation and MCP read-only grants remain:
  MCP has SELECT on all four application tables and no INSERT/UPDATE/DELETE.
  Test tables remain owned by `calmops_test_rw`. The source and candidate
  infrastructure were not rebuilt or removed.
- **Credential security:** Cryptographically generated private role passwords
  are stored outside the repository. The test URL file ACL was narrowed by SID
  to the current user, SYSTEM and Administrators; inheritance is disabled and
  `CodexSandboxUsers` is absent. The role credential files also have
  inheritance disabled and zero unexpected principals. The test URL and role
  passwords were not disclosed.
- **Validation:** Direct pg8000 authentication passed for runtime and
  migrator. Runtime DDL, TRUNCATE, DELETE, Alembic update and extension
  denials passed. Migrator create/alter/drop and cluster-administration
  denials passed. Test-role isolation passed. A unique disposable database
  passed runtime-role API create/read/update/deactivate/incident/evidence
  operations and runtime DELETE denial, then was dropped.
- **Regression:** The existing 64-test suite passed on candidate
  `calmops_test` in 6.19 seconds. `compileall` and `pip check` passed.
- **Persistence:** Candidate `calmops` and `calmops_test` remained at
  revision `59ebb7a59cce`; candidate application row counts remained zero.
  Source `calmops` and `calmops_test` remained at revision
  `59ebb7a59cce`; source test had zero application rows. Source development
  reported one pre-existing or separately existing row in each application
  table; no source database mutation or deletion was performed.
- **Readiness:** [verify-readiness.ps1](../../infrastructure/timescaledb/verify-readiness.ps1)
  and [verify-readiness.sql](../../infrastructure/timescaledb/verify-readiness.sql)
  now use run-unique disposable database names, strict test-credential ACL
  gates and migrator table ownership expectations. The SQL retains historical
  baseline checks separately from post-hardening expectations.
- **MCP/tools:** Used `postgres-postgres_mcp_list_connection_profiles` and
  `postgres-postgres_mcp_connect`; read-only MCP initialization succeeded.
  No PostgreSQL MCP query or write tool was used. Authorized local candidate
  administration completed catalog and authorization checks. Context7, Exa and
  Sentry were not used.
- **Verdict:** **SECURITY GATE PASSED** for the isolated candidate. Cutover
  remains blocked by final quiesced synchronization and separately approved
  application URL/cutover execution.

## P3.5.1-02D-01-R2 - Source-data and schema parity readiness checks (historical checkpoint)

- **Status at this checkpoint:** Validator corrections were completed; final
  source synchronization had NOT STARTED. Its completion is recorded below.
- **Readiness SQL:** Persistent-row rejection now applies only to
  `calmops_test`. The wrapper no longer expects development output
  `0|0|0`. Structural checks cover all public columns (type, length,
  nullability and default), exact constraint definitions including foreign-key
  actions, and exact index definitions.
- **Source parity:** The wrapper compares source and candidate application
  schema signatures (excluding ownership/security) and complete Services,
  Incidents and Evidence rows using read-only REPEATABLE READ transactions.
  Record equality includes UUIDs, timestamps, relationships, and evidence
  content/metadata. The final gate must be run while source writers remain
  quiesced so this read-only source snapshot is the final source state.
- **Role checks:** `verify-roles.sql` explicitly rejects UPDATE on Incidents
  and Evidence for `calmops_app_rw`.
- **Credential workflow:** The provisioner now restricts and verifies the
  private credential directory before generating or reading passwords. New
  files are protected under that directory, then receive verified file ACLs;
  existing files must pass ACL verification before reuse. Post-provision
  authentication checks run without printing credentials.
- **Validation:** Candidate readiness SQL passed for both databases, including
  definitions. The full wrapper correctly rejected current data drift:
  source development had one Service, one Incident and one Evidence row,
  while candidate development had zero of each. It dropped its uniquely named
  disposable smoke-test database. Candidate and source test databases remain
  at revision `59ebb7a59cce`; source test remained empty. The 64 candidate
  regression tests passed; PowerShell parsing, `compileall` and `pip check`
  passed.
- **Remaining blocker:** Candidate `calmops` is still an initial restore and
  does not match the live source snapshot. No source or candidate development
  rows were modified. Final quiesced synchronization and a subsequent clean
  parity/readiness run are required before cutover.

## P3.5.1-02D-02 - Final synchronization preflight (historical checkpoint)

- **Status at this checkpoint:** BLOCKED before candidate replacement;
  subsequent approval and execution are recorded in the closeout below.
- **Infrastructure and writers:** Source system identifier
  `7712178372676849702`, candidate system identifier `7712579221430718502`;
  both report PostgreSQL 17.12. Docker Linux engine and expected source,
  candidate and Redis identities are healthy. No matching host application,
  worker or test process, unidentified running container, or client on the
  candidate application databases was found. No process or container was
  stopped.
- **Snapshot and backups:** Protected backup directory
  `C:\Users\DELL\CalmOpsBackups\P3.5.1-02D-02\20261127T042533Z` contains
  15 checksummed files, including fresh source/candidate database archives,
  password-free global metadata, relevant configuration snapshots and the
  deterministic data manifest. All manifest SHA-256 values were independently
  verified. Live source and candidate data/schema snapshots still match their
  manifests. Source `calmops` has one Service, one Incident and one Evidence;
  source `calmops_test` is empty. Candidate `calmops` and `calmops_test` are
  empty and both remain at revision `59ebb7a59cce`.
- **Security test:** Runtime and migrator authentication boundaries,
  authorization denials, disposable runtime-role API operations, migration
  schema operations, candidate MCP read-only grants and disposable database
  cleanup passed against the isolated candidate. No application database was
  written.
- **Proposed replacement:** Restore the verified source archives into unique
  candidate-only staging databases; verify schema and complete deterministic
  row parity; rename the current candidate databases to
  `calmops_presync_042543z_df704f5f` and
  `calmops_test_presync_042543z_df704f5f`; promote the verified staging
  databases. Retain the old candidate databases; do not drop them. Reapply
  candidate roles and grants, then run parity, readiness, smoke, regression,
  compileall and pip-check validation. No source restore or mutation is part
  of this plan.
- **Not performed:** No candidate database was replaced, no final source
  synchronization or post-sync regression was run, and application cutover
  remains NOT STARTED. Source infrastructure remains available.
- **MCP tools:** `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_db_context` and
  `postgres-postgres_mcp_query` were used read-only. No MCP write tool,
  Context7, Exa or Sentry tool was used.

## P3.5.1-02D-02 - Final synchronization closeout

- **Status:** COMPLETED. Final candidate synchronization and required
  post-sync verification passed. Application cutover and rollback remain
  NOT STARTED.
- **Infrastructure:** Source `calmops-postgres` remains PostgreSQL 17.12,
  system identifier `7712178372676849702`; Redis is unchanged. Candidate
  `calmops-timescale-glibc-candidate` remains PostgreSQL 17.12,
  TimescaleDB 2.32.1, system identifier `7712579221430718502`, endpoint
  `127.0.0.1:5434`. Both candidate databases are at Alembic revision
  `59ebb7a59cce`.
- **Backup and replacement:** The 15-file source/candidate backup set at
  `C:\Users\DELL\CalmOpsBackups\P3.5.1-02D-02\20261127T042533Z` passed
  SHA-256 and private ACL checks. Verified source staging restores were
  promoted into the candidate. Existing candidate databases were retained,
  not dropped, as `calmops_presync_042543z_df704f5f` and
  `calmops_test_presync_042543z_df704f5f`; both remain connection-disabled.
  Candidate-only role provisioning was repeated twice after promotion and
  passed without rotating credentials.
- **Parity and security:** Development schema definitions and complete
  deterministic Services, Incidents and Evidence content matched the final
  source snapshot, including UUIDs, timestamps, relationships and evidence
  content. Source `calmops` remains at 1/1/1 rows and
  `calmops_test` remains empty. Candidate `calmops_test` is empty.
  Runtime/migrator authentication and authorization tests, disposable
  runtime-role API tests, HBA test-role denial, MCP read-only checks, and
  credential ACL checks passed. No source database, source container or
  volume, Redis, application URL, or applied migration was changed.
- **Validation:** Readiness, ownership, schema, HBA, revision and TimescaleDB
  checks passed. The TimescaleDB smoke test passed; all 64 regression tests
  passed against candidate `calmops_test`; root `.venv` `compileall` and
  `pip check` passed. The uniquely named readiness database was removed after
  verifying its identity. The runtime API probe database was also removed.
- **Writers:** No application process was stopped. No active source
  application-database sessions were present in the final read-only MCP
  check; no application writer is known to remain quiesced. Only the
  specifically approved TimescaleDB scheduler sessions on the candidate
  were terminated to permit database renames. Application URLs remain
  unchanged. Recheck source writer quiescence immediately before cutover.
- **MCP tools used for this execution:** `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect` and `postgres-postgres_mcp_query` were used
  read-only. No MCP write tool, Context7, Exa or Sentry tool was used.

## MCP usage for P3.5.1-02A-R1 (2026-11-27)

- `postgres-postgres_mcp_list_connection_profiles`: succeeded.
- `postgres-postgres_mcp_connect`: succeeded for `calmops`; connecting the
  read-only role to `calmops_test` was denied by database `CONNECT` privileges.
- `postgres-postgres_mcp_db_context`: succeeded for `calmops`.
- `postgres-postgres_mcp_query`: successfully inspected accessible databases,
  roles/memberships, grants, defaults, extensions, revision and row counts.
  MCP restrictions blocked test-database queries, HBA view access and some
  privileged settings. An invalid aggregate and unavailable
  `information_schema.schema_privileges` view also failed; narrower catalog
  queries were used instead.
- Authorized local administrative inspection used read-only transactions only
  for the MCP-inaccessible test database and privileged HBA/settings views.
  No MCP role was elevated.
- Context7, Exa and Sentry were not used during this resume. Earlier official
  compatibility research remains documented in the migration plan.

## Remaining work at the 2026-11-27 checkpoint

- P3.5.1-02D-03 acceptance gates are complete. No rollback was executed;
  switching back remains gated on separate explicit approval.
- P3.5.1-03 final acceptance is complete.
- P3.5.1-04 design was complete; P3.5.1-05 had not started at this checkpoint.
  Both are completed in the later sections below.

## P3.5.1-03 - Redis Streams reliability foundation

- **Status:** COMPLETED — final R1 acceptance gates passed.
- **Files changed:** `backend/requirements.txt`,
  `backend/app/core/config.py`, `backend/app/core/redis.py`,
  `backend/app/integrations/redis_streams.py`, `backend/app/main.py`,
  `backend/tests/conftest.py`, `backend/tests/test_redis_streams.py`,
  `.env.example`, `backend/.env.example`,
  `infrastructure/docker-compose.yml`,
  `infrastructure/docker-compose.redis-test.yml`,
  `infrastructure/redis/redis.conf`,
  `infrastructure/redis/redis-test.conf`,
  `infrastructure/redis/provision-credentials.ps1`,
  `infrastructure/timescaledb/cutover.ps1`,
  `infrastructure/timescaledb/rollback.ps1`,
  `infrastructure/timescaledb/verify-readiness.ps1`, `README.md`, and this
  progress tracker.
- **Implementation:** Pinned `redis==6.4.0`; added typed settings and
  authenticated async pool lifecycle; disabled implicit retries; validated
  Redis URLs; enforced `block_ms < socket_timeout`; rejected non-finite JSON;
  preserved XAUTOCLAIM deleted-entry IDs; and maintained explicit ACK,
  at-least-once delivery and ambiguous-publication semantics. The legacy
  credential-bearing database URL fallback was removed; test setup supplies
  the protected candidate URL explicitly.
- **Redis configuration:** `infrastructure/redis/redis.conf` retains Redis
  7.4.12 and the named development volume, loopback-only `127.0.0.1:6379`,
  protected ACL credentials, disabled default user, AOF `everysec`, RDB
  preamble/snapshots, 256 MiB `noeviction`, protected mode and `/data`.
  Authenticated app/admin health checks passed; unauthenticated PING was
  rejected. Development Redis was not restarted or recreated during R1.
- **Isolated tests:** Redis 7.4.12 test container uses its own
  `127.0.0.1:6380` endpoint, named volume, network, ACL and credentials.
  `backend/tests/test_redis_streams.py`: **31 passed**. Coverage includes URL
  rejection, disabled command retries, ambiguous XADD, strict JSON, ACL
  denials, consumer groups, pending/reclaim/deleted IDs, idempotency,
  timeouts, no-eviction preservation, FastAPI lifespan and graceful restart.
  Graceful restart persistence followed a successful AOF rewrite; it does not
  establish crash durability or zero event loss. PostgreSQL remains the system
  of record. Test Redis keyspace is empty after cleanup.
- **PostgreSQL acceptance:** Active candidate `calmops-timescale-glibc-candidate`
  is healthy on `127.0.0.1:5434`, system identifier
  `7712579221430718502`, PostgreSQL 17.12 and TimescaleDB 2.32.1. Read-only MCP
  verification reports revision `59ebb7a59cce`, only the existing
  `alembic_version`, `services`, `incidents` and `evidence` public tables, and
  one development row per application table. Before/after manifest hashes
  match: services `ee4c6b67c548972be7399e17c70b24e0`, incidents
  `ddd1b12f4946857abc146a42553af989`, evidence
  `5489d210c13a7d9c99f4dfaebcee57ab`. The protected test role authenticated
  only to `calmops_test`; candidate HBA rejected its development-database
  connection (SQLSTATE 28000). Test application-table counts remained zero.
- **Tests and validation:** Isolated Redis tests **31 passed**; existing
  PostgreSQL regression tests **64 passed**; complete backend suite
  **95 passed**. `verify-readiness.ps1 -PostCutover`, root `.venv` compileall,
  `pip check`, PowerShell parsing of changed scripts, and development/test
  Compose validation passed. No new migration or permanent telemetry tables
  were added.
- **Migration closeout:** Cutover/rollback source queries use protected
  configuration and do not hardcode legacy passwords. Rollback uses candidate
  authentication for its manifest, and fails closed for missing, malformed,
  unknown or unsafe writer/write-enable state; it also requires no active
  writers. The rollback script was parsed and inspected only; rollback was not
  executed. Routine readiness remains separate from historical parity.
- **Infrastructure preservation:** Development Redis reports Redis 7.4.12,
  AOF enabled with `everysec`, `noeviction`, 256 MiB maxmemory, protected mode,
  disabled default ACL user and empty keyspace. The test Redis also remains
  healthy and empty. The candidate was started in place with explicit
  authorization and was not recreated; legacy `calmops-postgres` remains
  stopped with its original image and named volume.
  The existing protected Redis backup remains at
  `C:\Users\DELL\CalmOpsBackups\P3.5.1-03\20261127T171850\redis-data.tar.gz`.
- **MCP tools used:** Context7 `resolve-library-id` and `query-docs` were used
  for redis-py 6.4.0 and FastAPI lifespan documentation. This acceptance run used
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect` and read-only
  `postgres-postgres_mcp_query`. No MCP write tool, Exa or Sentry tool was
  used in this final acceptance run.
- **Secret verification:** Redis credentials remain in protected LocalAppData;
  no credential values were printed or added to source/templates. `git
  ls-files` reports zero tracked files in this workspace, so there were no
  tracked changes to inspect for added secrets.
- **Remaining issues:** Pylance signature compatibility passed for all four
  `RedisStreams` call sites. The editor's current Pylance interpreter reports
  missing FastAPI/SQLAlchemy imports; root `.venv` tests, compileall and
  `pip check` pass. No acceptance blocker remains.

## P3.5.1-02D-03 - Controlled application cutover and rollback readiness

- **Status:** COMPLETED — CUTOVER COMPLETED — TIMESCALEDB ACTIVE.
- **Operator approval:** Explicit P3.5.1-02D-03 approval was received before
  source fencing and configuration changes.
- **Cutover:** Source `calmops-postgres` (system ID
  `7712178372676849702`) is stopped and preserved. Candidate
  `calmops-timescale-glibc-candidate` is active at `127.0.0.1:5434`
  (system ID `7712579221430718502`). Both containers and their data volumes
  remain intact; Redis was not modified.
- **Configuration and backups:** Application, migrator and test URLs use
  `127.0.0.1:5434` with their separate roles. The saved read-only MCP profile
  targets the candidate. Private config and MCP profile backups are protected,
  SHA-256 checked, and referenced by the protected state record. No credentials
  are stored in the repository or reported here.
- **Acceptance:** Runtime identity is `calmops` / `calmops_app_rw`;
  migration identity is `calmops` / `calmops_migrator`, revision
  `59ebb7a59cce`, with no migration run. Read-only API smoke checks passed
  for health, database health, service and incident list/retrieval, and
  evidence listing (one existing record of each). MCP role verification found
  only SELECT grants on application tables and no superuser/create privileges.
- **Tests:** 64 regression tests passed against candidate `calmops_test`;
  TimescaleDB transactional smoke, `compileall`, `pip check`, role/HBA,
  baseline-parity and post-cutover readiness checks passed.
- **Rollback:** Non-mutating rollback preflight passed; execution was not
  performed and remains separately approval-gated. Development records still
  match the protected baseline; no development API writes were made.
- **Files/configuration changed:** `cutover.ps1`, `rollback.ps1`,
  `verify-readiness.ps1`, `README.md`, this tracker, the migration plan,
  private backend/test configuration, the saved MCP connection profile, and
  protected cutover state.
- **MCP/tools used:** `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_add_connection` (a temporary profile was removed
  after switching the existing saved profile), `postgres-postgres_mcp_connect`,
  `postgres-postgres_mcp_query` (read-only), and
  `postgres-postgres_mcp_remove_connection`. No PostgreSQL MCP write,
  Context7, Exa or Sentry tool was used.
- **Remaining blockers:** None.

### Pre-cutover gate history - 2026-11-27

- **Checkpoint result:** BLOCKED before approved execution. Source
  `calmops-postgres` and Redis were running
  with their expected images and named volumes. Candidate
  `calmops-timescale-glibc-candidate` has the expected image and
  `infrastructure_timescale_glibc_data` volume was started in place after
  validation-only approval. It is healthy at `127.0.0.1:5434` with system
  identifier `7712579221430718502`; source is
  `7712178372676849702`. Source/candidate development-data parity and empty
  test database checks pass. The enhanced preflight currently blocks at the
  global role-isolation check described below.
- **Source activity:** Read-only PostgreSQL MCP inspection returned revision
  `59ebb7a59cce`, one Service, one Incident, one Evidence, zero other database
  sessions, and zero open transactions. No matching host app/worker process or
  scheduled writer task was found. Source and Redis remain untouched.
- **Read-only candidate checks:** Both application databases pass
  `verify-readiness.sql` for PostgreSQL 17.12, TimescaleDB 2.32.1, preload,
  locale, revision, schema, HBA and database-specific role checks. App,
  migrator and test credentials authenticate; test role is rejected from
  development. `alembic current` reports `59ebb7a59cce` without executing a
  migration. Runtime forbidden-operation and MCP read-only grants match.
  SHA-256 and ACL checks pass for all 15 files in the protected 02D-02 backup.
- **Role-isolation blocker:** `verify-roles.sql` fails because an additional
  persistent database, `calmops_validation_p35102d_c8885b1bedcb`, exists with
  default PUBLIC CONNECT. It has no public application tables and has the
  TimescaleDB extension, and all four CalmOps roles could connect. With
  remediation approval, CONNECT and TEMPORARY were revoked from PUBLIC on
  this database only; the database and candidate volume remain. `verify-roles`
  and both read-only readiness SQL checks now pass, and the test role receives
  SQLSTATE 42501 when attempting to connect. The TimescaleDB scheduler remains
  the only observed session; no database or volume was deleted.
- **State/configuration gates:** The protected state file reports a prior
  `source_fenced` stage but lacks a baseline manifest hash and configuration
  backup references; the source is currently running. Do not treat its stored
  approval value as current operator approval or overwrite the state silently.
  A protected remediation copy (including the old state) is at
  `C:\Users\DELL\CalmOpsBackups\P3.5.1-02D-03\20261127T093829Z-remediation-1cacb7f4`;
  both files passed SHA-256 verification.
  `backend\.env` has no URL assignments, so application settings currently
  default to legacy `localhost:5432`; migration URL is unset and no matching
  environment override exists. The private test URL is
  `calmops_test_rw@localhost:5432/calmops_test`. The backend file ACL is now
  restricted to the current user, SYSTEM, and local Administrators. Its URL
  contents and the test environment were not changed. The private test
  environment and app/migrator credential files have protected ACLs; the MCP
  profile still points to source port 5432.
- **Readiness implementation:** Added `verify-readiness.ps1 -PostCutover`.
  This mode requires a valid protected cutover state, verifies candidate
  development data against its saved manifest, permits the original source to
  remain stopped, and avoids reading the transitioned application URL as a
  source connection. Updated README startup guidance. The cutover script now
  includes read-only readiness/role gates, preserves the previous state record
  in the protected run backup before replacement, and restricts private env
  ACLs only after secure backup. PowerShell syntax and embedded Python syntax
  validation passed; post-cutover readiness safely rejected the incomplete
  existing state. Rollback preflight now safely rejects the incomplete state;
  its shell quoting path was corrected and syntax-checked. Live candidate
  acceptance remains unverified.
- **MCP tools used:** `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, and `postgres-postgres_mcp_query`
  (read-only). No PostgreSQL MCP write tool, Context7, Exa, or Sentry tool was
  used.
- **Operator approval:** Validation-only candidate start was approved and
  completed; the narrowly scoped ACL/state-preservation remediation was also
  approved and completed. The enhanced preflight now passes parity, empty-test,
  schema, extension, role, and HBA gates, but exits blocked because the stale
  state conflicts with the live source. Full cutover approval has NOT been
  received. Source fencing, URL/MCP changes, application start, API smoke tests,
  regression tests, and rollback execution remain unperformed.

## P3.5.1-04 - Low-level architecture and transaction design

- **Status:** COMPLETED — READY FOR CONTRACT DESIGN. This is a design
  deliverable only. At that milestone's close, implementation had not started;
  P3.5.1-05 now implements the schema/normalization layer from this design.
- **Feature:** Defined custom JSON ingestion for metrics, logs, and
  configuration/deployment changes; PostgreSQL-authoritative outbox and
  consumer-receipt transactions; Redis delivery/reconciliation; detection,
  correlation and evidence interfaces; concurrency, failure, retention and
  multi-process test boundaries.
- **Files changed:** Added
  `docs/architecture/phase_3_5/TELEMETRY_PROCESSING_DESIGN.md`; updated this
  tracker and corrected the active P3.5.1-04 status above. No application code,
  endpoint, model, migration, worker, infrastructure, credential or database
  record changed.
- **MCP tools used:** None. Repository models, repositories, services, Redis
  Streams, fixtures, initial migration and approved Phase 3.5 constraints were
  inspected directly. No external framework research was needed.
- **Tests executed/results:** None; documentation-only.
- **Remaining decisions:** Ratify credential lifecycle, payload/version and
  size limits, idempotency retention, hypertable/retention policy, retry and
  lease limits, backlog admission policy, detection/correlation behavior,
  evidence redaction/immutability and disposable multi-process test lifecycle.
- **Technical debt at this design checkpoint:** Git reported zero tracked
  files, so a tracked-file secret audit could not be established. Pylance
  reported unresolved FastAPI/SQLAlchemy imports at that checkpoint; the
  current VS Code interpreter and editor status are recorded in P3.5.1-08.
- **Completion at this checkpoint:** Architecture specification was ready for
  contract review, and the tracker then said to stop before P3.5.1-06. That
  checkpoint is historical; P3.5.1-05 through P3.5.1-07 are completed below.

## P3.5.1-05 - Telemetry contracts and validation implementation

- **Status:** COMPLETED. Schemas, pure normalization, focused tests and full
  regression verification passed.
- **Feature:** Added strict Pydantic v2 v1.0 discriminated contracts for gauge,
  sum, explicit-bucket histogram, structured log, and deployment/configuration
  change events; added canonical UTC normalization, trusted identity checks,
  versioned SHA-256 payload hashing, and the typed future ingestion response.
- **Files changed:** Added
  `backend/app/schemas/telemetry.py`,
  `backend/app/services/telemetry_normalization.py`,
  `backend/tests/test_telemetry_schemas.py`, and
  `backend/tests/test_telemetry_normalization.py`; updated this tracker and
  `docs/architecture/phase_3_5/TELEMETRY_PROCESSING_DESIGN.md`. Also added the
  missing `RedisConfigurationError` and `RedisConnectionConfig` imports to
  `backend/tests/test_redis_streams.py` so its existing unsafe-URL tests run;
  no assertions or test coverage were weakened or removed.
  No endpoint, authentication database query, persistence model/table,
  migration, publisher, consumer, infrastructure, credential, or database
  record was added or changed.
- **MCP tools used:** `context7-resolve-library-id` and
  `context7-query-docs` (three Pydantic documentation queries). Context7 did
  not have a version-specific 2.14.4 index and served current Pydantic docs;
  the root `.venv` runtime was verified as Pydantic 2.14.4. No PostgreSQL MCP,
  Exa, or Sentry tools were used.
- **Tests and checks:** New focused telemetry tests: 76 passed; unsafe Redis
  URL cases: 9 passed; full backend suite: 171 passed. `compileall` passed;
  `pip check` reported no broken requirements.
- **Remaining limitations:** The 1 MiB raw-body ceiling requires enforcement
  by the future HTTP transport before JSON parsing. Authentication persistence,
  active-service database revalidation, ingestion endpoint, publishers and
  consumers remain deliberately deferred. P3.5.1-06 subsequently added the
  persistence foundation without implementing ingestion or publishers.
- **Technical debt:** Git secret-audit baseline and Pylance interpreter issues
  remain as recorded above.
- **Completion:** P3.5.1-05 acceptance checks pass.

## P3.5.1-06 - Tenant-scoped telemetry persistence foundation

- **Status:** COMPLETED.
- **Feature:** Added SQLAlchemy tenant, service-credential, telemetry ledger,
  Timescale hypertable, outbox, outbox-attempt, processing-receipt, and
  payload-free stream-quarantine mappings; added an additive Alembic migration
  and disposable-database least-privilege test coverage.
- **Migration correction:** The live pg8000 migration run exposed UUID tenant
  bind parameters compiled as `varchar`. The migration now casts tenant IDs
  explicitly as `uuid` for the tenant insert and service backfill update.
- **Files changed:** Added the tenant, credential, telemetry persistence,
  migration and persistence-test modules; updated both test conftests; updated
  Timescale role SQL; updated the architecture design and this progress tracker.
- **MCP tools used:** Context7 Pydantic documentation was used for P3.5.1-05;
  P3.5.1-06 used no MCP server calls. The dedicated read-only PostgreSQL MCP
  profile was used only during P3.5.1-06 investigation, for schema/state
  inspection. No MCP write operation was used. No Exa or Sentry tools were used.
- **Tests and checks:** Disposable migration/persistence suite: 8 passed.
  Downgrade and re-upgrade both passed, with 1 legacy service, 1 incident and
  1 evidence row preserved after downgrade. Final clean-disposable full suite:
  197 passed, 8 skipped. `compileall` passed; `pip check` reported no broken
  requirements.
- **Remaining limitations:** The HTTP transport and raw 1 MiB limit,
  authentication database queries, credential issuance, live ingestion
  transaction, publishers, consumers, retention, and incident lifecycle
  implementation remain deferred.
- **Completion:** P3.5.1-06 acceptance checks pass. Stop before P3.5.1-07.

## P3.5.1-07 - Deterministic detection algorithm foundation

- **Status:** COMPLETED. The initial infrastructure blocker and intermediate
  blocked checkpoints below are historical and were resolved by R1.
- **Feature:** Added pure typed contracts, deterministic UTC event-time
  windows/coverage, precise counter and histogram aggregation, availability
  and latency burn-rate tiers, bounded log-burst signatures, heartbeat absence
  and recovery state transitions, static thresholds, and canonical decision
  receipts. Persistence-boundary normalization independently verifies
  authenticated identity and payload consistency. Overlapping counter and
  histogram intervals are not double-counted and invalidate the aggregate.
- **Files created:** `backend/app/detection/` (contracts, windows, counters,
  burn rate, latency, log burst, heartbeat, static threshold, receipts and
  package exports); `backend/tests/test_detection_algorithms.py`;
  `backend/app/testing.py`; `backend/scripts/run_migration_tests.py`;
  `backend/tests/test_testing_config.py`.
- **Files modified:** `backend/app/services/telemetry_normalization.py`,
  `backend/tests/test_telemetry_normalization.py`,
  `backend/tests/test_detection_algorithms.py`,
  `backend/tests/test_telemetry_persistence.py`,
  `backend/tests/test_telemetry_schemas.py`,
  `backend/tests/conftest.py`, `backend/app/tests/conftest.py`,
  `backend/app/models/service_api_key.py`,
  `docs/architecture/phase_3_5/TELEMETRY_PROCESSING_DESIGN.md`, and this
  tracker. No migration revision was modified or applied.
- **MCP tools used:** `pylance-mcp-server-pylanceFileSyntaxErrors` and
  `pylance-mcp-server-pylanceTypeAuthoring` (`checkSignatureCompatibility`,
  all 9 persistence-helper call sites compatible);
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_list_databases`, and
  `postgres-postgres_mcp_query`. The read-only PostgreSQL profile confirmed
  the development database remained at `59ebb7a59cce`; it denied access to
  `calmops_test`. No MCP write operation, Context7, Exa, or Sentry tool was used.
- **Tests and checks:** Focused detection and normalization tests: 75 passed.
  Disposable migration/persistence integration tests: 8 passed, including
  legacy service/incident/evidence backfill and runtime privilege checks.
  Full backend regression on a separate clean migrated disposable database:
  249 passed, 8 skipped. The 8 opt-in migration tests were run separately
  rather than against the shared regression database. `compileall` passed;
  `pip check` reported no broken requirements; Pylance found no syntax errors
  in the changed heartbeat implementation or algorithm tests. Both
  run-unique databases were removed after identity/revision verification; the
  development database remained at `59ebb7a59cce`.
- **Historical correction checkpoint:** Detection, normalization, schema, and shared
  test-configuration tests: 166 passed. `compileall` and `pip check` passed.
  Pylance reported no syntax errors in the new test helper, runner, or
  configuration tests. The generic disposable runner's help/preflight
  interface was checked; it was not executed. A regression rerun was stopped
  after repeated database connection errors: Docker's API was unavailable and
  `127.0.0.1:5434` was not accepting connections. Therefore the migration
  integration tests and post-correction full regression remain unverified;
  no database was created or modified by this follow-up. Pylance syntax checks
  passed; editor diagnostics still report unresolved `dotenv`, SQLAlchemy, and
  pytest imports in its selected interpreter, while root `.venv` test and
  package checks pass.
- **P3.5.1-07-R1 verification:** Corrected heartbeat recovery to require
  current heartbeat presence, distinct sufficiently spaced observations, and
  an uninterrupted recovery streak; stale evaluations do not mutate newer
  state, and pipeline suppression preserves firing state. Log event IDs are
  required, deduplicated before counting, conflict-checked, and deterministically
  ordered; stale or unavailable windows cannot produce actionable firing
  results. Counter and histogram aggregation now ignores unrelated samples
  outside the requested interval while retaining necessary cumulative
  predecessors. Receipts include canonical configuration and aggregate/state
  inputs; replay reconstructs inputs and invokes the detector.
- **R1 files changed:** `backend/app/detection/contracts.py`,
  `windows.py`, `counters.py`, `latency.py`, `heartbeat.py`, `log_burst.py`,
  `receipts.py`, `backend/tests/test_detection_algorithms.py`,
  `backend/scripts/run_migration_tests.py`, `.vscode/settings.json`, this
  tracker, and `docs/architecture/phase_3_5/TELEMETRY_PROCESSING_DESIGN.md`.
  The existing workspace `.venv` was selected/configured; no new environment
  was created and no migration revision or infrastructure configuration was
  changed.
- **R1 checks:** Focused detection, normalization, schema, and test-config
  suite: 175 passed. Reconstructed receipt replay: 1 passed. Disposable runner
  completed upgrade to `59ebb7a59cce`, seeded legacy data, upgrade to
  `3c8d9f4e6a10`, downgrade, re-upgrade, full regression, and migration
  integration checks. Full backend regression: 270 passed, 8 skipped; the
  separate telemetry migration suite: 8 passed. `compileall` passed and
  `pip check` found no broken requirements.
- **R1 skip accounting:** All eight full-suite skips were opt-in migration
  tests gated on a dedicated migration database:
  `test_default_tenant_backfill_preserves_legacy_service_and_related_rows`,
  `test_new_service_uses_default_tenant_and_event_payload_round_trips`,
  `test_event_key_rejects_mismatched_tenant_and_credential_owner`,
  `test_event_ledger_rejects_reused_service_idempotency_key`,
  `test_outbox_constraints_and_processed_state_are_monotonic`,
  `test_receipts_attempts_and_quarantine_enforce_durable_identity`,
  `test_runtime_and_mcp_privileges_exclude_credential_writes_and_payload_reads`,
  and `test_hypertable_is_partitioned_and_database_has_no_payload_retention_policy`.
  All eight passed in the separate migration suite.
- **R1 preservation:** Candidate system identifier was
  `7712579221430718502`; development and permanent-test databases remained at
  `59ebb7a59cce` with counts `1/1/1` and `0/0/0` (services/incidents/evidence),
  respectively, and TimescaleDB 2.32.1. Test-role authentication was verified;
  that role cannot connect to development. The disposable database and all
  diagnostic run-named databases were verified absent after cleanup.
- **R1 MCP tools:** `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_query`,
  `context7-resolve-library-id`, and `context7-query-docs` (SQLAlchemy
  AUTOCOMMIT documentation); `pylance-mcp-server-pylancePythonEnvironments`,
  `pylance-mcp-server-pylanceSettings`,
  `pylance-mcp-server-pylanceInstalledTopLevelModules`,
  `pylance-mcp-server-pylanceRunCodeSnippet`,
  `pylance-mcp-server-pylanceUpdatePythonEnvironment`, and
  `pylance-mcp-server-pylanceLSP`; `configurePythonEnvironment`; and
  `computer-use-exec_js`. No MCP write operation, Exa, or Sentry tool was used.
- **P3.5.1-07-R2 editor verification:** The VS Code Python environment
  service and executable-command query both identify
  `C:\Users\DELL\Desktop\calmops\.venv\Scripts\python.exe`, Python 3.12.10.
  An explicit run using that interpreter imported FastAPI, SQLAlchemy, pytest,
  dotenv, and `app.detection` successfully. The editor Problems check reported
  no errors in the seven changed detection modules, migration runner, or
  detection tests. No tests, migrations, or infrastructure operations were
  rerun.
- **Pylance MCP discrepancy:** Its environment query continued to report
  `C:\Users\DELL\AppData\Roaming\uv\python\cpython-3.11.16-windows-x86_64-none\python.exe`
  after an update request; its default snippet could not import FastAPI, and
  its LSP reported `reportMissingImports` for dotenv/SQLAlchemy in the
  migration runner and pytest in the detection tests. Those diagnostics do not
  appear in the actual editor Problems check, so the standalone MCP environment
  and LSP state are treated as stale rather than editor diagnostics. Its
  package inventory also listed only pip/setuptools despite the successful
  explicit root-venv imports.
- **R2 tools used:** `configurePythonEnvironment`, `getPythonEnvironmentInfo`,
  `getPythonExecutableCommand`, `problems`,
  `pylance-mcp-server-pylancePythonEnvironments`,
  `pylance-mcp-server-pylanceUpdatePythonEnvironment`,
  `pylance-mcp-server-pylanceRunCodeSnippet`,
  `pylance-mcp-server-pylanceLSP`, and `computer-use-exec_js`. The restart
  command was not executed. No PostgreSQL MCP, Context7, Exa, or Sentry tool
  was used for R2.
- **Completion:** COMPLETED. Prior regression results remain 270 passed and
  8 opt-in skips; the separate migration suite remains 8 passed. `compileall`
  and `pip check` passed previously and were not rerun. Stop before
  P3.5.1-08.
- **P3.5.1-07-R3 infrastructure verification (2026-11-30):** The existing
  `calmops-timescale-glibc-candidate` is healthy on `127.0.0.1:5434`;
  read-only PostgreSQL MCP verified cluster system identifier
  `7712579221430718502`, TimescaleDB 2.32.1 installed and available, and
  development database `calmops` at revision `59ebb7a59cce` with service /
  incident / evidence counts `1/1/1`. Redis is healthy and legacy
  `calmops-postgres` remains stopped. The same read-only profile denied
  connection to `calmops_test`; the prior R1 migration-runner verification
  recorded its revision as `59ebb7a59cce` and its counts as `0/0/0`.
- **R3 editor verification:** The VS Code Python environment service is
  configured to the existing root `.venv` interpreter, Python 3.12.10.
  Current editor Problems checks found no errors in the detection modules,
  migration runner, or detection tests. The standalone Pylance MCP environment
  still reports system Python 3.11.16; its environment/settings metadata is
  distinct from the VS Code environment service and matches the previously
  recorded stale MCP discrepancy.
- **R3 test policy and evidence:** No regression or migration suites were
  rerun. The previously executed R1 results remain historical evidence:
  focused detection/normalization/schema/test-config tests 175 passed;
  reconstructed receipt replay 1 passed; full backend regression 270 passed,
  0 failed, 8 opt-in migration tests skipped there and passed in the separate
  migration suite (8 passed, 0 failed, 0 skipped); upgrade, downgrade and
  re-upgrade passed; disposable database cleanup and preservation checks
  passed. The eight skips are enumerated above. No permanent database migration
  was applied. No other candidate was started or modified.
- **R3 tools used:** `functions.powershell`;
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_list_databases`,
  `postgres-postgres_mcp_query`;
  `configurePythonEnvironment`, `getPythonEnvironmentInfo`,
  `getPythonExecutableCommand`, `problems`;
  `pylance-mcp-server-pylancePythonEnvironments`,
  `pylance-mcp-server-pylanceUpdatePythonEnvironment`, and
  `pylance-mcp-server-pylanceSettings`. PostgreSQL MCP was used read-only.
  No Context7, Exa, or Sentry tools were used.
- **P3.5.1-08 permanent-test verification (2026-11-30):** Using the protected
  `calmops_test_rw` credential (without MCP elevation), root `.venv` pg8000
  confirmed PostgreSQL 17.12, TimescaleDB 2.32.1, revision `59ebb7a59cce`,
  and zero services/incidents/evidence in `calmops_test`; the same role was
  denied development-database access with SQLSTATE `28000`.
- **P3.5.1-08 final disposable acceptance run:** The existing runner verified
  candidate system identifier `7712579221430718502`, snapshotted both
  permanent databases, upgraded a run-unique disposable database from the
  base revision through `3c8d9f4e6a10`, preserved seeded legacy rows and
  default-tenant backfill, downgraded and re-upgraded, then ran full backend
  regression (**270 passed, 0 failed, 8 skipped**) and telemetry migration
  integration (**8 passed, 0 failed, 0 skipped**). All eight ordinary-suite
  skips are the migration tests listed above; each passed in the separate
  integration run. The regression includes receipt reconstruction/replay;
  that test was also run directly (**1 passed**). Root `.venv` `compileall`
  and `pip check` passed. The runner removed only
  `calmops_test_run_a6d178e1139e` and verified development/test revisions and
  table counts unchanged (`59ebb7a59cce`, `1/1/1` and `0/0/0`).
- **P3.5.1-08 infrastructure/security audit:** Docker Linux engine and all
  required host ports were reachable; both Redis containers were healthy;
  `calmops-postgres` remained stopped. The approved glibc database candidate
  is healthy on `127.0.0.1:5434`, with PostgreSQL 17.12 and TimescaleDB
  2.32.1. The unused Alpine candidate is separately isolated on
  `127.0.0.1:5433`, with its own volume and network; recommendation is to stop
  and retain it after separate approval, not remove it. Historical exit 255
  is unexplained: current inspection reports `OOMKilled=false`,
  `RestartCount=0`, restart policy `no`, and no Docker state error; no matching
  Docker events were retained. Logs confirm recovery after an unclean
  interruption, not its cause. Protected local credentials and the private
  backup directory are outside the workspace with inheritance disabled;
  `backend/.env` is ignored and ACL-protected. Secret-pattern search found
  only test fixture values and credential-handling code, not a credential.
  The repository currently has zero tracked files and all project files are
  untracked, so a tracked-file baseline cannot be certified; nothing was staged
  or committed.
- **P3.5.1-08 retained validation database:** Read-only inspection found the
  previously retained `calmops_validation_p35102d_c8885b1bedcb` (owner
  `calmops_glibc_admin`, 9,680,563 bytes, no public tables or Alembic
  revision). `PUBLIC` and the app, migrator, MCP and test roles cannot connect.
  This database predates the current acceptance run and was left untouched;
  it is not a leftover created by the run-owned migration runner.
- **P3.5.1-08 migration-readiness blocker:** The one Alembic head is
  `3c8d9f4e6a10` over `59ebb7a59cce`; migration and role integration tests
  pass on disposable databases. However,
  `infrastructure/timescaledb/verify-readiness.sql` and its
  `verify-readiness.ps1` wrapper hard-code the base revision, exactly four
  public tables, and zero application hypertables. They will reject the
  telemetry schema after an approved migration. Before any permanent
  migration, add and test a version-aware post-migration readiness contract
  while preserving the existing pre-migration checks.
  `provision-roles.sql` and `verify-roles.sql` already handle telemetry tables
  conditionally and validate their runtime/MCP grants. `final-sync.ps1`'s
  base-revision assertion is a pre-migration source-synchronization check and
  should remain scoped to that purpose.
- **P3.5.1-08 editor verification:** The VS Code environment service resolves
  the existing root `.venv` at Python 3.12.10, and editor Problems checks were
  clean for the reviewed Python files. The standalone Pylance MCP environment
  continues to report Python 3.11.16; record this as a non-blocking tooling
  discrepancy and do not repeatedly update that environment.
- **P3.5.1-08 tools used:** `functions.powershell`;
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_list_databases`,
  `postgres-postgres_mcp_query` (read-only);
  `configurePythonEnvironment`, `getPythonEnvironmentInfo`,
  `getPythonExecutableCommand`, `problems`,
  `pylance-mcp-server-pylancePythonEnvironments`,
  `pylance-mcp-server-pylanceUpdatePythonEnvironment`, and
  `pylance-mcp-server-pylanceSettings`. No Context7, Exa, or Sentry tools were
  used.
- **P3.5.1-08 status:** BLOCKED pending a tested post-migration readiness
  contract and restoration of a meaningful tracked Git baseline. No permanent
  database migration or P3.5.2 implementation is authorized by this result.
- **Remaining limitations:** Detection scheduling, database query integration,
  ingestion/worker execution, automatic incident creation, correlation,
  incident lifecycle transitions, and receipt persistence remain out of scope.

## P3.5.1-08-R1 - Version-Aware Migration Readiness

- **Status:** COMPLETED subgate; P3.5.1-08 remains BLOCKED by the separate Git
  baseline gate and permanent-migration approval.
- **Implementation:** Added `-SchemaStage Base|Telemetry` to
  [verify-readiness.ps1](../../infrastructure/timescaledb/verify-readiness.ps1)
  with a safe `Base` default. Added
  [verify-readiness-telemetry.sql](../../infrastructure/timescaledb/verify-readiness-telemetry.sql)
  for exact revision `3c8d9f4e6a10`, telemetry tables, tenant constraints,
  hypertable partitioning, indexes, state constraints, trigger protection,
  role separation and credential/payload isolation.
- **Tests:** The disposable runner passed the Base and Telemetry entry-point
  contracts, upgrade/downgrade/re-upgrade, 270 full-suite tests and 14 opt-in
  telemetry integration tests. Negative telemetry readiness tests cover revision
  mismatches, missing objects, unauthorized MCP payload privilege and chunk
  interval drift; verification queries perform no persistent writes.
- **Preservation:** Permanent development and test database snapshots remained
  unchanged at `59ebb7a59cce`; the run-owned disposable database was removed.
- **Documentation:** Metric integer and floating-point semantics, in-memory
  detection receipts, evaluation-time arrival cutoffs, readiness commands and
  the final Pylance environment status were corrected in the existing README
  and architecture documents.

## P3.5.1-08-R2 - Readiness Safety Corrections

- **Status:** COMPLETED subgate; P3.5.1-08 remains BLOCKED only by the separate
  Git baseline gate and permanent-migration approval.
- **Disposable identity:** Added run-owned database-name, current database,
  current role and cluster-ID guards to the readiness fixture.
- **Telemetry contract:** Strengthened trigger enablement/function checks,
  relation ownership, primary/unique constraint definitions, hypertable
  partitioning, exact required indexes and required/prohibited privilege checks.
- **Negative tests:** Revised to assert SQLSTATE/message reasons and rollback
  each mutation before confirming readiness passes again.
- **Wrapper:** Added explicit stage/revision/SQL dispatch plan output for safe,
  infrastructure-free wrapper validation. Permanent databases must share the
  selected stage's expected revision for operational wrapper success.
- **Acceptance:** Disposable Base and Telemetry readiness contracts passed;
  upgrade/downgrade/re-upgrade passed; full backend 270 passed/18 skipped;
  migration integration 18 passed. Permanent snapshots remained unchanged and
  the run-owned disposable database was removed.

## P3.5.1-08-R3 - Secure Git Baseline

- **Status:** COMPLETED with this local baseline commit; P3.5.1-08 remains
  pending permanent-migration approval.
- **Credential remediation:** The legacy Docker Compose PostgreSQL password
  source is now the required `CALMOPS_LEGACY_POSTGRES_PASSWORD` environment
  variable; no password value or protected credential file was modified.
- **Repository gate:** Permanent databases remain at `59ebb7a59cce`; no
  permanent migration is authorized. The Git baseline is local-only and P3.5.2
  remains stopped.
- **Final migration preflight:** Verify exact constraint and index definitions,
  the effective runtime/MCP privilege matrix, both permanent revision values,
  and operational `Base`/`Telemetry` PowerShell readiness dispatch before any
  separately approved permanent migration.

## P3.5.1-08-R4-R2 - Controlled Permanent Telemetry Migration

- **Status:** COMPLETED. P3.5.1-08 and the P3.5.1 foundation are 100% complete.
- **Corrections:** Fixed the Telemetry role-membership verification to inspect
  membership recipients, effective/indirect paths and SET ROLE paths. Added
  isolated temporary-role negative testing and fixed the wrapper's command
  transport and stage-specific output validation.
- **Migration:** Protected backups and complete row-content snapshots passed
  checksum and isolated `pg_restore` validation. `calmops_test` was migrated
  first with `calmops_test_rw`; `calmops` was migrated second with
  `calmops_migrator` after a temporary, reversed Timescale hypertable-function
  grant. The reversible writer fence was restored after verification.
- **Preservation:** `calmops` remains at `3c8d9f4e6a10` with `1/1/1`
  services/incidents/evidence; `calmops_test` remains at `3c8d9f4e6a10` with
  `0/0/0`. The default tenant exists and `telemetry_events` is a one-day
  TimescaleDB hypertable.
- **Verification:** Telemetry readiness passed; 270 backend tests passed with
  18 dedicated telemetry skips; the migration integration suite previously
  passed 18 tests. Root `.venv` compileall and pip check passed. Read-only API
  smoke tests passed for root, health, database health, services, incidents and
  evidence. No run-owned disposable database remains.
- **Infrastructure:** Legacy `calmops-postgres` remains stopped. Development
  and test Redis remain healthy. Permanent role LOGIN attributes are restored
  only after the migration window and verification gates; no permanent role
  memberships or credentials were changed.

## P3.5.2 - Telemetry Ingestion and Delivery

- **Status:** BLOCKED for operational acceptance; implementation and disposable
  regression gates passed. P3.5.3 readiness is not established.
- **Integrated source:** Added the supplied telemetry authentication,
  repository, service, API router and key-format test. Registered
  `POST /api/v1/telemetry/ingest`.
- **Correctness:** Runtime authentication no longer requests a row lock on the
  read-only credential table. Added an authorized-session credential
  provisioning primitive, a configurable 10,000 pending/leased outbox
  backpressure threshold, capped exponential publish retry, fenced attempt
  updates, poison quarantine, XAUTOCLAIM recovery cursors, and receipt commit
  before Redis acknowledgement. Added a separate graceful-shutdown worker
  entry point.
- **End-to-end:** The full backend run exercised authenticated ingestion,
  durable outbox publishing to isolated Redis Streams, consumer receipt
  creation, acknowledgement and test-data cleanup on a run-unique disposable
  database. Concurrent idempotency, transaction rollback, backpressure,
  retry exhaustion, stale leases, credential role compatibility, malformed
  messages and graceful shutdown have focused regression coverage.
- **Migration/regression runner:** Root `.venv` only. Upgrade, downgrade and
  re-upgrade and both readiness SQL contracts passed on the disposable
  database. Full backend regression: 289 passed, 20 skipped. All 20 skips were
  opt-in persistence tests requiring the dedicated migration database; that
  suite then passed all 20. Disposable databases were removed.
- **Preservation:** Both permanent databases remained at `3c8d9f4e6a10`.
  `calmops` records remained services/incidents/evidence `1/1/1`;
  `calmops_test` remained `0/0/0`. No permanent telemetry rows or credentials
  were created. Legacy `calmops-postgres` remained stopped.
- **Checks:** Root `.venv` compileall, pip check and `git diff --check` passed.
- **MCP:** Used `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect` and `postgres-postgres_mcp_query` on the
  approved read-only profile. The profile verified `calmops`; it denied
  `calmops_test` connection and telemetry-table reads. The migration runner
  independently verified both permanent database snapshots. Context7 tools
  used earlier for FastAPI API compatibility were
  `context7-resolve-library-id` and `context7-query-docs`.
- **Blocker:** The runtime role intentionally cannot insert service API keys.
  The provisioning function requires an authorized writer session, but no
  dedicated least-privilege credential-provisioner role/ACL exists. Do not
  use the migrator role or change permanent role grants without separate
  approval. No permanent development credential was provisioned.
- **Initial acceptance limitation (superseded by R1 changes):** The backlog
  threshold was a soft admission check and concurrent requests could briefly
  exceed it. R1 added transaction-scoped admission serialization; the final
  disposable regression verified the admission and idempotency behavior.

## P3.5.2-R1 - Reliability corrections and restricted credential provisioning

- **Status:** BLOCKED only at the permanent provisioning approval gate.
  Disposable R1 acceptance is verified; do not provision permanent roles,
  credentials, or ACLs, and do not start P3.5.3.
- **Changes:** Authentication and revocation share a transaction-scoped
  advisory lock; ingestion persistence and authentication are verified in one
  READ COMMITTED transaction. Ingestion now rolls back the complete batch on
  failure. Reconciliation claims only due rows up to `batch_size`, persists
  jittered retry eligibility, processes the rest of a claimed batch after an
  individual Redis failure, and clears stale lease fields before terminal
  quarantine. The CLI now reports allowlisted failure categories and the
  runner distinguishes token exposure from CLI exit failure.
- **Confirmed CLI causes:** The PowerShell ACL helper passed the directory
  after `-Command`, so it became command text and `$args[0]` was null. The
  protected directory itself was readable and had a protected ACL limited to
  SYSTEM, Administrators, and the current user; no OS/security denial was
  observed. The runner also launched the CLI as a script file, which caused
  `ModuleNotFoundError` for `app`; it now invokes
  `python -m scripts.provision_service_key`. Both corrected paths were
  verified without exposing command output or secrets.
- **Focused verification:** Root `.venv` CLI diagnostic and retry tests:
  **10 passed**. `compileall`, `pip check`, and `git diff --check` passed.
- **Final disposable runner:** Revision `9f3c6b7a1d20` upgraded, downgraded,
  and re-upgraded on run-owned database `calmops_test_run_9a7ee21f023f`.
  Credential create/revoke, nonexistent-service reason, negative ACL and
  privilege checks, and service-lock checks passed. Full backend regression:
  **310 passed, 25 skipped, 0 failed**. All 25 skips were the migration-only
  tests marked as requiring the dedicated disposable migration database;
  that suite then ran separately with **25 passed, 0 skipped, 0 failed**.
- **Historical interim failures:** Before the final corrections, one
  disposable run reported **6 failed, 304 passed, 25 skipped** in the backend
  suite and **10 failed, 15 passed** in migration readiness tests. These were
  corrected (lease-state autoflush, transaction rollback/test session use,
  runner-owned service fixture data, and disposable readiness revision
  substitution); the final counts above are the current validation.
- **Disposable cleanup and permanent preservation:** The final runner removed
  the run-owned database, provisioner role, and test-owned readiness database.
  It verified both permanent snapshots unchanged at revision `3c8d9f4e6a10`:
  `calmops` services/incidents/evidence **1/1/1** and `calmops_test`
  **0/0/0**. No permanent role, ACL, credential, HBA, schema, or migration
  changes occurred. Read-only PostgreSQL MCP confirmed the development
  revision and 1/1/1 counts; direct MCP access to credential tables was denied.
- **Proposed permanent permissions (not applied):** Role
  `calmops_key_provisioner`: LOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE,
  NOREPLICATION, NOBYPASSRLS, NOINHERIT, no memberships; CONNECT only to
  `calmops`; public-schema USAGE only; EXECUTE only on
  `public.calmops_provision_service_key(uuid,text,uuid,text,timestamptz)` and
  `public.calmops_revoke_service_key(uuid,text)`. No direct credential-table,
  service-write, telemetry-write, schema-creation, or unauthorized database
  privileges. The disposable checks verified SECURITY DEFINER ownership by
  `calmops_migrator`, fixed `search_path = pg_catalog, pg_temp`, PUBLIC
  EXECUTE revocation, and effective privileges including PUBLIC.
- **Operator CLI (no secrets):**
  `python -m scripts.provision_service_key create --service-id <UUID> --token-file <protected-path> [--expires-in-days N]`
  and
  `python -m scripts.provision_service_key revoke --service-id <UUID> --public-id <32-hex-public-id>`.
- **Editor state:** `.vscode/settings.json` already points to the root `.venv`.
  Pylance environment update was attempted, but its environment query still
  reported global Python 3.11.16; command-line validation used root `.venv`
  Python 3.12.10. This editor-state mismatch does not invalidate the executed
  tests and remains to be resolved separately if it persists in VS Code.
- **MCP tools used in this continuation:** PostgreSQL
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_query`; Pylance
  `pylance-mcp-server-pylancePythonEnvironments`,
  `pylance-mcp-server-pylanceSettings`,
  `pylance-mcp-server-pylanceUpdatePythonEnvironment`, and
  `pylance-mcp-server-pylanceLSP`. No Context7, Exa, or Sentry tools were used.
- **Remaining gate:** Separate approval is required before applying
  `9f3c6b7a1d20` to either permanent database, creating the permanent
  provisioner role, changing permanent ACLs, or provisioning credentials.
