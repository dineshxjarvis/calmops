# CalmOps TimescaleDB Migration Plan

**Task:** P3.5.1-02A
**Prepared:** 2026-11-27
**Updated:** P3.5.1-08-R4-R2 permanent telemetry migration completed, 2026-12-02
**Status:** FOUNDATION FREEZE COMPLETE. The TimescaleDB candidate is the
application target at `127.0.0.1:5434`; the original PostgreSQL container is
stopped and preserved. Both permanent databases are at telemetry revision
`3c8d9f4e6a10`; Telemetry is the normal readiness stage.
**Scope:** This plan retains the historical preparation and synchronization
evidence below and records the later permanent telemetry migration. Redis was
not modified, and source/candidate containers and volumes were preserved.

## Current status: P3.5.1-08-R4-R2 migration complete

- Candidate `calmops-timescale-glibc-candidate`: PostgreSQL 17.12,
  TimescaleDB 2.32.1, system identifier `7712579221430718502`, endpoint
  `127.0.0.1:5434`. Runtime identity is `calmops` / `calmops_app_rw`;
  migration identity is `calmops` / `calmops_migrator`. Both permanent
  databases are at Alembic revision `3c8d9f4e6a10`.
- Source `calmops-postgres`, system identifier `7712178372676849702`, is
  stopped and preserved with its original volume. Redis remains healthy and
  unchanged. Development retains `1/1/1` services/incidents/evidence, while
  permanent test remains `0/0/0`.
- API GET smoke checks, role/HBA/readiness checks, TimescaleDB smoke,
  Telemetry operational readiness, backend regression and migration integration
  checks passed. Root `.venv` `compileall` and `pip check` passed.
- The protected rollback preflight passed without switching databases.
  Rollback remains separately approval-gated; source and candidate data remain
  available for reconciliation if ever required.
- **Verdict:** P3.5.1-08-R4-R2 COMPLETED; P3.5.1 foundation 100% complete.

## Historical status: P3.5.1-02D-02 closeout

- Source `calmops-postgres`: PostgreSQL 17.12, system identifier
  `7712178372676849702`. Source `calmops` is at Alembic revision
  `59ebb7a59cce` with one Service, one Incident and one Evidence;
  `calmops_test` remains empty. The read-only source MCP query found no
  active application-database sessions.
- Candidate `calmops-timescale-glibc-candidate`: PostgreSQL 17.12,
  TimescaleDB 2.32.1, system identifier `7712579221430718502`, loopback
  endpoint `127.0.0.1:5434`. Both application databases are at revision
  `59ebb7a59cce`; development data matches the source snapshot exactly and
  test data remains empty.
- The protected 15-file backup set
  `C:\Users\DELL\CalmOpsBackups\P3.5.1-02D-02\20261127T042533Z` passed its
  SHA-256 and ACL checks. Verified staging restores were promoted to the
  candidate. The former candidate databases were retained, not dropped, as
  `calmops_presync_042543z_df704f5f` and
  `calmops_test_presync_042543z_df704f5f`, with connections disabled.
- Least-privilege role provisioning passed twice after promotion without
  rotating credentials. Runtime/migrator authentication and authorization,
  disposable API operations, read-only MCP access, credential ACLs, HBA
  boundaries, ownership, default privileges and structural checks passed.
- The full data/schema parity check passed, including complete row content,
  keys, timestamps, relationships, constraints, foreign-key actions and
  indexes. TimescaleDB smoke passed; 64 regression tests passed against
  candidate `calmops_test`; root `.venv` `compileall` and `pip check` passed.
  Disposable databases were removed after identity verification.
- No application process was stopped. No active source application-database
  sessions were observed in the final read-only check, so no known application
  writer remains quiesced. Only the separately approved TimescaleDB scheduler
  sessions on the candidate were terminated to permit database renames.
  Source infrastructure and application URLs remain unchanged. Reconfirm
  source writer quiescence immediately before cutover.
- **Verdict:** READY FOR APPLICATION CUTOVER, pending separate operator
  approval. No cutover or final application URL change was performed.
- MCP tools used for the final synchronization checks:
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, `postgres-postgres_mcp_query` (read-only).
  No MCP write tool, Context7, Exa or Sentry tool was used for this execution.

## P3.5.1-02D-03 pre-cutover gate history - 2026-11-27

- The source and Redis containers still match their recorded image/volume
  identities. Source MCP inspection reports revision `59ebb7a59cce`, one
  Service, one Incident, one Evidence, and no other database sessions or open
  transactions.
- After validation-only approval, the retained candidate was started in place.
  Its image, volume, loopback endpoint and system identifier
  `7712579221430718502` match the approved target; source identifier is
  `7712178372676849702`. Non-mutating cutover preflight passes current
  identity/data parity and empty-test checks, but the enhanced role-isolation
  gate currently blocks execution as noted below.
- Read-only candidate checks passed for both application databases:
  PostgreSQL 17.12, TimescaleDB 2.32.1 and preload, locale, schema, revision
  `59ebb7a59cce`, HBA and database-specific grants. App, migrator and test
  authentication succeeded; test-role access to development was rejected.
  Alembic `current` authenticated through the candidate migrator URL and
  returned the expected revision without applying a migration. Runtime
  forbidden-operation and MCP read-only grants match. The protected 02D-02
  backup's 15 manifest files passed SHA-256 and ACL checks.
- `verify-roles.sql` fails closed because the retained candidate contains
  `calmops_validation_p35102d_c8885b1bedcb`, an extra validation database with
  no public application tables but with the TimescaleDB extension. Its
  default PUBLIC ACL allowed the four restricted CalmOps roles to connect;
  test-role access was confirmed. With remediation approval, CONNECT and
  TEMPORARY were revoked from PUBLIC on this database only. The database and
  volume remain; role verification and both read-only readiness SQL checks
  now pass, and the test role is denied with SQLSTATE 42501. A TimescaleDB
  scheduler session remains; no database/volume was deleted.
- The existing protected state file claims `source_fenced` but has no baseline
  manifest hash or configuration-backup references, while the source is
  running. It is not safe to treat the stored approval value as current or
  overwrite this state without explicit reconciliation. A protected copy of
  the old state and `backend\.env` is stored at
  `C:\Users\DELL\CalmOpsBackups\P3.5.1-02D-03\20261127T093829Z-remediation-1cacb7f4`;
  both copies passed SHA-256 verification.
- `backend\.env` has no URL assignments, so application settings currently
  fall back to legacy `localhost:5432`; migration URL is unset and no matching
  environment override exists. The private test URL currently targets
  `calmops_test_rw@localhost:5432/calmops_test`. The backend file's ACL is
  inherited and included an additional SID with FullControl. After backing it
  up, its ACL was restricted to the current user, SYSTEM, and local
  Administrators. URL contents and the test environment were not changed; the
  private test URL still targets source port 5432, and the MCP profile remains
  on source port 5432. The candidate alone remains running.
- `verify-readiness.ps1 -PostCutover` now supports checking candidate
  readiness against the protected pre-cutover manifest while the source is
  stopped. PowerShell and embedded Python syntax passed; the live target could
  not be exercised. `cutover.ps1` now runs read-only readiness and role gates,
  backs up an existing state record before replacing it, and applies private
  environment ACLs only after securing configuration backups. PowerShell
  parsing passed; the enhanced preflight fails on the unexpected validation
  database before any configuration or source change. Rollback preflight now
  safely rejects the incomplete state record; its container SQL wrapper was
  corrected and PowerShell parsing passed.
- **Verdict:** BLOCKED pending role-isolation, state, and private ACL
  reconciliation, then separate full cutover approval. The approved
  role-isolation and ACL remediations are complete. Enhanced cutover preflight
  passes parity, empty-test, readiness, extension, role, and HBA checks but
  still blocks on the inconsistent saved state. Validation-only candidate
  start and remediation approvals were received. No source fencing, URL/MCP
  configuration update, application start, API smoke test, or post-cutover
  regression run occurred.

## P3.5.1-02D-03 final cutover acceptance - 2026-11-27

- The operator explicitly approved the cutover. `cutover.ps1` passed the
  final identity, configuration, source-quiescence, parity, empty-test and
  database-role gates, saved protected configuration backups and fenced the
  source by stopping its container without removing its data volume.
- Private application, migration and test configuration now target the
  candidate via `127.0.0.1:5434`. The saved read-only PostgreSQL MCP profile
  uses `calmops_mcp_ro` against the candidate; MCP verification showed only
  SELECT table grants and no superuser, database-create or role-create rights.
- The running API passed GET-only health, database-health, service/incident
  listing and retrieval, and evidence-listing checks. Existing one Service,
  one Incident and one Evidence remain accessible. Runtime and migration
  identities were checked directly; `alembic current` returned
  `59ebb7a59cce` without executing a migration.
- Post-cutover readiness passed: development baseline parity, PostgreSQL and
  TimescaleDB readiness, HBA/role checks, transactional TimescaleDB smoke in
  the existing test database, 64 regression tests, `compileall`, and `pip
  check`. No database or volume was created or deleted during this post-cutover
  validation.
- `rollback.ps1 -Preflight` passed identity, parity and protected-backup checks
  and correctly withheld execution pending a separate rollback approval.
- Protected app/test/MCP configuration backups passed SHA-256 and ACL checks
  and are referenced in the protected cutover state. Source and candidate
  containers/volumes remain preserved; Redis is unchanged.
- MCP tools used for this cutover: `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_add_connection`, `postgres-postgres_mcp_connect`,
  `postgres-postgres_mcp_query` (read-only), and
  `postgres-postgres_mcp_remove_connection`. The temporary profile was removed
  after the existing read-only profile was switched; no PostgreSQL MCP write,
  Context7, Exa or Sentry tool was used.
- **Verdict:** CUTOVER COMPLETED — TIMESCALEDB ACTIVE.

## 1. Executive decision

The Alpine candidate below remains a locale-comparison fixture and was not
used for restoration. The selected isolated target is the validated custom
image based on the official Debian 13 PostgreSQL 17.12 image with official
TimescaleDB Debian 13/PostgreSQL 17 packages. Its base digest, package version,
repository key and checksums are pinned. The candidate passed runtime and
representative locale checks and received the separately authorized
P3.5.1-02B-02 restore and regression validation; it is not an application
cutover authorization.

```text
postgres:17.12-trixie@sha256:e711be2c7ff64c9eb8883fc87571621be6caa2f943d825a49e5d20ac5b0221d7
```

The official TimescaleDB package listing identifies
`timescaledb-2-postgresql-17=2.32.1~debian13-1712`; its declared dependencies
include the PostgreSQL 17 loader package, `postgresql-17 >= 17.12` and
`libc6 >= 2.38`. This matches the PostgreSQL major/minor and Debian package
family in the verified source baseline. Package metadata and matching install
paths are strong compatibility evidence, not proof that the extension loads or
that locale behavior matches at runtime. The isolated candidate has since
passed runtime and representative locale validation; protected backups and
the initial restore were executed under P3.5.1-02B-02. Representative
comparisons are supporting evidence, not proof of complete collation
equivalence. A final quiesced cutover snapshot and separate cutover approval
are still required.

## 2. Evidence and limits of current verification

### Repository configuration inspected

`infrastructure/docker-compose.yml` declares a `postgres:17` service named
`calmops-postgres`, publishing container port 5432 and mounting the declared
Compose volume `postgres_data` at `/var/lib/postgresql/data`. It also declares
Redis. These are repository declarations, not proof of the running container,
resolved physical volume name, image digest or current runtime configuration.
No secrets from the Compose file are reproduced here.

### Runtime verification completed 2026-11-27

- `docker info` reports Linux containers on x86_64; the host and local image
  report amd64.
- `calmops-postgres` and `calmops-redis` are both healthy. The PostgreSQL
  container uses `postgres:17`, image ID and repo digest
  `sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf`.
- The PostgreSQL container mounts the actual named volume
  `infrastructure_postgres_data` at `/var/lib/postgresql/data`. PostgreSQL
  reports that same data directory; its config and HBA files are under it.
- PostgreSQL is 17.12 (Debian 17.12-1.pgdg13+1), primary, listening on port
  5432. The image ID/repo digest is the same immutable sha256 value.
- The Compose-published port 5433 had no listening TCP socket during preflight.
- The pinned candidate manifest was pulled only after the registry index
  explicitly mapped its digest to `linux/amd64`. The local image ID is
  `sha256:e49b646d5accd64a9c9f672f314093cfb10476316b45a873d237cdf9ef0fe087`.
- `calmops-timescale-candidate` is running and healthy on
  `127.0.0.1:5433`, using the pinned image and platform `linux/amd64`. It uses
  the distinct `infrastructure_timescale_candidate_data` volume and
  `calmops-timescale-validation_net` network. The network contains only this
  candidate; the candidate has no application or Redis connection.
- Candidate PostgreSQL is 17.12, Alpine Linux 3.24.4, x86_64, using musl libc
  1.2.6. Its cluster system identifier is `7712565741704159266` and its data
  directory is `/var/lib/postgresql/data`.
- `shared_preload_libraries=timescaledb`; TimescaleDB 2.32.1 is initialized in
  `postgres` and `template1`. The reported license mode is `timescale`
  (Community/TSL). No application database was restored or created.
- The candidate bootstrap role is `calmops_candidate_admin`, absent from the
  source login-role inventory. Its password is held in an ACL-restricted file
  outside the repository; no credential is recorded here.
- The original `calmops-postgres` and `calmops-redis` remain healthy with their
  original image IDs and named volumes.
- A disposable locale-validation database was created for testing and dropped
  afterward. No disposable test object remains. No backup, source write,
  source restore, application configuration change or cutover occurred.

### Database inventory

| Database | Owner | Encoding | Locale provider | `LC_COLLATE` / `LC_CTYPE` | Recorded / actual collation version | Size (bytes) |
| --- | --- | --- | --- | --- | --- | ---: |
| `calmops` | `calmops` | UTF8 | libc (`c`) | `en_US.utf8` / `en_US.utf8` | 2.41 / 2.41 | 8,009,395 |
| `calmops_test` | `calmops_test_rw` | UTF8 | libc (`c`) | `en_US.utf8` / `en_US.utf8` | 2.41 / 2.41 | 8,197,811 |
| `postgres` | `calmops` | UTF8 | libc (`c`) | `en_US.utf8` / `en_US.utf8` | 2.41 / 2.41 | 7,602,703 |
| `template0` | `calmops` | UTF8 | libc (`c`) | `en_US.utf8` / `en_US.utf8` | unset / 2.41 | 7,602,703 |
| `template1` | `calmops` | UTF8 | libc (`c`) | `en_US.utf8` / `en_US.utf8` | 2.41 / 2.41 | 7,676,431 |

Both application databases have `plpgsql` 1.0 only; neither has TimescaleDB.
Both have Alembic revision `59ebb7a59cce` and zero rows in `services`,
`incidents` and `evidence`. Only `pg_default` and `pg_global` tablespaces are
present; no custom tablespace path needs mapping.

### Roles, grants and server settings

- `calmops` is a login superuser with `CREATEDB`, `CREATEROLE`, replication
  and `BYPASSRLS` attributes. This is existing source behavior; no role
  changes were made. Preserve it in a faithful restore unless least-privilege
  redesign is separately approved.
- `calmops_test_rw` is a login, non-superuser, non-createrole,
  non-createdb role with no role memberships. It owns `calmops_test` and its
  application tables.
- `calmops_mcp_ro` is a non-superuser login. In `calmops`, it has database
  `CONNECT`, public-schema `USAGE`, and `SELECT` on the application tables.
  Its default privileges grant `SELECT` on future public-schema tables.
- `calmops_test_rw` has effective development-database `CONNECT` through
  `PUBLIC`, but no development database `CREATE`, public-schema `CREATE`, or
  effective `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, `REFERENCES` or
  `TRIGGER` privileges on the four public tables. The HBA rejection is still
  the authentication boundary; ACL permission and HBA authentication are
  distinct checks.
- The test database has no default ACL entries; its public application tables
  are owned by `calmops_test_rw`. The read-only MCP role cannot connect to it,
  so the permitted local administrative inspection was run in a read-only
  transaction. The MCP role was not elevated.
- Both application databases contain no user-defined `public` collations and
  no columns with non-default explicit collations. Their text-based indexes
  cover `alembic_version.version_num`, `incidents.fingerprint`,
  `incidents.status` (including the service/status composite index),
  `services.container_name` and `services.name`.
- Current relevant settings: `shared_preload_libraries` is empty;
  `archive_mode=off`; `listen_addresses=*`; port 5432;
  `password_encryption=scram-sha-256`; `ssl=off`; `max_connections=100`;
  `lc_messages=en_US.utf8`.

## 3. Image compatibility, architecture and licensing

| Item | Finding |
| --- | --- |
| Exact tag | `timescale/timescaledb:2.32.1-pg17` |
| TimescaleDB | 2.32.1, official release dated 2026-11-19 |
| PostgreSQL bundled | 17.12 according to the Docker Hub image layers |
| Compatibility | Release notes explicitly support PostgreSQL 17.12 and later 17.x minors |
| Pinned digest | Linux/amd64 manifest `sha256:e49b646d5accd64a9c9f672f314093cfb10476316b45a873d237cdf9ef0fe087` |
| Observed registry platforms | Docker Hub tag page lists linux/amd64, linux/386 and linux/arm/v6 for this tag; it does not list linux/arm64 |
| Host fit | Docker reports Linux containers on x86_64; the local host is x64. |
| Base | Official Docker build uses the PostgreSQL Alpine variant. Locale compatibility is a pre-restore gate. |

The digest above is the amd64 platform manifest, not a digest asserted for a
multi-platform index. Pinning it together with `platform: linux/amd64` avoids
silently selecting another platform manifest. Do not use `latest-pg17`.
Re-check the registry digest and release notes before provisioning in case the
registry tag is republished or the approved release changes.

The standard image tag is not the `-oss` variant. The official image build
includes the Community feature set by default; the `-oss` build removes the
TSL components. Per the current official edition matrix:

- Hypertables are available in Apache 2 and Community editions.
- Continuous aggregates, retention policies and Hypercore columnstore
  capabilities are Community-edition features, not available in Apache 2-only
  mode.
- Community edition is available for self-managed installations under the
  Tiger Data License (TSL); its terms restrict offering the Community edition
  as a service. Apache 2 edition has fewer features but allows offering it as
  a service.

Confirm the organization's intended product/service model with legal counsel
before enabling TSL-only functionality. Do not switch to `-oss` if the planned
requirements include continuous aggregates, retention policies or columnstore.

TimescaleDB is a server-side PostgreSQL extension. SQLAlchemy's PostgreSQL
dialect documents `postgresql+pg8000` as a supported DBAPI URL form. The
extension does not require replacing pg8000; candidate validation must still
exercise the project's pinned `pg8000==1.31.6` and `SQLAlchemy==2.1.9`.
Context7 did not have SQLAlchemy 2.1.9 docs indexed and returned current
SQLAlchemy documentation, so runtime smoke tests remain required.

Schema design constraints for future telemetry work:

- Every unique index and primary key on a hypertable must include every
  partitioning column (at minimum the time column; include space partitioning
  columns if used). A global unique key that omits these columns cannot be
  enforced across chunks.
- Core deterministic SLO detection, incident state transitions and evidence
  correctness must work without Community-only continuous aggregates or
  columnstore. Treat those features as optional query/storage optimizations
  where practical; they must not become correctness dependencies.
- Continuous aggregates require a time-bucketed expression on the hypertable's
  time dimension; validate supported query constructs in the selected release.
- Retention and columnstore policies run as background jobs. Define retention
  windows and columnstore ordering/segmenting deliberately; do not attach
  policies to application tables during migration preparation.
- No telemetry/outbox/SLO tables, hypertables, or application migrations are
  part of this task.
- Future transactional outbox processing must distinguish durable acceptance,
  successful Redis publication and durable downstream processing completion.
  A Redis publication acknowledgement is not proof that the consumer processed
  the event. Reconcile published-but-unprocessed records with durable consumer
  receipts/offsets and idempotent replay.

### Pre-restore locale gate

Both source application databases use libc provider (`datlocprovider=c`) with
`en_US.utf8`, recorded and actual collation version 2.41. No explicit
application collations were found; the text-based indexes listed above depend
on the database default collation.

P3.5.1-02B-01 verified the candidate's actual runtime: Alpine Linux 3.24.4
with musl libc 1.2.6, versus Debian 13 with glibc 2.41 on the source. A
disposable UTF8 database using libc provider and the exact `en_US.utf8`
`LC_COLLATE`/`LC_CTYPE` names was successfully created, but its recorded and
actual collation versions were both null; the source reports 2.41 for both.
The `locale` utility was not installed in the candidate, so a full locale list
could not be enumerated; successful database creation confirms only that this
exact locale name was accepted. The same synthetic comparisons produced
different ordering. The source ordered `alpha` before `Alpha`, while the
candidate ordered `Alpha` before `alpha`; accented text also sorted
differently. Source service-name ordering was `calm-api`, `calm.api`,
`calm_api`, `Calm-API`, `calm-api-α`; candidate ordering was `Calm-API`,
`calm-api`, `calm-api-α`, `calm.api`, `calm_api`. Source fingerprint-like
values ordered `00af`, `0aaf`, `a0ff`, `A0FF`, `f00d`, `ff00`; candidate
ordering placed `A0FF` before `a0ff`. The shared sample preserved
case-sensitive equality for `alpha` on both systems. A candidate-side
disposable unique-index probe treated distinct case/accent variants as
separate values and rejected the repeated exact value. These checks do not
make the collations equivalent.

**Classification: LOCALE DECISION REQUIRED; not compatible for a strict
source-collation-preserving restore based on current evidence.** The same locale
name and successful database creation do not establish collation equivalence.
Do not restore source data or silently substitute C, C.UTF-8, ICU or another
locale. Preserve this isolated candidate for inspection. Recommend evaluating
a separately pinned Debian/glibc-based TimescaleDB image that can match the
source locale/version, then repeat locale validation. Do not pull or build an
alternative image without a separate approval.

## 4. Verified source inventory and HBA isolation

The read-only `calmops-readonly` MCP profile successfully inspected
`calmops`. It could not connect to `calmops_test` because that role lacks
database `CONNECT`; no privilege was granted to it. An authorized local
administrative session, constrained to read-only transactions, inspected
`calmops_test`, active HBA/configuration views and privileged settings.
No password, password verifier or private connection URL was selected or
printed.

`pg_hba_file_rules` reports ten parsed rules, all with null `error`, in this
effective order:

1. Local `calmops` connection for `calmops_test_rw`: `reject`.
2. IPv4 host connections to `calmops` for `calmops_test_rw`: `reject`.
3. IPv6 host connections to `calmops` for `calmops_test_rw`: `reject`.
4. Local connections to all databases/users: `trust`.
5. IPv4 loopback connections to all databases/users: `trust`.
6. IPv6 loopback connections to all databases/users: `trust`.
7-9. Local/loopback replication rules.
10. Other host connections: `scram-sha-256`.

The three specific development-database rejects precede the broader local,
loopback and host allows. No `pg_ident` mappings are configured. Connection
attempts as `calmops_test_rw` succeeded for `calmops_test` and were rejected
specifically by HBA for `calmops` on local socket, container-loopback IPv4 and
IPv6, and the Windows host's IPv4 and IPv6 TCP paths. The host TCP attempts
used the protected test URL in memory; no URL or credential was printed. No
application writes were attempted.

Database ACLs also matter: `PUBLIC` has `CONNECT` on `calmops`, so
`calmops_test_rw` does have database-level `CONNECT`; the HBA rejection is what
blocks authentication. Its effective development schema/table write
privileges are false. On `calmops_test`, `calmops_test_rw` owns the database
and application tables. The read-only MCP connection failure for
`calmops_test` is an ACL limitation and is not evidence of an HBA failure.

The earlier inventory tables and queries also verified object owners, grants,
default privileges, extensions, application row counts and Alembic revisions.
No source authentication or privilege configuration was changed.

## 5. Backup and restore preparation

No backup was created. Creating backups requires explicit approval and an
authorized source connection. The following is the proposed procedure only.

### Backup scope and handling

Back up the two databases, cluster-global roles/memberships/tablespaces,
ownership and ACLs/default ACLs, Alembic revision state, and PostgreSQL
authentication/server configuration (including referenced include files).
`pg_dump` does not back up `pg_hba.conf`, `postgresql.conf`, certificates or
container configuration.

Use a private backup directory outside the Git repository, for example
`%USERPROFILE%\CalmOpsBackups\P3.5.1-02B\<UTC timestamp>`. Restrict it with
Windows ACLs to the operator and approved administrators; encrypt it at rest
where available. Never put backups, credentials, private URLs or role hashes
under the repository.

The complete globals archive can include role password verifiers. Treat it and
any configuration containing credentials as sensitive. Do not print their
contents, command environment or connection strings. If policy requires
avoiding password verifiers, use `pg_dumpall --globals-only --no-role-passwords`
and explicitly rotate/re-provision role credentials through the approved
secret process before connectivity validation; this is not a byte-for-byte
credential recovery.

### Proposed commands (approval required; do not run in P3.5.1-02A)

Use PostgreSQL 17 client tools compatible with the source, record their exact
versions, and use a protected password file or approved prompt mechanism (not
passwords in command arguments or shell history). Quiesce application writes
for the final cutover backup so the databases represent a consistent
application-level point in time.

```powershell
pg_dumpall --globals-only --file "<private-backup>\globals.sql"
pg_dump --format=custom --create --verbose --file "<private-backup>\calmops.dump" calmops
pg_dump --format=custom --create --verbose --file "<private-backup>\calmops_test.dump" calmops_test
```

`pg_dump` captures one database at a time and custom format is compressed and
selectively restorable with `pg_restore`. `--create` preserves database
creation properties and database ACLs for `pg_restore --create`. Database
objects, owners, grants and default ACLs are included unless options suppress
them. Do not use `--no-owner` or `--no-acl` for a faithful restore. Create
roles/global objects first. `pg_dumpall --globals-only` captures
cluster-wide roles, memberships and tablespaces; it does not replace the two
custom-format database archives. `pg_dumpall` without `--globals-only` produces
a plain SQL cluster dump and is not the preferred per-database archive format
for this plan. Each `pg_dump` archive is internally consistent, but separate
database dumps and the globals dump are not one cluster-wide atomic snapshot;
keep application and worker writes quiesced until all final dumps finish.

Separately make a protected copy of the active HBA file, `pg_ident.conf`, main
configuration, all included files, relevant container configuration, and any
referenced TLS certificates/private keys or authentication files needed to
reconstruct the configured authentication path. Record source paths,
ownership, permissions and checksums; do not paste file contents into logs or
this plan. Treat private keys and authentication files as sensitive and keep
source and candidate secrets separate.

### Verification before any restore

- Check each dump command exit code and stderr for warnings; do not accept a
  partial archive.
- Compute SHA-256 checksums and record file size, UTC timestamp, PostgreSQL
  client versions and backup scope in a credential-free manifest.
- Run `pg_restore --list` on each custom archive; check for expected schemas,
  tables, sequences, `alembic_version`, and extension entries without printing
  archive contents containing sensitive values.
- Verify expected database names, owners, extensions, privileges and revision
  state against the independently collected source inventory.
- Restore into a newly provisioned, isolated candidate only. Do not use
  `--clean` against a non-disposable target.
- Validate the candidate contents, row counts, owners, grants, default
  privileges, locale/collations, extension state and Alembic revision.
- Retain the original archives and a separate untouched copy until restore
  verification and the rollback retention period are approved.

An archive listing/checksum does not prove recoverability. Restore validation
is mandatory before relying on a backup.

## 6. Isolated candidate configuration

P3.5.1-02B-01 deployed this separate configuration:
[docker-compose.timescale-candidate.yml](../../../infrastructure/docker-compose.timescale-candidate.yml).
The file was validated without rendering secret values. Its effective settings
are:

```yaml
name: calmops-timescale-validation

services:
  timescaledb:
    image: timescale/timescaledb:2.32.1-pg17@sha256:e49b646d5accd64a9c9f672f314093cfb10476316b45a873d237cdf9ef0fe087
    platform: linux/amd64
    container_name: calmops-timescale-candidate
    restart: "no"
    environment:
      POSTGRES_DB: postgres
      POSTGRES_USER: calmops_candidate_admin
      POSTGRES_PASSWORD_FILE: /run/secrets/candidate_pg_password
    secrets:
      - candidate_pg_password
    ports:
      - "127.0.0.1:5433:5432"
    volumes:
      - candidate_data:/var/lib/postgresql/data
    networks:
      - candidate
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U \"$${POSTGRES_USER}\" -d postgres"]
      interval: 5s
      timeout: 5s
      retries: 20
      start_period: 30s

volumes:
  candidate_data:
    name: infrastructure_timescale_candidate_data

networks:
  candidate:
    name: calmops-timescale-validation_net
    driver: bridge

secrets:
  candidate_pg_password:
    file: ${CALMOPS_CANDIDATE_PASSWORD_FILE:?Set to a private password file outside the repository}
```

The password was generated for `calmops_candidate_admin` and stored outside the
repository with Windows ACLs limited to the operator and SYSTEM. The secret is
mounted into the container; it is not present in the Compose file, source
environment, command arguments or documentation. `POSTGRES_DB=postgres` avoids
creating a source-named database during bootstrap. The explicitly named new
volume and distinct container name do not reference or replace the original
PostgreSQL volume/container.

Choose a bootstrap role name that does not collide with any source global role
(for example, a candidate-specific admin name). The source already has a
superuser role named `calmops`; do not initialize the candidate with that name
and then blindly restore the source globals. Inventory the candidate's
bootstrap roles against the reviewed globals dump before restore and resolve
any conflict deliberately. The source currently has only `pg_default` and
`pg_global` tablespaces, but compare all names, owners, options and locations
before restoring globals on any future source revision.

The host binding is loopback-only. Candidate HBA rules parse without errors:
local and loopback connections use the image defaults (`trust`), while other
host connections require `scram-sha-256`. The separate candidate network
currently contains only this container. Do not reuse the candidate's broad
local/loopback trust rules for a restored multi-service environment without a
separate security review. The health check verifies PostgreSQL accepts local
connections; it does not verify restored data, HBA isolation or application
health.

The image build sets `shared_preload_libraries` to include `timescaledb` in
its sample configuration and its Docker init script creates the extension in
`postgres`, `template1` and the configured `POSTGRES_DB` on first initialization.
That script only runs for a fresh data directory; it does not retrofit an
existing or restored database. Verify the effective preload setting at runtime.
After restoring the application databases, install/verify the extension
separately in `calmops` and `calmops_test`, as a privileged infrastructure
bootstrap step. Do not put extension or telemetry schema changes into an
already-applied Alembic migration.

## 7. Restore, validate and cut over

P3.5.1-02B-02 executed the approved initial backup and restore on
`calmops-timescale-glibc-candidate`, not on the Alpine/musl fixture. Steps 1-11
below were completed to the extent described. This is a restore/regression
candidate, not a synchronized cutover target. Steps 12-15 remain future work
and require separate approval.

1. **Resolve locale and approve — COMPLETED for this candidate.** The Debian/
   glibc candidate uses the source UTF8/libc `en_US.utf8` locale and matching
   recorded/actual collation version 2.41. Representative ordering and
   equality checks matched. The separately authorized backup/restore task
   proceeded on this candidate; the Alpine candidate was not used.
2. **Create and verify the initial backup — COMPLETED.** Source inspection
   found no active application writers; both source databases had zero
   application rows. Protected custom-format archives, globals and
   configuration snapshots were created and checksum/archive-list verified.
   This initial backup is not the final quiesced cutover snapshot; repeat the
   final synchronization procedure in step 13 before any cutover.
3. **Select the isolated target — COMPLETED.** The target is
   `calmops-timescale-glibc-candidate`, image
   `sha256:1ffef5d61cce5fd992f78fd9055340409e59ddcccbbf626c2219d4e3b3d44808`,
   PostgreSQL 17.12/TimescaleDB 2.32.1, separate volume
   `infrastructure_timescale_glibc_data`, and loopback-only port 5434.
   The Alpine candidate and source resources remain separate and untouched.
4. **Restore global objects — COMPLETED.** The three reviewed application
   login roles were restored with their password verifiers. No source role
   name conflicted with the candidate bootstrap role; the source has no
   custom tablespace requiring a path mapping.
5. **Restore both databases — COMPLETED.** Custom archives were restored with
   `pg_restore --create --exit-on-error`, without `--clean`, `--no-owner` or
   `--no-acl`. Database/table owners, ACLs/default privileges, UTF8/libc
   locale, collation metadata and expected objects were verified.
6. **Re-establish authentication restrictions — COMPLETED.** Candidate HBA
   rules reject `calmops_test_rw` on `calmops` for local, IPv4 and IPv6
   connections before broad SCRAM rules. Parsing reports zero errors. TCP
   and local-socket attempts confirmed test-database access and development
   database rejection; incorrect credentials were also rejected.
7. **Install TimescaleDB in app databases — COMPLETED.** Version 2.32.1 was
   installed in both restored databases; `shared_preload_libraries` contains
   `timescaledb`. Both databases report zero hypertables. No TSL-only feature
   was used.
8. **Verify driver and test target — COMPLETED.** Root `.venv` SQLAlchemy
   2.1.9/pg8000 1.31.6 connected to `127.0.0.1:5434` as
   `calmops_test_rw` on `calmops_test`, and verified PostgreSQL 17.12 and
   TimescaleDB 2.32.1. P3.5.1-02C repeated host-port and system-identifier
   checks. The test URL override existed only in the pytest child process.
9. **Verify schema and Alembic — COMPLETED.** The reusable read-only
   `infrastructure/timescaledb/verify-readiness.sql` now checks both
   databases for PostgreSQL 17, TimescaleDB 2.32.1 and preload, UTF8/libc
   locale and collation versions, database/table owners, exact application
   columns/constraints/indexes, grants, HBA rule ordering, Alembic revision
   `59ebb7a59cce`, no application hypertables and zero application rows.
   No Alembic upgrade, revision creation or migration history modification
   was performed.
10. **Exercise TimescaleDB — COMPLETED for the licensed-independent smoke
    scope.** P3.5.1-02C ran the existing smoke test in disposable
    `calmops_validation_p35102c`, verified four synthetic samples, two
    one-minute buckets (3/200 and 1/400), rejection of the invalid unique
    index with SQLSTATE `TS103`, and rollback. Only this task's disposable
    database was removed. No continuous aggregate, retention policy or
    columnstore feature was enabled or tested; licensing approval remains
    required before TSL-only functionality.
11. **Run regression and inspect persistence — COMPLETED.** The P3.5.1-02B-02
    suite passed 64 tests in 11.69 seconds; P3.5.1-02C reran all 64 tests in
    9.48 seconds against candidate `calmops_test`. `compileall` and `pip
    check` passed. Candidate post-test counts remain zero in `services`,
    `incidents` and `evidence`; both revisions remain `59ebb7a59cce`. The
    source read-only MCP check also showed zero rows and the unchanged source
    revision.
12. **Approve configuration change — NOT STARTED.** Review and approve any
    application connection/configuration changes separately. None were made
    under P3.5.1-02B-02; do not change the existing Compose file as part of
    this preparation.
13. **Synchronize the final quiesced source snapshot — NOT STARTED.** Before cutover, quiesce
    application writers and asynchronous producers and take the final source
    snapshot. The candidate restored from an earlier backup is stale; merely
    creating a final backup does not synchronize it. Restore the final globals
    and both database dumps into a clean, separately named final candidate
    volume/database, or use a separately designed and verified reconciliation
    mechanism. Do not blindly replay a full archive over an already populated
    candidate. Reapply HBA and extension setup, then repeat locale, identity,
    schema, Alembic, row-count, pg8000, disposable-feature and regression
    validations against this synchronized candidate. If full validation cannot
    complete while writes remain quiesced, do not cut over.
14. **Controlled cutover — NOT STARTED.** After final synchronization and validation, switch
    only approved application endpoints to the candidate and validate health
    and writes under monitoring. Keep the original container and volume intact.
15. **Preserve rollback — IN EFFECT.** Keep the original container definition and
    `infrastructure_postgres_data` volume untouched and recoverable. Do not
    delete, reinitialize, reuse or prune the old volume. Keep the prior
    connection configuration and backups secure through the rollback window.

The exact migration of any future telemetry or application tables/hypertables
requires a separate schema design and approved Alembic revisions. Installing
the TimescaleDB extension does not itself convert any existing table into a
hypertable.

## 8. Rollback

### Before application traffic moves

For image incompatibility, container start/health failure, extension
initialization failure, locale mismatch, failed role/database restore,
authentication or test-isolation failure, pg8000/application connectivity
failure or regression test failure:

1. Do not route application traffic to the candidate.
2. Preserve candidate logs and its separate volume for diagnosis; do not
   overwrite the source or run cleanup against the original volume.
3. Stop work on candidate validation and continue using the original instance
   only if its health has been independently confirmed.
4. Correct the candidate plan or abandon it only with explicit approval.
   Candidate cleanup is a separate, explicitly authorized operation.

### After cutover

1. Freeze application and worker writes before changing endpoints.
2. Preserve the candidate database and logs; record the last accepted write and
   last verified backup/consistency point.
3. Do not assume the old database is current. Any writes accepted after
   cutover exist only on the candidate unless a separately designed replication
   or reconciliation mechanism copied them.
4. Choose an explicit recovery path: roll forward on the candidate, or restore
   the old connection only after reconciling/replaying the post-cutover delta
   into the old database with verified idempotency and integrity checks. If
   that is impossible, document and approve the data-loss/RPO decision before
   switching back.
5. Repoint the application only after validation. Keep the original volume
   untouched and retain both candidate and backup artifacts until recovery is
   accepted.

Switching a connection string back by itself is not a safe rollback after
candidate writes have been accepted.

## 9. Acceptance status

### Preparation acceptance

| Preparation criterion | Result |
| --- | --- |
| Docker Linux/amd64 preflight; original PostgreSQL and Redis health, image identity, physical volume and data directory | PASS |
| PostgreSQL version/settings, databases, owners/sizes, extensions, roles/memberships, grants/default ACLs and existing Alembic revisions | PASS |
| Current application-row counts and source locale/collation inventory | PASS; both application databases have zero rows |
| HBA ordering, parse status and test-role local/IPv4/IPv6 authentication outcomes | PASS; development connections are rejected specifically by HBA |
| Test role effective development write privileges | PASS; none found |
| Exact pinned image/release compatibility and feature/licensing assessment | PASS based on previously recorded official registry/release evidence |
| Backup, restore, isolated provisioning, cutover and rollback procedures | PASS as planning at 02A; initial backup/restore later completed under 02B-02, with cutover still pending |
| Required review corrections A-F incorporated | PASS |
| Candidate locale runtime compatibility | Not an 02A preparation criterion; evaluated under P3.5.1-02B-01 below |

Preparation acceptance is complete. It does not imply candidate acceptance.

### P3.5.1-02B-01 Alpine candidate results (historical)

The following table records the state at completion of the initial Alpine
candidate task. Its `NOT RUN` entries were later addressed on the validated
Debian/glibc candidate under P3.5.1-02B-02.

| Candidate/runtime criterion | Result |
| --- | --- |
| Pinned manifest mapping, image pull, amd64 identity, candidate health, volume/network and loopback port | PASS |
| PostgreSQL 17.12 / Alpine 3.24.4 / musl 1.2.6 identity and cluster system identifier | VERIFIED |
| `shared_preload_libraries`, TimescaleDB 2.32.1 initialization in `postgres` and `template1`, Community license mode | PASS |
| Candidate HBA parsing and authentication rules | PASS; no parse errors, local/loopback rules use trust and the general host rule uses SCRAM |
| Candidate bootstrap role distinct from source login roles; private credential ACL | PASS |
| Exact source locale database creation | PASS by locale name; candidate recorded/actual collation versions are null |
| Source versus candidate sample collation behavior | DIFFERENT; case/accent, service-name and fingerprint-like ordering differs |
| Strict source collation preservation | LOCALE DECISION REQUIRED; do not restore application data to this candidate |
| Root `.venv` pg8000 connection to candidate bootstrap and disposable locale database | PASS |
| Disposable locale database | Created for validation and removed; no test objects remain |
| Timescale hypertable/time-bucket/unique-index partition smoke test | NOT RUN; locale gate did not pass |
| Protected backups, restore recovery, app-database extension setup, Alembic parity, 64-test suite | NOT RUN at 02B-01; subsequently completed under 02B-02 |
| Application configuration change, cutover or rollback execution | NOT STARTED |
| Original PostgreSQL/Redis containers, image IDs and named volumes | PRESERVED and healthy |

**Historical 02B-01 verdict: LOCALE DECISION REQUIRED.** The Alpine candidate
remains preserved as a locale-comparison fixture and was not used for source
restoration. The locale decision for the isolated restore target was resolved
through R2 validation of the Debian/glibc candidate; current restore and test
results follow.

### P3.5.1-02B-02 current candidate acceptance

| Candidate/runtime criterion | Result |
| --- | --- |
| Protected backups and SHA-256/archive-list verification | PASS; private ACL-restricted backup directory and manifest |
| Global role restoration and database restore | PASS; both owners, ACLs/default ACLs and expected objects verified |
| Candidate database locale and collation metadata | PASS; UTF8/libc `en_US.utf8`, recorded/actual version 2.41 |
| Candidate test-role HBA isolation | PASS; local/IPv4/IPv6 rules precede SCRAM; parse errors 0 |
| Test role development database authentication | PASS; HBA rejects TCP and local-socket attempts; no effective development write privileges |
| TimescaleDB extension in restored app databases | PASS; 2.32.1 installed in both, no hypertables |
| Root `.venv` pg8000 and 64-test regression suite | PASS; all 64 tests passed against candidate `calmops_test` |
| Post-test application records and Alembic revision | PASS; zero rows in the three application tables; both at `59ebb7a59cce` |
| Original PostgreSQL/Redis/Alpine containers and volumes | PRESERVED and healthy |
| Application URL change, cutover or rollback execution | NOT STARTED |

P3.5.1-02B-02 and the automated infrastructure-validation scope of
P3.5.1-02C are complete. P3.5.1-02D remains **NOT STARTED** and covers
separately approved final synchronization, application cutover and rollback
execution. The initial candidate restore is not a final cutover snapshot. Do
not change application URLs, create telemetry/outbox/SLO schema, modify
applied migrations, alter the original volume or remove the original
container.

### P3.5.1-02C cutover prerequisites and decision

| Validation | Result |
| --- | --- |
| Candidate image, cluster ID, volume/network and loopback port | PASS; approved image and cluster `7712579221430718502`, port `127.0.0.1:5434` |
| Both databases' PostgreSQL/TimescaleDB, locale, schema, owner, grants, HBA, revision and row-count checks | PASS; read-only SQL executed separately in each database |
| pg8000 candidate endpoint and test-role isolation | PASS; expected test DB identity and development HBA rejection |
| Disposable TimescaleDB smoke test and cleanup | PASS; test database removed, application databases unchanged |
| Root `.venv` regression, `compileall` and `pip check` | PASS; 64 tests, compilation and dependency check succeeded |
| Source PostgreSQL/Redis preservation and source row/revision check | PASS; original images/volumes healthy, source revision and zero-row baseline unchanged |
| Application cutover, final quiesced sync or persistent URL changes | NOT STARTED |

Cutover remains **BLOCKED** pending two security reviews and final data
synchronization:

- The application configuration currently uses role `calmops`, which has
  PostgreSQL superuser, `CREATEDB` and `CREATEROLE` attributes. Provision and
  approve a least-privilege runtime role and test it before any traffic switch;
  no role attributes were changed during P3.5.1-02C.
- The private test URL file inherits a Windows ACL that grants read access to
  `CodexSandboxUsers`. Review and restrict that ACL without exposing its
  contents before cutover. It was not changed by this task.
- Runtime URL consumers are `backend/app/core/config.py` and
  `backend/app/core/database.py`; Alembic obtains the same setting through
  `backend/migrations/env.py`; test runs use the process override and
  `backend/app/tests/conftest.py`. No persistent endpoint was changed.
- Before cutover, quiesce application writers and asynchronous producers,
  create a new consistent globals/database snapshot, and restore it into a
  clean, separately named target or use a separately reviewed reconciliation
  mechanism. Do not replay a full archive over the already populated
  candidate. Reapply candidate HBA and extension setup and repeat validation
  while source writes remain quiesced.
- No TSL-only feature was enabled. Licensing approval is required before
  using any TSL-only capability.

### P3.5.1-02D-01 least-privilege and credential-security gate

**Status: BLOCKED; no implementation or database mutation was performed.**
The Docker CLI could not reach its Linux engine, so candidate identity, live
role memberships, ownership, effective privileges, default privileges, PUBLIC
grants, HBA rules, candidate credential-file ACLs, authentication, and
authorization could not be inspected or tested. PostgreSQL MCP profile
discovery was attempted but MCP lifecycle negotiation timed out before the
server initialized. No PostgreSQL MCP query succeeded.

Local code inspection found that application runtime and Alembic currently
share `DATABASE_URL`; tests separately validate the
`CALMOPS_TEST_DATABASE_URL` target as `calmops_test_rw` on `calmops_test`.
Existing repository operations read application tables and insert/update
Service, Incident, and Evidence data; no application delete operation was
found. Required database privileges must still be confirmed against the
candidate and exercised with actual logins before any role matrix is accepted.

The private test URL file ACL is inherited and unprotected. Its inherited
principals are the current user SID
`S-1-5-21-118719320-3705663633-477991084-1002` (FullControl), SYSTEM
(`S-1-5-18`, FullControl), Administrators (`S-1-5-32-544`, FullControl), and
`CodexSandboxUsers` (`S-1-5-21-118719320-3705663633-477991084-1003`,
ReadAndExecute). The same rules were observed on parent directories. No ACL
entry was changed because the dependency of authorized tooling on the
`CodexSandboxUsers` access could not be safely ruled out. No credentials were
generated and no candidate password file was inspected or modified.

No provisioning scripts, SQL, app configuration, or readiness validators
were changed. The required implementation remains outstanding: candidate-only
runtime/migrator roles and explicit grants; non-escalating ownership/default
privileges; strict credential ACL gating; schema-definition and disposable
database identity/concurrency checks; and authentication/authorization/API
and regression tests. The readiness checks still use the pre-hardening owner
expectations and name-only constraint/index checks.

Before resuming, restore Docker Linux-engine access and PostgreSQL MCP
read-only profile availability, then repeat candidate identity and catalog
preflight. Resolve the `CodexSandboxUsers` ACL requirement with the host/tool
owner before changing that inherited grant. When later final synchronization
is separately authorized, do not assume source globals or database dumps
contain these candidate-only roles or grants: after restoring the final
quiesced snapshot, recreate/reapply the approved role attributes, passwords
from private files, database CONNECT boundaries, schema/table ownership,
explicit runtime grants, migration ownership, default privileges, and HBA
isolation on the final candidate, then rerun the security and application
readiness checks. No final synchronization or cutover was performed here.

### P3.5.1-02D-01-R1 implementation closeout

The isolated candidate now has separate `calmops_app_rw` and
`calmops_migrator` login roles. Runtime privileges are limited to Services
`SELECT/INSERT/UPDATE`, Incidents `SELECT/INSERT`, Evidence `SELECT/INSERT`,
and Alembic `SELECT`. The runtime role has no DELETE, TRUNCATE, DDL,
extension, ownership, TEMP, privileged membership or cluster-administration
privilege. It cannot connect to `calmops_test` or `postgres`.

The migrator is a non-superuser login without database/role creation or
cluster-administration attributes. It owns the public schema and application
tables in the candidate. It cannot connect to `calmops_test` or `postgres`.
Migrator default privileges do not grant runtime access to future objects;
future migrations must explicitly grant runtime privileges.

Cryptographic credentials were created outside the repository. The test URL
file inheritance was disabled and its ACL restricted to the current user,
SYSTEM and Administrators; the role credential files use the same SID boundary.
No password or URL was recorded in source files or reports.

Authentication and authorization passed for runtime and migrator roles.
The runtime passed disposable API create/read/update/deactivate/incident/
evidence tests and DELETE/DDL/truncate/Alembic/extension denials. Migrator
create/alter/drop and cluster-administration denials passed. The 64-test suite
passed against candidate `calmops_test`; compileall and pip check passed.

PostgreSQL MCP initialization succeeded through
`postgres-postgres_mcp_list_connection_profiles` and
`postgres-postgres_mcp_connect`. No MCP query or write tool was used.
Candidate-only catalog checks were performed through authorized local
administration.

The security gate for this candidate phase is PASSED. Cutover remains
BLOCKED until a separately authorized quiesced source snapshot is synchronized
to a clean target and candidate HBA, ownership, grants and credentials are
reapplied and revalidated. No final synchronization or cutover was performed.

### P3.5.1-02D-01-R2 source parity and validator corrections

The readiness SQL now rejects persistent rows only in `calmops_test`.
Development row counts are not assumed to be zero. The PowerShell wrapper
compares source and candidate schema signatures for all public columns,
constraint definitions, foreign-key actions, and index definitions, excluding
ownership and security attributes. It also compares complete Services,
Incidents, and Evidence records in read-only REPEATABLE READ transactions;
UUIDs, timestamps, foreign-key relationships, evidence content, and metadata
participate in equality. Run the final check while source writers remain
quiesced so the source-side transaction represents the final source state.

The role verifier explicitly denies runtime UPDATE on Incidents and Evidence.
Credential provisioning now hardens and verifies the private directory before
password generation/reuse, verifies existing file ACLs before reading secrets,
and verifies protected file ACLs before database provisioning. Role login
checks run without logging credentials.

Validation passed for candidate structural checks on both databases, all 64
candidate regression tests, PowerShell parsing, `compileall`, and `pip check`.
The end-to-end readiness wrapper correctly blocked on current data drift:
source `calmops` has one record in each application table, while the initial
candidate restore has none. Its unique disposable smoke database was cleaned
up. No source records were changed. Final quiesced synchronization remains
NOT STARTED; parity must pass against that final state before cutover.

### P3.5.1-02D-02 final synchronization preflight (historical checkpoint)

The following preflight record captures the state before replacement approval;
it is superseded by the current closeout at the beginning of this plan.

The final-sync implementation is present in
[infrastructure/timescaledb/final-sync.ps1](../../../infrastructure/timescaledb/final-sync.ps1)
and
[infrastructure/timescaledb/verify-data-parity.sql](../../../infrastructure/timescaledb/verify-data-parity.sql).
Its read-only preflight verifies every backup checksum, both live cluster
identities, source and candidate snapshots, and the generated staging/retained
database names before any replacement.

Latest verified backup set:
`C:\Users\DELL\CalmOpsBackups\P3.5.1-02D-02\20261127T042533Z`
(15 files; all SHA-256 values match the manifest; private ACL gate passed).
Source cluster `7712178372676849702` and candidate cluster
`7712579221430718502` are PostgreSQL 17.12. All four application databases
remain at Alembic revision `59ebb7a59cce`. Source development has one Service,
one Incident and one Evidence; source test and both candidate databases are
empty. Deterministic complete row and schema hashes still match the captured
source/candidate manifests.

No matching host FastAPI, worker or pytest process, unidentified running
container, active source transaction or candidate application-database client
was detected. No process was stopped. Runtime/migrator authentication and
authorization, disposable API operations, migration DDL and probe cleanup
passed against an isolated candidate-only database.

The replacement plan is to restore source archives to the unique candidate
staging databases, verify full schema and data parity, rename existing
candidate databases to `calmops_presync_042543z_df704f5f` and
`calmops_test_presync_042543z_df704f5f`, then promote the staging databases.
The existing candidate databases are retained and not dropped. Candidate
roles, grants, TimescaleDB extension, HBA isolation and credentials are
reapplied or revalidated after promotion.

**Approval gate:** No staging restore, database rename/replacement, source
mutation, application URL change or cutover has occurred. Obtain explicit
operator approval for this exact candidate-only replacement before running
the apply phase. After synchronization, keep writers quiesced until the
operator approves cutover or explicitly resumes source operation.

## 11. P3.5.1-02B-01-R1 - Debian/glibc alternative research

### Research findings

No candidate was built or provisioned in this research task. The source and
existing Alpine candidate were not changed.

**Option A - official TimescaleDB HA image.** Tiger Data publishes
`timescale/timescaledb-ha:pg17.12-ts2.32.1`; registry metadata currently
identifies an amd64 manifest `sha256:ec20214eb23b9320ac76e4dae9595874a353092bc67fbbab77d190e798bd88c9`
and index `sha256:2491132fa6cf3621955727de400c33d1132d504628ca7617eee4d0ea571eaccf`.
The upstream HA image is Ubuntu-based, not Debian-based, and bundles
orchestrator/backup/pooling components (including Patroni and pgBackRest).
It is a maintained official distribution but adds operational components and
does not preserve the source Debian/glibc baseline. It remains a possible
fallback only if its actual libc and locale behavior pass isolated validation.

**Option B - official Debian packages on the official PostgreSQL image
(recommended for validation).** Registry metadata for
`postgres:17.12-trixie` identifies Debian `trixie-slim`, PostgreSQL 17.12,
and the amd64 manifest pinned above. Its OCI index is
`sha256:97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9`.
The official PostgreSQL Trixie Dockerfile installs PGDG PostgreSQL 17 under
`/usr/lib/postgresql/17`; Timescale's package listing identifies the
PostgreSQL 17 package/loader family and the exact Debian 13 build
`2.32.1~debian13-1712`. The package requires `postgresql-17 >= 17.12` and
`libc6 >= 2.38`; the source is PostgreSQL 17.12/Debian 13/glibc 2.41. These
facts indicate a plausible package fit without introducing a second server
binary, provided the base's installed PGDG package satisfies dependencies.
Before any build, inspect the simulated package transaction and fail if it
would replace or upgrade PostgreSQL unexpectedly. The official general
installation guide warns that an existing PostgreSQL installation can cause
errors and recommends building from source when retaining it. Therefore,
layering the official binary package onto the official PostgreSQL image is a
candidate package fit, not yet a vendor-verified container recipe; the isolated
APT transaction and runtime checks are mandatory. The main package is 76.1 MB
download / 473 MB installed and publishes SHA-256
`91e8cd7446f0df52a02735e52fae868cea4f2002aa308dae4094c15193d7e36b`. The exact
loader package version is also listed; its SHA-256 is
`5f84d96bf2c0ce4cfef220ff52a986594422845b80aaeaac9ec528e06f097149`.

Packagecloud's official generated Trixie source list uses a dedicated
`signed-by` keyring. The official key was independently parsed and its
OpenPGP fingerprints computed from the downloaded public-key bytes:

- Primary key: `1005FB68604CE9B8F6879CF759F18EDF47F24417`
- Signing subkey: `0641009A8366FDE4444A7B62E7391C94080429FF`

The signing subkey's 64-bit key ID matches `E7391C94080429FF` in the
Packagecloud key endpoint URL. The `libc6` package minimum does not prove the
resulting image has glibc 2.41 or source-equivalent locale behavior. The
package is the Community/TSL distribution; confirm license terms before
enabling TSL-only functionality. Keep continuous aggregates, retention and
columnstore optional optimizations, not correctness dependencies.

The approved Dockerfile artifact is
[infrastructure/timescaledb/Dockerfile](../../../infrastructure/timescaledb/Dockerfile).
It copies the verified binary public keyring
[archive-keyring.gpg](../../../infrastructure/timescaledb/archive-keyring.gpg),
checks that it contains only the approved primary key and signing subkey, and
uses it through APT `signed-by`. The primary fingerprint is
`1005FB68604CE9B8F6879CF759F18EDF47F24417`; the full signing-subkey
fingerprint is `0641009A8366FDE4444A7B62E7391C94080429FF`. Packagecloud's
official GPG page identifies the repository key file, while the Timescale
packaging issue records the full signer fingerprint reported by Debian's APT
verifier; the repository signature was then accepted by `apt-get update`.
The image build verifies both package SHA-256 values and prints separate
simulated APT plans before package installation. Preserve the official
PostgreSQL entrypoint and data directory; the image build does not initialize
the extension or make application schema changes.

**Option C - build from source.** Official TimescaleDB build documentation
supports release-tagged source builds against PostgreSQL 15-17 and requires a
C compiler and CMake (documented minimum 3.15), using the target server's
`pg_config`. A multi-stage build can omit compilers from the runtime image,
but requires maintaining the build toolchain, PostgreSQL headers, runtime
libraries, source/tag verification, and security rebuild cadence. This is a
fallback, not simpler or more supportable than the available matching official
Debian binary packages.

**Option D - accept Alpine/musl locale semantics.** The current application
databases contain zero application records; logical restore would rebuild
indexes, so no existing index corruption has been demonstrated. However, the
verified sample ordering differs between the source glibc and candidate musl
environments, while the candidate reports no collation version. This is
evidence of observable ordering differences, not proof of a specific
uniqueness failure. Service-name equality/uniqueness, text pagination,
case-sensitive comparisons, fingerprint normalization/order, deterministic
receipts and cross-environment replay would need focused behavioral tests.
Accepting this change requires an explicit product/operator decision and
regression evidence; it is not recommended as an implicit migration default.

### Alternatives decision matrix

| Option | PostgreSQL / Timescale compatibility | Locale | Official support and updates | Build / reproducibility | Storage / development cost | Operations / licensing | Application risk |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A. Official HA image | Exact PG 17.12 / TS 2.32.1 tag and amd64 manifest verified | Ubuntu/glibc, not source Debian; runtime comparison required | Official maintained image; upstream HA stack | Pull-only, digest pinning is simple | Larger image; no custom build | Additional HA tooling; Community/TSL terms | Medium: distro/locale shift and extra components |
| B. Debian 13 package extension | Official PG17.12 Trixie base plus official Debian13/PG17.12 packages; isolated install and TimescaleDB smoke test passed | Debian 13/glibc 2.41, libc `en_US.utf8`, recorded/actual collation 2.41; representative source ordering/equality and unique-index checks matched | Official PostgreSQL image and signed Tiger Data Packagecloud packages; repository signer, package versions and checksums verified | Pinned base digest, public keyring fingerprints, package checksums and inspected APT transactions | Main package is 76.1 MB download / 473 MB installed | Lowest added operational footprint; runtime license mode is `timescale`; no TSL-only features were exercised | Ready for separately approved backup/restore preparation; sample parity does not prove complete collation equivalence |
| C. Source build | Feasible for supported PG17 if built against exact `pg_config`; not executed | Can use same Debian/glibc base | Official source, but local build/update responsibility | Highest toolchain, provenance and reproducibility burden | Build infrastructure and ongoing rebuild cost | Extra maintenance; edition/license still applies | Medium: build/runtime drift and maintenance risk |
| D. Keep Alpine semantics | Existing PG17.12/TS2.32.1 candidate is runtime-connected, but hypertable smoke test was skipped | Known musl behavior differs in representative ordering | Official image | No extra build; reproducible by pinned digest | No additional build; behavioral test/documentation cost | Smallest immediate operations; Community/TSL terms | High until application text behavior is explicitly accepted |

**Ranking for this project:** B first (closest source platform with official
binary packages and low added operational complexity), A second (official and
easy to pin, but Ubuntu-based with extra HA components), C third (feasible but
creates continuing build/provenance burden), and D fourth (requires an explicit
behavioral change decision despite its low immediate cost).

### P3.5.1-02B-01-R2 implementation and validation

- **Preflight and pinned build inputs:** Docker was running Linux/amd64;
  port 5434 and all candidate resource names were available. The pinned
  `postgres:17.12-trixie` amd64 manifest
  `sha256:e711be2c7ff64c9eb8883fc87571621be6caa2f943d825a49e5d20ac5b0221d7`
  was reverified. A private password file outside the repository has
  user/SYSTEM-only ACLs. The built image digest is
  `sha256:1ffef5d61cce5fd992f78fd9055340409e59ddcccbbf626c2219d4e3b3d44808`.
- **Package security and APT transaction:** The binary keyring held exactly
  one approved primary key and its signing subkey. APT accepted the signed
  Packagecloud Trixie metadata. TimescaleDB and loader package version
  `2.32.1~debian13-1712` matched their pinned SHA-256 checksums:
  `91e8cd7446f0df52a02735e52fae868cea4f2002aa308dae4094c15193d7e36b` and
  `5f84d96bf2c0ce4cfef220ff52a986594422845b80aaeaac9ec528e06f097149`.
  Both repository and local-package simulated transactions contained only the
  two expected TimescaleDB packages. Actual installation changed no PostgreSQL,
  libc or libpq packages; PostgreSQL remained 17.12 at the same binary and
  `pg_config` paths.
- **Candidate identity and isolation:** `calmops-timescale-glibc-candidate`
  is healthy on loopback-only `127.0.0.1:5434`, with the distinct volume
  `infrastructure_timescale_glibc_data` and network
  `calmops-timescale-glibc-validation_net`. The network contains only this
  candidate. Runtime is Debian 13.8, PostgreSQL 17.12, glibc 2.41,
  TimescaleDB 2.32.1, and UTF8/libc `en_US.utf8`. System identifier:
  `7712579221430718502`. `shared_preload_libraries=timescaledb`; the extension
  library and control files resolve through PostgreSQL 17's `pg_config` paths.
- **Authentication:** Local, loopback and general host HBA rules use
  `scram-sha-256`; the published port is bound only to `127.0.0.1`. Correct
  credentials succeeded through SQLAlchemy 2.1.9/pg8000 1.31.6, and an
  incorrect password was rejected with SQLSTATE `28P01`.
- **Locale gate:** The disposable database matched the source's UTF8/libc
  provider, `en_US.utf8` collate/type, and recorded/actual collation version
  `2.41`. Source and candidate produced identical ordering for the recovered
  case, accented (`cafe`, `café`, `Cafe`, `Café`), service-name, and
  fingerprint-like samples; case/accent equality results also matched.
  Candidate unique-index testing accepted distinct case/accent values and
  rejected an exact duplicate. These representative comparisons are
  supporting evidence, not proof of complete collation equivalence.
- **TimescaleDB and connectivity smoke test:** The supplied SQL script
  created TimescaleDB 2.32.1 and a disposable hypertable, inserted four
  synthetic samples, and asserted the two expected one-minute buckets and
  averages (200 and 400). The invalid unique index was rejected with the
  release-specific SQLSTATE `TS103`; the assertion was narrowly updated from
  `feature_not_supported` to `SQLSTATE 'TS103'`. The transaction rolled back;
  post-test checks found no schema or hypertable. The disposable database was
  then dropped. `SELECT 1`, database/server identity, and extension version
  were verified over pg8000 before cleanup. Runtime license mode is
  `timescale`; no TSL-only features were used.
- **Preservation and status at R2 closeout:** The original PostgreSQL and
  Redis containers, volumes, and Alpine candidate remained healthy and
  unchanged. No source database writes, backup, restore, application
  configuration change, migration or cutover had occurred yet. P3.5.1-02B-02
  was awaiting separate authorization at that checkpoint and was subsequently
  completed as recorded in section 10.
- **R2 verdict at that checkpoint:** **READY FOR BACKUP AND RESTORE** as
  readiness only; no backup, restore or cutover had yet been performed.

### R1 closeout record (historical at R1 completion)

- **Research outcome:** Alternative identified; Option B is recommended for
  isolated validation, not approved for restoration or cutover.
- **Completed in this task:** Official image/package metadata research,
  amd64 manifest inspection, alternatives matrix, full primary/subkey
  fingerprint computation, Dockerfile, Compose and SQL smoke-test artifact
  creation, and documentation updates. The Dockerfile was not built. Compose
  `config --quiet` validation passed with a non-secret placeholder path; no
  service was built or started. The SQL smoke test was not executed.
- **Not completed:** Local package-byte checksum verification, apt transaction
  validation, image build/pull, candidate provisioning, runtime locale
  equivalence, TimescaleDB smoke tests, backups, restore or regression tests.
- **Approval needed:** A separate task authorizing isolated image build/pull
  and candidate provisioning. The existing Alpine candidate and source
  infrastructure remain untouched.
- **P3.5.1-02B-02:** NOT STARTED; no backups or restoration are authorized by
  this research outcome.

## 12. Sources and MCP record

Official references:

- [TimescaleDB 2.32.1 release notes](https://github.com/timescale/timescaledb/releases/tag/2.32.1)
- [Docker Hub TimescaleDB 2.32.1-pg17 tag and platform manifests](https://hub.docker.com/r/timescale/timescaledb/tags?name=2.32.1-pg17)
- [Docker Hub Linux/amd64 image manifest details](https://hub.docker.com/layers/timescale/timescaledb/2.32.1-pg17/images/sha256-e49b646d5accd64a9c9f672f314093cfb10476316b45a873d237cdf9ef0fe087)
- [Docker Hub Timescale HA PG17.12/TS2.32.1 tag and manifests](https://hub.docker.com/r/timescale/timescaledb-ha/tags?name=pg17.12-ts2.32.1)
- [Official TimescaleDB Docker image repository](https://github.com/timescale/timescaledb-docker)
- [Official TimescaleDB Docker init script](https://github.com/timescale/timescaledb-docker/blob/main/docker-entrypoint-initdb.d/000_install_timescaledb.sh)
- [TimescaleDB supported platforms](https://www.tigerdata.com/docs/get-started/timescaledb-supported-platforms)
- [TimescaleDB editions and licensing/features](https://www.tigerdata.com/docs/get-started/choose-your-path/timescaledb-editions)
- [TimescaleDB hypertable index requirements](https://www.tigerdata.com/docs/learn/hypertables/hypertable-indexes)
- [PostgreSQL 17.12 release and security announcement](https://www.postgresql.org/about/news/postgresql-187-1712-1616-1520-1425-and-19-rc-2-released-3442/)
- [PostgreSQL 17 backup and restore](https://www.postgresql.org/docs/17/backup-dump.html), [`pg_dump`](https://www.postgresql.org/docs/17/app-pgdump.html), [`pg_dumpall`](https://www.postgresql.org/docs/17/app-pg-dumpall.html), and [`pg_restore`](https://www.postgresql.org/docs/17/app-pgrestore.html)
- [PostgreSQL 17 HBA rules](https://www.postgresql.org/docs/17/auth-pg-hba-conf.html) and [locale providers](https://www.postgresql.org/docs/17/locale.html)
- [SQLAlchemy PostgreSQL dialect documentation](https://docs.sqlalchemy.org/en/21/dialects/postgresql.html#pg8000)
- [Official TimescaleDB HA image repository](https://github.com/timescale/timescaledb-docker-ha)
- [Official TimescaleDB Debian package repository](https://packagecloud.io/timescale/timescaledb)
- [TimescaleDB 2.32.1 Debian 13/PostgreSQL 17 package metadata](https://packagecloud.io/timescale/timescaledb/packages/debian/trixie/timescaledb-2-postgresql-17_2.32.1~debian13-1712_amd64.deb)
- [TimescaleDB 2.32.1 PostgreSQL 17 loader package metadata](https://packagecloud.io/timescale/timescaledb/packages/debian/trixie/timescaledb-2-loader-postgresql-17_2.32.1~debian13-1712_amd64.deb)
- [Packagecloud-generated Debian Trixie signed repository configuration](https://packagecloud.io/install/repositories/timescale/timescaledb/config_file.list?os=debian&dist=trixie&source=script)
- [Packagecloud TimescaleDB public key](https://packagecloud.io/timescale/timescaledb/gpgkey)
- [Packagecloud TimescaleDB GPG signature information](https://packagecloud.io/app/timescale/timescaledb/gpg)
- [TimescaleDB Debian 13 signing-key issue and maintainer resolution](https://github.com/timescale/timescaledb/issues/7582)
- [TimescaleDB Debian 13 APT signer-fingerprint issue](https://github.com/timescale/timescaledb/issues/8871)
- [Official TimescaleDB APT package test workflow](https://github.com/timescale/timescaledb/blob/main/.github/workflows/apt-packages.yaml)
- [Official PostgreSQL 17 Trixie Dockerfile](https://github.com/docker-library/postgres/blob/master/17/trixie/Dockerfile)
- [Official PostgreSQL Docker Hub 17.12-trixie tag](https://hub.docker.com/_/postgres)
- [Official PostgreSQL 17.12-trixie amd64 manifest details](https://hub.docker.com/layers/library/postgres/17.12-trixie/images/sha256-e711be2c7ff64c9eb8883fc87571621be6caa2f943d825a49e5d20ac5b0221d7)
- [TimescaleDB source-build documentation](https://docs.tigerdata.com/self-hosted/latest/install/installation-source/)
- [TimescaleDB installation guidance and existing-PostgreSQL warning](https://www.tigerdata.com/docs/get-started/choose-your-path/install-timescaledb)

MCP tools invoked:

- P3.5.1-02B-02 PostgreSQL MCP:
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect` and `postgres-postgres_mcp_query` were used
  read-only. The `calmops-readonly` profile connected successfully; source
  database metadata, role inventory and application row/revision queries
  succeeded. Its `pg_database_size` query was denied for `calmops_test`, and
  access to `pg_hba_file_rules` was denied. Authorized local administrative
  read-only queries verified the inaccessible metadata/HBA details. No MCP
  write tool was invoked.
- P3.5.1-02B-01 PostgreSQL MCP:
  `postgres-postgres_mcp_list_connection_profiles`,
  `postgres-postgres_mcp_connect`, and `postgres-postgres_mcp_query` were
  invoked. The read-only `calmops-readonly` connection succeeded. Read-only
  queries for source locale/version metadata, representative text ordering and
  source login roles succeeded.
- Context7 and Exa were not used during P3.5.1-02B-01; no new external
  research was needed.
- Earlier P3.5.1-02A compatibility research: Context7
  `context7-resolve-library-id` and `context7-query-docs`; Exa
  `exa-web_search_exa`. This historical research remains documented from the
  prior task.
- P3.5.1-02A-R1 PostgreSQL MCP:
  `postgres-postgres_mcp_list_connection_profiles` succeeded;
  `postgres-postgres_mcp_connect` succeeded for `calmops` and correctly failed
  for `calmops_test` with database `CONNECT` denied to the read-only role;
  `postgres-postgres_mcp_db_context` succeeded for `calmops`;
  `postgres-postgres_mcp_query` succeeded for accessible inventory, role,
  privilege, extension, revision and row-count queries. Queries requiring
  test-database access or privileged HBA/settings views were denied, and were
  completed using the authorized local administrative read-only path. A
  schema-privileges view query and an aggregate query also returned errors;
  catalog queries replaced them. No MCP role was elevated.
- P3.5.1-02B-01-R1 used Exa official-source searches for HA image, Debian
  package and source-build research; a later Exa search was rate-limited.
  `functions.web_fetch` retrieved Packagecloud Trixie repository configuration,
  public key, TimescaleDB and loader package metadata, and Tiger Data install
  guidance. The Docker Hub tag-page fetch returned 404. Docker
  `buildx imagetools inspect` read registry manifest metadata for the official
  Postgres and Timescale HA tags without pulling either image.
- Follow-up authorization covered key verification and creation of the
  Dockerfile and isolated Compose configuration; no build or provisioning was
  authorized or run. `functions.powershell` downloaded the official public
  key to a temporary file and invoked root `.venv` Python to compute the
  primary and signing-subkey OpenPGP fingerprints. The temporary key file was
  removed. The Dockerfile is at
  [infrastructure/timescaledb/Dockerfile](../../../infrastructure/timescaledb/Dockerfile);
  Compose is at
  [docker-compose.timescale-glibc.yml](../../../infrastructure/docker-compose.timescale-glibc.yml).
- Sentry was not used; no relevant application runtime exception occurred.
