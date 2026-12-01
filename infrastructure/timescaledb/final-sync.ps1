[CmdletBinding()]
param(
    [string]$BackupDirectory,
    [switch]$ApproveCandidateReplacement
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$SourceContainer = 'calmops-postgres'
$CandidateContainer = 'calmops-timescale-glibc-candidate'
$RedisContainer = 'calmops-redis'
$ExpectedSourceImage = 'sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf'
$ExpectedRedisImage = 'sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe'
$ExpectedCandidateImage = 'sha256:1ffef5d61cce5fd992f78fd9055340409e59ddcccbbf626c2219d4e3b3d44808'
$ExpectedCandidateVolume = 'infrastructure_timescale_glibc_data'
$ExpectedCandidateNetwork = 'calmops-timescale-glibc-validation_net'
$ExpectedSystemIdentifier = '7712579221430718502'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$TestEnvironmentFile = Join-Path $env:LOCALAPPDATA 'CalmOps\calmops-test.env'
$CandidatePasswordFile = $null
$HelperPath = Join-Path $env:TEMP (
    'calmops-final-sync-' + [guid]::NewGuid().ToString('N') + '.py'
)

function Get-ContainerInspection {
    param([Parameter(Mandatory)][string]$Name)

    $result = & docker inspect $Name 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "Required container $Name is unavailable."
    }
    return (($result -join "`n") | ConvertFrom-Json)[0]
}

function Assert-CandidateIdentity {
    $candidate = Get-ContainerInspection -Name $CandidateContainer
    if ($candidate.Name.TrimStart('/') -ne $CandidateContainer -or
        $candidate.State.Status -ne 'running' -or
        $candidate.State.Health.Status -ne 'healthy' -or
        $candidate.Image -ne $ExpectedCandidateImage) {
        throw 'Candidate container identity or health differs from the approved target.'
    }

    $volume = @($candidate.Mounts | Where-Object {
        $_.Type -eq 'volume' -and
        $_.Destination -eq '/var/lib/postgresql/data'
    })
    $networks = @($candidate.NetworkSettings.Networks.PSObject.Properties.Name)
    $ports = @($candidate.NetworkSettings.Ports.'5432/tcp')
    if ($volume.Count -ne 1 -or $volume[0].Name -ne $ExpectedCandidateVolume -or
        $networks.Count -ne 1 -or $networks[0] -ne $ExpectedCandidateNetwork -or
        $ports.Count -ne 1 -or $ports[0].HostIp -ne '127.0.0.1' -or
        $ports[0].HostPort -ne '5434') {
        throw 'Candidate volume, network, or loopback endpoint differs from the approved target.'
    }

    $secretMount = @($candidate.Mounts | Where-Object {
        $_.Destination -eq '/run/secrets/pg_password' -and
        $_.RW -eq $false
    })
    if ($secretMount.Count -ne 1 -or
        -not (Test-Path -LiteralPath $secretMount[0].Source -PathType Leaf)) {
        throw 'Candidate administrator credential file is unavailable or writable by the container.'
    }
    $script:CandidatePasswordFile = $secretMount[0].Source
    Assert-CredentialFileAcl -Path $script:CandidatePasswordFile

    $identitySql = [Convert]::ToBase64String(
        [Text.Encoding]::UTF8.GetBytes(
            'SELECT system_identifier::text FROM pg_control_system();'
        )
    )
    $identityShell = 'set -eu; PGPASSWORD=`cat /run/secrets/pg_password`; export PGPASSWORD; printf %s ' +
        $identitySql +
        ' | base64 -d | psql -X -v ON_ERROR_STOP=1 -A -t -h 127.0.0.1 -p 5432 -U calmops_glibc_admin -d postgres'
    $identityShell64 = [Convert]::ToBase64String(
        [Text.Encoding]::UTF8.GetBytes($identityShell)
    )
    $pythonIdentity = & docker exec $CandidateContainer sh -c (
        'echo ' + $identityShell64 + ' | base64 -d | sh'
    )
    if ($LASTEXITCODE -ne 0 -or
        $pythonIdentity.Trim() -ne $ExpectedSystemIdentifier) {
        throw 'Candidate cluster system identifier differs from the approved target.'
    }
}

function Assert-CredentialFileAcl {
    param([Parameter(Mandatory)][string]$Path)

    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) {
        throw 'Credential ACL gate failed: inheritance is enabled.'
    }
    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $systemSid = 'S-1-5-18'
    $administratorsSid = 'S-1-5-32-544'
    $allowed = @($userSid, $systemSid, $administratorsSid)
    $rules = @($acl.Access)
    foreach ($rule in $rules) {
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value
        if ($sid -notin $allowed -or
            $rule.AccessControlType -ne
                [Security.AccessControl.AccessControlType]::Allow) {
            throw 'Credential ACL gate failed: unexpected principal or deny rule.'
        }
    }
    foreach ($sid in @($userSid, $systemSid)) {
        $sidRules = @($rules | Where-Object {
            $_.IdentityReference.Translate(
                [Security.Principal.SecurityIdentifier]
            ).Value -eq $sid
        })
        if (-not (@($sidRules | Where-Object {
            ($_.FileSystemRights -band [Security.AccessControl.FileSystemRights]::Read) -eq
                [Security.AccessControl.FileSystemRights]::Read
        }).Count)) {
            throw 'Credential ACL gate failed: current user or SYSTEM lacks read access.'
        }
    }
    $userWriteRights = [Security.AccessControl.FileSystemRights]::WriteData `
        -bor [Security.AccessControl.FileSystemRights]::AppendData `
        -bor [Security.AccessControl.FileSystemRights]::WriteExtendedAttributes `
        -bor [Security.AccessControl.FileSystemRights]::WriteAttributes `
        -bor [Security.AccessControl.FileSystemRights]::Delete `
        -bor [Security.AccessControl.FileSystemRights]::ChangePermissions `
        -bor [Security.AccessControl.FileSystemRights]::TakeOwnership
    if (@($rules | Where-Object {
        $_.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value -eq $userSid -and
        ($_.FileSystemRights -band $userWriteRights) -ne 0
    }).Count) {
        throw 'Credential ACL gate failed: current user can modify the credential file.'
    }
}

function Assert-DirectoryAcl {
    param([Parameter(Mandatory)][string]$Path)

    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) {
        throw 'Backup directory ACL must disable inheritance.'
    }
    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $allowed = @($userSid, 'S-1-5-18', 'S-1-5-32-544')
    foreach ($rule in $acl.Access) {
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value
        if ($sid -notin $allowed -or
            $rule.AccessControlType -ne
                [Security.AccessControl.AccessControlType]::Allow) {
            throw 'Backup directory ACL contains an unexpected principal or deny rule.'
        }
    }
    foreach ($sid in $allowed) {
        $required = if ($sid -eq $userSid) {
            [Security.AccessControl.FileSystemRights]::Modify
        }
        else {
            [Security.AccessControl.FileSystemRights]::FullControl
        }
        $sidRules = @($acl.Access | Where-Object {
            $_.IdentityReference.Translate(
                [Security.Principal.SecurityIdentifier]
            ).Value -eq $sid
        })
        if (-not (@($sidRules | Where-Object {
            ($_.FileSystemRights -band $required) -eq $required
        }).Count)) {
            throw 'Backup directory ACL is missing required SID access.'
        }
    }
}

function New-PrivateDirectory {
    param([Parameter(Mandatory)][string]$Path)

    if (Test-Path -LiteralPath $Path) {
        throw 'Refusing to reuse an existing backup directory.'
    }
    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $security = New-Object Security.AccessControl.DirectorySecurity
    $security.SetAccessRuleProtection($true, $false)
    $inheritance = [Security.AccessControl.InheritanceFlags]::ContainerInherit `
        -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit
    $security.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
        $userSid,
        [Security.AccessControl.FileSystemRights]::Modify,
        $inheritance,
        [Security.AccessControl.PropagationFlags]::None,
        [Security.AccessControl.AccessControlType]::Allow
    )))
    foreach ($sidText in @('S-1-5-18', 'S-1-5-32-544')) {
        $sid = New-Object Security.Principal.SecurityIdentifier($sidText)
        $security.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
            $sid,
            [Security.AccessControl.FileSystemRights]::FullControl,
            $inheritance,
            [Security.AccessControl.PropagationFlags]::None,
            [Security.AccessControl.AccessControlType]::Allow
        )))
    }
    [IO.Directory]::CreateDirectory($Path, $security) | Out-Null
    Assert-DirectoryAcl -Path $Path
}

function Assert-InfrastructureIdentity {
    $dockerOs = & docker info --format '{{.OSType}}' 2>$null
    if ($LASTEXITCODE -ne 0 -or $dockerOs.Trim() -ne 'linux') {
        throw 'Docker Linux engine is unavailable.'
    }
    $source = Get-ContainerInspection -Name $SourceContainer
    $redis = Get-ContainerInspection -Name $RedisContainer
    if ($source.State.Status -ne 'running' -or
        $source.State.Health.Status -ne 'healthy' -or
        $source.Image -ne $ExpectedSourceImage -or
        -not ($source.Mounts | Where-Object {
            $_.Type -eq 'volume' -and $_.Name -eq 'infrastructure_postgres_data'
        })) {
        throw 'Source PostgreSQL identity differs from the approved source.'
    }
    if ($redis.State.Status -ne 'running' -or
        $redis.State.Health.Status -ne 'healthy' -or
        $redis.Image -ne $ExpectedRedisImage -or
        -not ($redis.Mounts | Where-Object {
            $_.Type -eq 'volume' -and $_.Name -eq 'infrastructure_redis_data'
        })) {
        throw 'Redis identity differs from the existing infrastructure.'
    }
    Assert-CandidateIdentity
}

function Assert-NoApplicationWriters {
    $processes = @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match '^(python|pythonw|uvicorn|pytest|celery|rq|dramatiq)(\.exe)?$' -and
        $_.CommandLine -match '(?i)(uvicorn|fastapi|pytest|celery|rq worker|dramatiq|app\.main)'
    })
    if ($processes.Count -gt 0) {
        throw 'An application server, worker, or test process is running; no process was stopped.'
    }

    $containers = @(& docker ps --format '{{.Names}}|{{.Image}}')
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not enumerate running containers for writer verification.'
    }
    foreach ($entry in $containers) {
        $parts = $entry -split '\|', 2
        if ($parts.Count -ne 2) {
            throw 'Could not identify a running container safely.'
        }
        $name = $parts[0]
        $image = $parts[1]
        if ($name -in @($SourceContainer, $CandidateContainer, $RedisContainer)) {
            continue
        }
        if ($image -match '(?i)postgres-mcp') {
            continue
        }
        throw 'An unidentified running container could be an application writer; no container was stopped.'
    }
}

function Get-PythonWorkflow {
    return @'
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

SOURCE_CONTAINER = "calmops-postgres"
CANDIDATE_CONTAINER = "calmops-timescale-glibc-candidate"
EXPECTED_SOURCE_SYSTEM_ID = "7712178372676849702"
EXPECTED_SYSTEM_ID = "7712579221430718502"
DATABASES = ("calmops", "calmops_test")
TABLE_QUERIES = {
    "services": "SELECT id, name, description, environment, container_name, is_active, created_at, updated_at FROM public.services ORDER BY id",
    "incidents": "SELECT id, service_id, title, description, severity, status, fingerprint, detected_at, resolved_at, created_at FROM public.incidents ORDER BY id",
    "evidence": "SELECT id, incident_id, evidence_type, source, content, metadata_json, collected_at FROM public.evidence ORDER BY id",
}
SCHEMA_QUERIES = {
    "columns": "SELECT table_name, column_name, udt_name, data_type, character_maximum_length, numeric_precision, numeric_scale, datetime_precision, is_nullable, column_default, is_identity, identity_generation, is_generated, generation_expression FROM information_schema.columns WHERE table_schema = 'public' ORDER BY table_name, ordinal_position",
    "constraints": "SELECT conname, contype, pg_get_constraintdef(oid, false), convalidated, condeferrable, condeferred FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY conname",
    "indexes": "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' ORDER BY tablename, indexname",
}

def fail(message):
    raise SystemExit(message)

def run(command, input_bytes=None, check=True):
    result = subprocess.run(command, input=input_bytes, capture_output=True, check=False)
    if check and result.returncode:
        fail("A database backup or restore command failed; detailed output was suppressed.")
    return result

def current_candidate_password():
    return Path(os.environ["CALMOPS_CANDIDATE_PASSWORD_FILE"]).read_text(
        encoding="utf-8"
    ).rstrip("\r\n")

def source_url():
    backend = Path(os.environ["CALMOPS_BACKEND_DIR"])
    raw = dotenv_values(backend / ".env").get("DATABASE_URL")
    if not raw:
        fail("Source database configuration is unavailable.")
    url = make_url(raw)
    if (url.drivername, url.username, url.database, url.port) != (
        "postgresql+pg8000", "calmops", "calmops", 5432
    ) or url.host not in ("localhost", "127.0.0.1", "::1"):
        fail("Source database configuration does not target the approved local source.")
    return url.set(host="127.0.0.1", port=5432)

def engines():
    src = source_url()
    candidate = URL.create(
        "postgresql+pg8000",
        username="calmops_glibc_admin",
        password=current_candidate_password(),
        host="127.0.0.1",
        port=5434,
        database="postgres",
    )
    return src, candidate

def normalize(value):
    if isinstance(value, UUID):
        return str(value)
    if hasattr(value, "_mapping"):
        return [normalize(item) for item in value]
    if hasattr(value, "isoformat"):
        result = value.isoformat()
        if result.endswith("+00:00"):
            result = result[:-6] + "Z"
        return result
    if isinstance(value, dict):
        return {str(k): normalize(v) for k, v in sorted(value.items(), key=lambda p: str(p[0]))}
    if isinstance(value, (list, tuple)):
        return [normalize(v) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return {"base64": base64.b64encode(value).decode("ascii")}
    return value

def stable_hash(value):
    payload = json.dumps(
        normalize(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()

def check_writers(engine, database):
    with engine.connect() as connection:
        count = connection.execute(text(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = :db AND pid <> pg_backend_pid() "
            "AND backend_type = 'client backend' "
            "AND (state = 'active' OR xact_start IS NOT NULL)"
        ), {"db": database}).scalar_one()
    if count:
        fail("Active database transactions were detected; synchronization stopped.")

def snapshot(engine, database):
    check_writers(engine, database)
    db_engine = engine.execution_options()
    if engine.url.database != database:
        db_engine = create_engine(engine.url.set(database=database), pool_pre_ping=True)
        owned = True
    else:
        owned = False
    try:
        with db_engine.connect() as connection:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            identity = connection.execute(text(
                "SELECT current_database(), current_user, current_setting('server_version'), "
                "(SELECT version_num FROM public.alembic_version)"
            )).one()
            if identity[0] != database or not identity[2].startswith("17.12"):
                fail("Database identity or PostgreSQL version did not match the approved baseline.")
            if identity[3] != "59ebb7a59cce":
                fail("An application database is not at the approved Alembic revision.")
            data = {}
            for name, query in TABLE_QUERIES.items():
                rows = connection.execute(text(query)).all()
                data[name] = {
                    "rows": len(rows),
                    "sha256": stable_hash(rows),
                }
            schema = {
                name: connection.execute(text(query)).all()
                for name, query in SCHEMA_QUERIES.items()
            }
            connection.rollback()
        return {
            "database": database,
            "role": identity[1],
            "revision": identity[3],
            "counts": {name: data[name]["rows"] for name in TABLE_QUERIES},
            "tables": data,
            "schema_sha256": stable_hash(schema),
        }
    finally:
        if owned:
            db_engine.dispose()

def server_identity(engine):
    with engine.connect() as connection:
        return connection.execute(text(
            "SELECT system_identifier::text, current_setting('server_version') "
            "FROM pg_control_system()"
        )).one()

def query_config_paths(engine, database):
    with engine.connect() as connection:
        rows = connection.execute(text(
            "SELECT current_setting('hba_file'), current_setting('ident_file'), "
            "current_setting('config_file')"
        )).one()
    return {"hba_file": rows[0], "ident_file": rows[1], "config_file": rows[2]}

def source_psql(password, database, sql):
    script = (
        "IFS= read -r PGPASSWORD; export PGPASSWORD; "
        "psql -X -qAt -v ON_ERROR_STOP=1 -F '|' "
        f"-h 127.0.0.1 -p 5432 -U calmops -d {database} -f -"
    )
    proc = run(
        ["docker", "exec", "-i", SOURCE_CONTAINER, "bash", "-o", "pipefail", "-c", script],
        (password + "\n" + sql).encode("utf-8"),
    )
    return proc.stdout.decode("utf-8").strip()

def candidate_psql(database, sql):
    if not re.fullmatch(r"[a-z0-9_]{1,63}", database):
        fail("Candidate database name was invalid.")
    encoded_sql = base64.b64encode(sql.encode("utf-8"))
    script = (
        "set -euo pipefail; PGPASSWORD=$(cat /run/secrets/pg_password); export PGPASSWORD; "
        "base64 -d | psql -X -qAt -v ON_ERROR_STOP=1 -F '|' "
        f"-h 127.0.0.1 -p 5432 -U calmops_glibc_admin -d {database} -f -"
    )
    result = run(
        ["docker", "exec", "-i", CANDIDATE_CONTAINER, "bash", "-o", "pipefail", "-c", script],
        encoded_sql,
    )
    return result.stdout.decode("utf-8").strip()

def dump_source(password, database):
    script = (
        "IFS= read -r PGPASSWORD; export PGPASSWORD; "
        f"pg_dump --format=custom --username=calmops --dbname={database} | base64 -w0"
    )
    output = run(
        ["docker", "exec", "-i", SOURCE_CONTAINER, "bash", "-o", "pipefail", "-c", script],
        (password + "\n").encode("utf-8"),
    ).stdout
    try:
        archive = base64.b64decode(output, validate=True)
    except Exception:
        fail("Source backup archive encoding was invalid.")
    if not archive.startswith(b"PGDMP"):
        fail("Source backup archive signature was invalid.")
    return archive

def dump_candidate(database):
    script = (
        "set -euo pipefail; PGPASSWORD=$(cat /run/secrets/pg_password); export PGPASSWORD; "
        f"pg_dump --format=custom --host=127.0.0.1 --port=5432 "
        f"--username=calmops_glibc_admin --dbname={database} | base64 -w0"
    )
    output = run(
        ["docker", "exec", CANDIDATE_CONTAINER, "bash", "-o", "pipefail", "-c", script]
    ).stdout
    try:
        archive = base64.b64decode(output, validate=True)
    except Exception:
        fail("Candidate backup archive encoding was invalid.")
    if not archive.startswith(b"PGDMP"):
        fail("Candidate backup archive signature was invalid.")
    return archive

def dump_globals_source(password):
    script = (
        "IFS= read -r PGPASSWORD; export PGPASSWORD; "
        "pg_dumpall --globals-only --no-role-passwords --username=calmops | base64 -w0"
    )
    raw = run(
        ["docker", "exec", "-i", SOURCE_CONTAINER, "bash", "-o", "pipefail", "-c", script],
        (password + "\n").encode("utf-8"),
    ).stdout
    try:
        result = base64.b64decode(raw, validate=True)
    except Exception:
        fail("Source global metadata backup encoding was invalid.")
    if re.search(rb"(?im)^\s*(CREATE|ALTER)\s+ROLE\b[^\n]*\bPASSWORD\b", result):
        fail("Source globals unexpectedly contain password material.")
    return result

def dump_globals_candidate():
    script = (
        "set -euo pipefail; PGPASSWORD=$(cat /run/secrets/pg_password); export PGPASSWORD; "
        "pg_dumpall --globals-only --no-role-passwords --username=calmops_glibc_admin | base64 -w0"
    )
    raw = run(["docker", "exec", CANDIDATE_CONTAINER, "bash", "-o", "pipefail", "-c", script]).stdout
    try:
        result = base64.b64decode(raw, validate=True)
    except Exception:
        fail("Candidate global metadata backup encoding was invalid.")
    if re.search(rb"(?im)^\s*(CREATE|ALTER)\s+ROLE\b[^\n]*\bPASSWORD\b", result):
        fail("Candidate globals unexpectedly contain password material.")
    return result

def validate_archive(archive, expected_database):
    listing = run(
        ["docker", "exec", "-i", CANDIDATE_CONTAINER, "sh", "-c", "base64 -d | pg_restore --list"],
        base64.b64encode(archive),
    ).stdout.decode("utf-8", errors="replace")
    if expected_database not in listing and "DATABASE" not in listing:
        fail("Custom archive contents did not identify the expected database.")
    for relation in ("services", "incidents", "evidence", "alembic_version"):
        if f"TABLE public {relation} " not in listing:
            fail("Custom archive is missing an expected application table.")

def copy_config(container, paths, output_dir, prefix):
    copied = {}
    source_parent = str(Path(paths["config_file"]).parent).replace("\\", "/")
    for label, remote in paths.items():
        if not remote or not remote.startswith("/"):
            fail("Database configuration path was invalid.")
        name = f"{prefix}-{label}.conf"
        destination = output_dir / name
        result = run(["docker", "cp", f"{container}:{remote}", str(destination)], check=False)
        if result.returncode:
            if label == "ident_file":
                continue
            fail("Could not preserve a required PostgreSQL configuration file.")
        copied[label] = name
    auto_conf = f"{source_parent}/postgresql.auto.conf"
    destination = output_dir / f"{prefix}-postgresql.auto.conf"
    result = run(["docker", "cp", f"{container}:{auto_conf}", str(destination)], check=False)
    if result.returncode == 0:
        copied["postgresql.auto.conf"] = destination.name
    return copied

def file_hash(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")

def prepare():
    output = Path(os.environ["CALMOPS_BACKUP_DIRECTORY"])
    source_engine_url, candidate_url = engines()
    source_engine = create_engine(source_engine_url, pool_pre_ping=True)
    candidate_engine = create_engine(candidate_url, pool_pre_ping=True)
    try:
        source_id = server_identity(source_engine)
        candidate_id = server_identity(candidate_engine)
        if source_id[0] != EXPECTED_SOURCE_SYSTEM_ID or not source_id[1].startswith("17.12"):
            fail("Source cluster identity was not the approved baseline.")
        if candidate_id[0] != EXPECTED_SYSTEM_ID or not candidate_id[1].startswith("17.12"):
            fail("Candidate cluster identity was not the approved target.")
        source_states = {db: snapshot(source_engine, db) for db in DATABASES}
        candidate_states = {db: snapshot(candidate_engine, db) for db in DATABASES}
        if any(any(state["counts"].values()) for state in candidate_states.values()):
            fail("Candidate application databases contain unexpected records.")
        if any(source_states[db]["schema_sha256"] != candidate_states[db]["schema_sha256"] for db in DATABASES):
            fail("Source and candidate application schema definitions differ.")
        source_paths = query_config_paths(source_engine, "calmops")
        candidate_paths = query_config_paths(candidate_engine, "calmops")
        source_password = source_engine_url.password
        for database in DATABASES:
            source_archive = dump_source(source_password, database)
            validate_archive(source_archive, database)
            (output / f"source-{database}.dump").write_bytes(source_archive)
            candidate_archive = dump_candidate(database)
            validate_archive(candidate_archive, database)
            (output / f"candidate-{database}.dump").write_bytes(candidate_archive)
        (output / "source-globals-no-passwords.sql").write_bytes(
            dump_globals_source(source_password)
        )
        (output / "candidate-globals-no-passwords.sql").write_bytes(
            dump_globals_candidate()
        )
        source_config = copy_config(SOURCE_CONTAINER, source_paths, output, "source")
        candidate_config = copy_config(CANDIDATE_CONTAINER, candidate_paths, output, "candidate")
        final_source_states = {db: snapshot(source_engine, db) for db in DATABASES}
        if final_source_states != source_states:
            fail("Source data or schema changed while backups were being made.")
        data_manifest = {
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "source_system_identifier": source_id[0],
            "candidate_system_identifier": candidate_id[0],
            "source": source_states,
            "candidate_before_replacement": candidate_states,
            "source_configuration_files": source_config,
            "candidate_configuration_files": candidate_config,
            "candidate_configuration_paths": candidate_paths,
        }
        write_json(output / "data-manifest.json", data_manifest)
    finally:
        source_engine.dispose()
        candidate_engine.dispose()

    files = sorted(path for path in output.iterdir() if path.is_file() and path.name != "backup-manifest.json")
    manifest = {
        "run_id": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + os.urandom(4).hex(),
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_container": SOURCE_CONTAINER,
        "candidate_container": CANDIDATE_CONTAINER,
        "candidate_system_identifier": EXPECTED_SYSTEM_ID,
        "files": {path.name: file_hash(path) for path in files},
    }
    write_json(output / "backup-manifest.json", manifest)
    return {
        "action": "prepare",
        "backup_directory": str(output),
        "source_counts": {db: data_manifest["source"][db]["counts"] for db in DATABASES},
        "candidate_counts": {db: data_manifest["candidate_before_replacement"][db]["counts"] for db in DATABASES},
        "file_count": len(files),
        "backup_hashes": manifest["files"],
        "candidate_system_identifier": candidate_id[0],
    }

def verify_backup(output):
    manifest_path = output / "backup-manifest.json"
    if not manifest_path.is_file():
        fail("A verified backup manifest is required before restoration.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("candidate_system_identifier") != EXPECTED_SYSTEM_ID:
        fail("Backup manifest candidate identity mismatch.")
    for filename, expected in manifest["files"].items():
        path = output / filename
        if not path.is_file() or file_hash(path) != expected:
            fail("A backup checksum did not match the verified manifest.")
    data = json.loads((output / "data-manifest.json").read_text(encoding="utf-8"))
    created = datetime.fromisoformat(manifest["created_at_utc"])
    if (datetime.now(timezone.utc) - created).total_seconds() > 86400:
        fail("Backup is older than 24 hours; create a fresh final snapshot.")
    return manifest, data

def preflight(output):
    backup_manifest, data = verify_backup(output)
    source_url_value, candidate_url = engines()
    source_engine = create_engine(source_url_value, pool_pre_ping=True)
    candidate_engine = create_engine(candidate_url, pool_pre_ping=True)
    candidate_admin = create_engine(candidate_url.set(database="postgres"), pool_pre_ping=True)
    try:
        source_id = server_identity(source_engine)
        candidate_id = server_identity(candidate_engine)
        if (
            source_id[0] != EXPECTED_SOURCE_SYSTEM_ID
            or source_id[0] != data["source_system_identifier"]
            or not source_id[1].startswith("17.12")
        ):
            fail("Source identity differs from the verified backup.")
        if (
            candidate_id[0] != EXPECTED_SYSTEM_ID
            or candidate_id[0] != data["candidate_system_identifier"]
            or not candidate_id[1].startswith("17.12")
        ):
            fail("Candidate identity differs from the verified backup.")
        expected_hba = backup_manifest["files"].get("candidate-hba_file.conf")
        hba_path = data["candidate_configuration_paths"]["hba_file"]
        active_hba = run(
            ["docker", "exec", CANDIDATE_CONTAINER, "sha256sum", hba_path]
        ).stdout.decode("ascii").split()[0]
        if not expected_hba or active_hba != expected_hba:
            fail("Candidate HBA differs from the verified backup.")
        extension_versions = {}
        for database in DATABASES:
            extension_engine = create_engine(
                candidate_url.set(database=database),
                pool_pre_ping=True,
            )
            try:
                with extension_engine.connect() as connection:
                    extension_version = connection.execute(text(
                        "SELECT extversion FROM pg_extension WHERE extname='timescaledb'"
                    )).scalar_one_or_none()
            finally:
                extension_engine.dispose()
            if extension_version != "2.32.1":
                fail("Candidate application database lacks the approved TimescaleDB version.")
            extension_versions[database] = extension_version
        source_now = {db: snapshot(source_engine, db) for db in DATABASES}
        candidate_now = {db: snapshot(candidate_engine, db) for db in DATABASES}
        if source_now != data["source"]:
            fail("Source snapshot differs from the verified backup.")
        if candidate_now != data["candidate_before_replacement"]:
            fail("Candidate snapshot differs from the verified backup.")
        run_id = backup_manifest["run_id"].replace("-", "_")[-16:].lower()
        stage_names = [
            f"calmops_stage_{run_id}",
            f"calmops_test_stage_{run_id}",
        ]
        retained_names = [
            f"calmops_presync_{run_id}",
            f"calmops_test_presync_{run_id}",
        ]
        with candidate_admin.connect() as connection:
            existing = set(connection.execute(text("SELECT datname FROM pg_database")).scalars())
        if set(retained_names) & existing:
            fail("A generated retained database name already exists.")
        present_stages = set(stage_names) & existing
        if present_stages and present_stages != set(stage_names):
            fail("Only part of the generated staging database pair exists.")
        if present_stages:
            for stage_name, source_name, owner in (
                (stage_names[0], "calmops", "calmops_migrator"),
                (stage_names[1], "calmops_test", "calmops_test_rw"),
            ):
                stage_engine = create_engine(
                    candidate_url.set(database=stage_name),
                    pool_pre_ping=True,
                )
                try:
                    stage_state = snapshot(stage_engine, stage_name)
                    with stage_engine.connect() as connection:
                        stage_metadata = connection.execute(text(
                            "SELECT pg_get_userbyid(d.datdba), "
                            "(SELECT pg_get_userbyid(nspowner) FROM pg_namespace "
                            "WHERE nspname='public'), "
                            "(SELECT extversion FROM pg_extension "
                            "WHERE extname='timescaledb') "
                            "FROM pg_database d WHERE d.datname=:name"
                        ), {"name": stage_name}).one()
                finally:
                    stage_engine.dispose()
                expected = data["source"][source_name]
                if (
                    stage_state["tables"] != expected["tables"]
                    or stage_state["schema_sha256"] != expected["schema_sha256"]
                    or stage_metadata != (owner if source_name == "calmops_test" else "calmops", owner, "2.32.1")
                ):
                    fail("Existing staging database does not match the verified source restore.")
        return {
            "preflight": "passed",
            "backup_run_id": backup_manifest["run_id"],
            "backup_file_sha256": backup_manifest["files"],
            "source_system_identifier": source_id[0],
            "source_postgresql": source_id[1],
            "candidate_system_identifier": candidate_id[0],
            "candidate_postgresql": candidate_id[1],
            "candidate_timescaledb": extension_versions,
            "candidate_hba_sha256": active_hba,
            "staging_reuse": bool(present_stages),
            "source_revision": {db: source_now[db]["revision"] for db in DATABASES},
            "source_counts": {db: source_now[db]["counts"] for db in DATABASES},
            "candidate_counts": {db: candidate_now[db]["counts"] for db in DATABASES},
            "candidate_targets": ["calmops", "calmops_test"],
            "staging_databases": stage_names,
            "retained_presync_databases": retained_names,
            "replacement_strategy": (
                "Restore and verify source archives in uniquely named candidate-only staging "
                "databases; rename current candidate databases to retained presync names; "
                "promote staging databases; do not drop the retained databases."
            ),
        }
    finally:
        source_engine.dispose()
        candidate_engine.dispose()
        candidate_admin.dispose()

def candidate_sql(engine, sql):
    if server_identity(engine)[0] != EXPECTED_SYSTEM_ID:
        fail("Candidate identity changed before a database mutation.")
    autocommit_engine = create_engine(
        engine.url,
        pool_pre_ping=True,
        isolation_level="AUTOCOMMIT",
    )
    try:
        with autocommit_engine.connect() as connection:
            connection.exec_driver_sql(sql)
    except Exception as error:
        state = sqlstate(error)
        operation = sql.split(None, 1)[0].upper()
        fail(f"Candidate {operation} mutation failed ({state or type(error).__name__}).")
    finally:
        autocommit_engine.dispose()

def restore_archive(archive, role, database):
    if not re.fullmatch(r"[a-z0-9_]{1,63}", database):
        fail("Disposable restore database name was invalid.")
    script = (
        "set -euo pipefail; PGPASSWORD=$(cat /run/secrets/pg_password); export PGPASSWORD; "
        "base64 -d | pg_restore --exit-on-error --no-owner --no-acl "
        f"--role={role} --host=127.0.0.1 --port=5432 "
        f"--username=calmops_glibc_admin --dbname={database}"
    )
    result = run(
        ["docker", "exec", "-i", CANDIDATE_CONTAINER, "bash", "-o", "pipefail", "-c", script],
        base64.b64encode(archive),
        check=False,
    )
    if result.returncode:
        fail("Candidate staging restore failed; staging databases were retained for inspection.")

def apply(output):
    backup_manifest, data = verify_backup(output)
    source_url_value, candidate_url = engines()
    source_engine = create_engine(source_url_value, pool_pre_ping=True)
    candidate_engine = create_engine(candidate_url, pool_pre_ping=True)
    candidate_admin = create_engine(candidate_url.set(database="postgres"), pool_pre_ping=True)
    run_id = backup_manifest["run_id"].replace("-", "_")[-16:].lower()
    stage_dev = f"calmops_stage_{run_id}"
    stage_test = f"calmops_test_stage_{run_id}"
    old_dev = f"calmops_presync_{run_id}"
    old_test = f"calmops_test_presync_{run_id}"
    names = (stage_dev, stage_test, old_dev, old_test)
    def assert_sync_identities():
        if server_identity(source_engine)[0] != data["source_system_identifier"]:
            fail("Source identity changed before a candidate mutation.")
        if server_identity(candidate_engine)[0] != EXPECTED_SYSTEM_ID:
            fail("Candidate identity changed before a candidate mutation.")

    def mutate_candidate(engine, sql):
        assert_sync_identities()
        candidate_sql(engine, sql)

    def quiesce_timescale_workers(database, expected_user):
        assert_sync_identities()
        with candidate_admin.connect() as connection:
            owner, allow_connections = connection.execute(text(
                "SELECT pg_get_userbyid(datdba), datallowconn "
                "FROM pg_database WHERE datname=:database"
            ), {"database": database}).one_or_none() or (None, None)
            sessions = connection.execute(text(
                "SELECT pid, usename, application_name, state, backend_type, client_addr "
                "FROM pg_stat_activity WHERE datname=:database "
                "AND pid<>pg_backend_pid() ORDER BY pid"
            ), {"database": database}).all()
        if owner != expected_user:
            fail("Candidate database owner changed before scheduler quiescence.")
        expected_worker = (
            expected_user,
            "TimescaleDB Background Worker Scheduler",
            "idle",
            "TimescaleDB Background Worker Scheduler",
            None,
        )
        if any(
            (row[1], row[2], row[3], row[4], row[5]) != expected_worker
            for row in sessions
        ):
            fail("A non-Timescale or unexpected candidate database session is active; none was terminated.")
        if allow_connections:
            mutate_candidate(
                candidate_admin,
                f"ALTER DATABASE {database} WITH ALLOW_CONNECTIONS false",
            )
        for pid, _, _, _, backend_type, _ in sessions:
            assert_sync_identities()
            with candidate_admin.connect() as connection:
                terminated = connection.execute(text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE pid=:pid AND datname=:database AND backend_type=:backend_type "
                    "AND application_name='TimescaleDB Background Worker Scheduler'"
                ), {
                    "pid": pid,
                    "database": database,
                    "backend_type": backend_type,
                }).scalar_one_or_none()
            if terminated is False:
                fail("Could not stop the verified candidate TimescaleDB scheduler session.")
        import time
        for _ in range(100):
            with candidate_admin.connect() as connection:
                remaining = connection.execute(text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname=:database AND pid<>pg_backend_pid()"
                ), {"database": database}).scalar_one()
            if not remaining:
                return
            time.sleep(0.1)
        fail("Candidate TimescaleDB scheduler sessions did not quiesce.")

    try:
        if any(not re.fullmatch(r"[a-z0-9_]{1,63}", name) for name in names):
            fail("Generated database name was invalid.")
        if server_identity(candidate_engine)[0] != EXPECTED_SYSTEM_ID:
            fail("Candidate identity changed before restoration.")
        expected_hba = backup_manifest["files"].get("candidate-hba_file.conf")
        hba_path = data["candidate_configuration_paths"]["hba_file"]
        active_hba = run(
            ["docker", "exec", CANDIDATE_CONTAINER, "sha256sum", hba_path]
        ).stdout.decode("ascii").split()[0]
        if not expected_hba or active_hba != expected_hba:
            fail("Candidate HBA changed after the verified backup.")
        current_source = {db: snapshot(source_engine, db) for db in DATABASES}
        current_candidate = {db: snapshot(candidate_engine, db) for db in DATABASES}
        if current_source != data["source"]:
            fail("Source snapshot changed after backup; synchronization stopped.")
        if current_candidate != data["candidate_before_replacement"]:
            fail("Candidate data changed after backup; synchronization stopped.")

        with candidate_admin.connect() as connection:
            existing = set(connection.execute(text(
                "SELECT datname FROM pg_database"
            )).scalars())
        stage_names = {stage_dev, stage_test}
        retained_names = {old_dev, old_test}
        present_stages = stage_names & existing
        if (
            retained_names & existing
            or not {"calmops", "calmops_test"}.issubset(existing)
            or (present_stages and present_stages != stage_names)
        ):
            fail("Candidate database names do not match the approved replacement plan.")
        reuse_staging = bool(present_stages)

        if not reuse_staging:
            for database, owner, role, archive_name in (
                (stage_dev, "calmops", "calmops_migrator", "source-calmops.dump"),
                (stage_test, "calmops_test_rw", "calmops_test_rw", "source-calmops_test.dump"),
            ):
                mutate_candidate(candidate_admin, (
                    f"CREATE DATABASE {database} WITH OWNER={owner} ENCODING='UTF8' "
                    "LOCALE_PROVIDER=libc LC_COLLATE='en_US.utf8' "
                    "LC_CTYPE='en_US.utf8' TEMPLATE=template0"
                ))
                mutate_candidate(candidate_admin, (
                    f"REVOKE CONNECT, TEMP ON DATABASE {database} FROM PUBLIC"
                ))
                if database == stage_dev:
                    mutate_candidate(candidate_admin, (
                        f"GRANT CONNECT ON DATABASE {database} "
                        "TO calmops_app_rw, calmops_migrator, calmops_mcp_ro"
                    ))
                else:
                    mutate_candidate(candidate_admin, (
                        f"GRANT CONNECT ON DATABASE {database} TO calmops_test_rw"
                    ))
                stage_url = candidate_url.set(database=database)
                stage_engine = create_engine(stage_url, pool_pre_ping=True)
                try:
                    mutate_candidate(stage_engine, "REVOKE ALL ON SCHEMA public FROM PUBLIC")
                    mutate_candidate(stage_engine, f"ALTER SCHEMA public OWNER TO {role}")
                    assert_sync_identities()
                    archive = (output / archive_name).read_bytes()
                    restore_archive(archive, role, database)
                    mutate_candidate(
                        stage_engine,
                        "CREATE EXTENSION timescaledb VERSION '2.32.1'",
                    )
                    mutate_candidate(
                        stage_engine,
                        "REVOKE ALL ON SCHEMA public FROM PUBLIC",
                    )
                finally:
                    stage_engine.dispose()

        stage_dev_engine = create_engine(candidate_url.set(database=stage_dev), pool_pre_ping=True)
        stage_test_engine = create_engine(candidate_url.set(database=stage_test), pool_pre_ping=True)
        try:
            for stage_name, database_owner, object_owner, stage_engine in (
                (stage_dev, "calmops", "calmops_migrator", stage_dev_engine),
                (stage_test, "calmops_test_rw", "calmops_test_rw", stage_test_engine),
            ):
                with stage_engine.connect() as connection:
                    metadata = connection.execute(text(
                        "SELECT pg_get_userbyid(d.datdba), "
                        "(SELECT pg_get_userbyid(nspowner) FROM pg_namespace "
                        "WHERE nspname='public'), "
                        "(SELECT extversion FROM pg_extension "
                        "WHERE extname='timescaledb'), "
                        "d.datallowconn, "
                        "(SELECT count(*) FROM pg_tables "
                        "WHERE schemaname='public' AND tablename IN "
                        "('alembic_version', 'evidence', 'incidents', 'services') "
                        "AND tableowner=:object_owner) "
                        "FROM pg_database d WHERE d.datname=:database"
                    ), {
                        "object_owner": object_owner,
                        "database": stage_name,
                    }).one_or_none()
                if metadata != (
                    database_owner,
                    object_owner,
                    "2.32.1",
                    True,
                    4,
                ):
                    fail("Staging database ownership, extension or access state is unexpected.")
            current_stage = {
                stage_dev: snapshot(stage_dev_engine, stage_dev),
                stage_test: snapshot(stage_test_engine, stage_test),
            }
            if current_stage[stage_dev]["counts"] != data["source"]["calmops"]["counts"]:
                fail("Development restore row counts differ from the final source snapshot.")
            if current_stage[stage_dev]["tables"] != data["source"]["calmops"]["tables"]:
                fail("Development restore content differs from the final source snapshot.")
            if current_stage[stage_dev]["schema_sha256"] != data["source"]["calmops"]["schema_sha256"]:
                fail("Development restore schema differs from the final source snapshot.")
            if current_stage[stage_test]["tables"] != data["source"]["calmops_test"]["tables"]:
                fail("Test restore content differs from the final source snapshot.")
            if any(current_stage[stage_test]["counts"].values()):
                fail("Test database is not empty in the final source snapshot.")
        finally:
            stage_dev_engine.dispose()
            stage_test_engine.dispose()

        current_source = {db: snapshot(source_engine, db) for db in DATABASES}
        if current_source != data["source"]:
            fail("Source data changed during staging restore.")
        print(json.dumps({
            "pre_replacement_confirmation": True,
            "candidate_system_identifier": EXPECTED_SYSTEM_ID,
            "candidate_targets": ["calmops", "calmops_test"],
            "verified_backup_manifest": str(output / "backup-manifest.json"),
            "backup_sha256": backup_manifest["files"],
            "replacement_strategy": (
                "Rename existing candidate databases to retained presync names; "
                "promote verified isolated staging restores; do not drop old databases."
            ),
        }, sort_keys=True))

        for database, owner in (
            ("calmops", "calmops"),
            ("calmops_test", "calmops_test_rw"),
            (stage_dev, "calmops"),
            (stage_test, "calmops_test_rw"),
        ):
            quiesce_timescale_workers(database, owner)
        rename_pairs = (
            ("calmops", old_dev),
            ("calmops_test", old_test),
            (stage_dev, "calmops"),
            (stage_test, "calmops_test"),
        )
        for old_name, new_name in rename_pairs:
            mutate_candidate(candidate_admin, f"ALTER DATABASE {old_name} RENAME TO {new_name}")

        for target in ("calmops", "calmops_test"):
            mutate_candidate(
                candidate_admin,
                f"ALTER DATABASE {target} WITH ALLOW_CONNECTIONS true",
            )
        for backup_db in (old_dev, old_test):
            mutate_candidate(candidate_admin, f"ALTER DATABASE {backup_db} OWNER TO calmops")
            mutate_candidate(candidate_admin, (
                f"REVOKE ALL ON DATABASE {backup_db} FROM PUBLIC, "
                "calmops_app_rw, calmops_migrator, calmops_mcp_ro, calmops_test_rw"
            ))
        for target, owner in (("calmops", "calmops"), ("calmops_test", "calmops_test_rw")):
            mutate_candidate(candidate_admin, f"ALTER DATABASE {target} OWNER TO {owner}")
        final_source = {db: snapshot(source_engine, db) for db in DATABASES}
        final_candidate = {db: snapshot(candidate_engine, db) for db in DATABASES}
        if final_source != data["source"]:
            fail("Source data changed during database promotion.")
        if final_candidate["calmops"]["tables"] != data["source"]["calmops"]["tables"]:
            fail("Promoted development database differs from the final source snapshot.")
        if final_candidate["calmops_test"]["tables"] != data["source"]["calmops_test"]["tables"]:
            fail("Promoted test database differs from the final source snapshot.")
        parity_sql = Path(os.environ["CALMOPS_PARITY_SQL_FILE"]).read_text(
            encoding="utf-8"
        )
        source_password = source_url_value.password
        for database in DATABASES:
            source_output = source_psql(source_password, database, parity_sql)
            candidate_output = candidate_psql(database, parity_sql)
            if source_output != candidate_output:
                fail("SQL data parity comparison differed after promotion.")
        active_hba = run(
            ["docker", "exec", CANDIDATE_CONTAINER, "sha256sum", hba_path]
        ).stdout.decode("ascii").split()[0]
        if active_hba != expected_hba:
            fail("Candidate HBA changed during source-to-candidate synchronization.")
    finally:
        source_engine.dispose()
        candidate_engine.dispose()
        candidate_admin.dispose()
    return {
        "action": "apply",
        "retained_candidate_databases": [old_dev, old_test],
        "promoted_candidate_databases": ["calmops", "calmops_test"],
    }

def sqlstate(error):
    original = getattr(error, "orig", error)
    args = getattr(original, "args", ())
    first = args[0] if args else None
    if isinstance(first, dict):
        return first.get("C")
    return getattr(original, "sqlstate", None)

def expect_privilege_denial(engine, sql):
    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.pool import NullPool
    isolated_engine = create_engine(
        engine.url,
        pool_pre_ping=True,
        poolclass=NullPool,
        isolation_level="AUTOCOMMIT",
    )
    try:
        try:
            with isolated_engine.connect() as connection:
                connection.exec_driver_sql(sql)
        except SQLAlchemyError as error:
            state = sqlstate(error)
            if state != "42501":
                operation = " ".join(sql.split()[:3])
                fail(
                    f"Runtime permission probe {operation} returned "
                    f"unexpected SQLSTATE {state or 'unknown'}."
                )
            return
        fail("An unauthorized runtime operation unexpectedly succeeded.")
    finally:
        isolated_engine.dispose()

def authenticate(candidate_url, role, password, database):
    from sqlalchemy import create_engine
    url = candidate_url.set(
        username=role,
        password=password,
        database=database,
    )
    engine = create_engine(url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            identity = connection.execute(text(
                "SELECT current_database(), current_user, inet_server_port()"
            )).one()
            if identity != (database, role, 5432):
                fail("A candidate role authenticated to an unexpected database.")
    finally:
        engine.dispose()

def expect_authentication_denial(candidate_url, role, password, database, accepted_states):
    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError
    engine = create_engine(candidate_url.set(
        username=role,
        password=password,
        database=database,
    ), pool_pre_ping=True)
    try:
        try:
            with engine.connect():
                fail("A restricted role authenticated to an unauthorized database.")
        except SQLAlchemyError as error:
            if sqlstate(error) not in accepted_states:
                fail("An authentication denial returned an unexpected SQLSTATE.")
    finally:
        engine.dispose()

def security_tests(output):
    import uuid
    from dotenv import dotenv_values
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    source_url_value, candidate_url = engines()
    password_dir = Path(os.environ["CALMOPS_ROLE_CREDENTIAL_DIRECTORY"])
    app_password = (password_dir / "calmops_app_rw.txt").read_text(
        encoding="utf-8"
    ).strip()
    migrator_password = (password_dir / "calmops_migrator.txt").read_text(
        encoding="utf-8"
    ).strip()
    authenticate(candidate_url, "calmops_app_rw", app_password, "calmops")
    authenticate(candidate_url, "calmops_migrator", migrator_password, "calmops")
    for role, password in (
        ("calmops_app_rw", app_password),
        ("calmops_migrator", migrator_password),
    ):
        for database in ("calmops_test", "postgres"):
            expect_authentication_denial(
                candidate_url, role, password, database, {"42501", "28000"}
            )
    expect_authentication_denial(
        candidate_url,
        "calmops_app_rw",
        "intentionally-invalid-password",
        "calmops",
        {"28P01", "28000"},
    )

    test_values = dotenv_values(os.environ["CALMOPS_TEST_ENV_FILE"])
    raw_test_url = test_values.get("DATABASE_URL")
    if not raw_test_url:
        fail("Candidate test-role credentials are missing.")
    test_url = make_url(raw_test_url).set(host="127.0.0.1", port=5434)
    if (
        test_url.drivername,
        test_url.username,
        test_url.database,
        test_url.host,
        test_url.port,
    ) != ("postgresql+pg8000", "calmops_test_rw", "calmops_test", "127.0.0.1", 5434):
        fail("Test-role credentials do not target the isolated candidate.")
    authenticate(
        candidate_url,
        "calmops_test_rw",
        test_url.password,
        "calmops_test",
    )
    expect_authentication_denial(
        candidate_url,
        "calmops_test_rw",
        test_url.password,
        "calmops",
        {"28000"},
    )

    mcp_check_engine = create_engine(
        candidate_url.set(database="calmops"),
        pool_pre_ping=True,
    )
    try:
        with mcp_check_engine.connect() as connection:
            role_grants = connection.execute(text(
                "SELECT has_database_privilege('calmops_mcp_ro','calmops','CONNECT'), "
                "has_database_privilege('calmops_mcp_ro','calmops_test','CONNECT'), "
                "has_table_privilege('calmops_mcp_ro','public.services','SELECT'), "
                "has_table_privilege('calmops_mcp_ro','public.services','INSERT'), "
                "has_table_privilege('calmops_mcp_ro','public.services','UPDATE')"
            )).one()
            if role_grants != (True, False, True, False, False):
                fail("MCP candidate grants do not preserve read-only database access.")
    finally:
        mcp_check_engine.dispose()

    probe_db = "calmops_runtime_probe_" + uuid.uuid4().hex[:12]
    denied_db = probe_db + "_denied"
    denied_role = "calmops_runtime_probe_role_" + uuid.uuid4().hex[:12]
    if not all(re.fullmatch(r"[a-z0-9_]{1,63}", name) for name in (
        probe_db, denied_db, denied_role
    )):
        fail("Disposable database name was invalid.")
    admin_engine = create_engine(candidate_url.set(database="postgres"), pool_pre_ping=True)
    probe_created = False
    runtime_engine = None
    migrator_engine = None
    try:
        with admin_engine.connect() as connection:
            existing = connection.execute(text(
                "SELECT EXISTS(SELECT 1 FROM pg_database "
                "WHERE datname IN (:probe, :denied)), "
                "EXISTS(SELECT 1 FROM pg_roles WHERE rolname=:role)"
            ), {"probe": probe_db, "denied": denied_db, "role": denied_role}).one()
        if existing != (False, False):
            fail("Disposable validation database already exists.")
        if server_identity(admin_engine)[0] != EXPECTED_SYSTEM_ID:
            fail("Candidate identity changed before disposable database creation.")
        candidate_sql(admin_engine, (
            f"CREATE DATABASE {probe_db} WITH OWNER=calmops ENCODING='UTF8' "
            "LOCALE_PROVIDER=libc LC_COLLATE='en_US.utf8' "
            "LC_CTYPE='en_US.utf8' TEMPLATE=template0"
        ))
        probe_created = True
        probe_admin = create_engine(candidate_url.set(database=probe_db), pool_pre_ping=True)
        try:
            candidate_sql(probe_admin, "REVOKE ALL ON DATABASE " + probe_db + " FROM PUBLIC")
            candidate_sql(probe_admin, "GRANT CONNECT ON DATABASE " + probe_db +
                          " TO calmops_app_rw, calmops_migrator")
            candidate_sql(probe_admin, "REVOKE ALL ON SCHEMA public FROM PUBLIC")
            candidate_sql(probe_admin, "ALTER SCHEMA public OWNER TO calmops_migrator")
        finally:
            probe_admin.dispose()
        archive = (output / "source-calmops_test.dump").read_bytes()
        restore_archive(archive, "calmops_migrator", probe_db)
        probe_grants = create_engine(
            candidate_url.set(database=probe_db),
            pool_pre_ping=True,
        )
        try:
            candidate_sql(probe_grants, (
                "GRANT SELECT, INSERT, UPDATE ON public.services TO calmops_app_rw"
            ))
            candidate_sql(probe_grants, (
                "GRANT SELECT, INSERT ON public.incidents TO calmops_app_rw"
            ))
            candidate_sql(probe_grants, (
                "GRANT SELECT, INSERT ON public.evidence TO calmops_app_rw"
            ))
            candidate_sql(probe_grants, (
                "GRANT SELECT ON public.alembic_version TO calmops_app_rw"
            ))
            candidate_sql(probe_grants, (
                "GRANT USAGE ON SCHEMA public TO calmops_app_rw"
            ))
        finally:
            probe_grants.dispose()

        runtime_url = candidate_url.set(
            username="calmops_app_rw",
            password=app_password,
            database=probe_db,
        ).update_query_dict({"application_name": "calmops-security-probe-runtime"})
        runtime_engine = create_engine(
            runtime_url,
            pool_pre_ping=True,
            poolclass=NullPool,
        )
        migrator_engine = create_engine(candidate_url.set(
            username="calmops_migrator",
            password=migrator_password,
            database=probe_db,
        ), pool_pre_ping=True)
        with runtime_engine.connect() as connection:
            runtime_identity = connection.execute(text(
                "SELECT current_database(), current_user, "
                "to_regclass('public.services'), to_regclass('public.incidents'), "
                "to_regclass('public.evidence'), to_regclass('public.alembic_version')"
            )).one()
        if runtime_identity != (
            probe_db,
            "calmops_app_rw",
            "services",
            "incidents",
            "evidence",
            "alembic_version",
        ):
            fail("Disposable restore is missing expected runtime-visible application tables.")

        backend = Path(os.environ["CALMOPS_BACKEND_DIR"])
        sys.path.insert(0, str(backend))
        api_url = candidate_url.set(
            username="calmops_app_rw",
            password=app_password,
            database=probe_db,
        ).update_query_dict({"application_name": "calmops-security-probe-api"})
        os.environ["DATABASE_URL"] = api_url.render_as_string(hide_password=False)
        from fastapi.testclient import TestClient
        from sqlalchemy.orm import sessionmaker
        from app.core.database import engine as app_engine, get_db
        from app.main import app

        def set_api_probe_name(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute(
                    "SET application_name = 'calmops-security-probe-api'"
                )
            finally:
                cursor.close()
        if (
            app_engine.url.database != probe_db
            or app_engine.url.username != "calmops_app_rw"
        ):
            fail("Disposable API application engine does not use the runtime role and probe database.")
        app_engine.echo = False
        with app_engine.connect() as connection:
            app_identity = connection.execute(text(
                "SELECT current_database(), current_user, "
                "to_regclass('public.services')"
            )).one()
        if app_identity != (probe_db, "calmops_app_rw", "services"):
            fail("Disposable API engine cannot resolve the runtime application table.")

        app_session = sessionmaker(bind=app_engine, autoflush=False, autocommit=False)
        def override_get_db():
            session = app_session()
            try:
                yield session
            finally:
                session.close()
        app.dependency_overrides[get_db] = override_get_db
        service_id = None
        incident_id = None
        evidence_id = None
        try:
            with TestClient(app) as client:
                service = client.post("/api/v1/services", json={
                    "name": "sync-probe-" + uuid.uuid4().hex,
                    "environment": "test",
                    "description": "temporary role validation",
                })
                if service.status_code != 201:
                    fail("Runtime-role service API create failed.")
                service_body = service.json()
                service_id = service_body["id"]
                locked = runtime_engine.connect()
                try:
                    locked.execute(text(
                        "SELECT id FROM public.services WHERE id=:id FOR UPDATE"
                    ), {"id": service_id}).all()
                    locked.rollback()
                finally:
                    locked.close()
                updated = client.patch(
                    f"/api/v1/services/{service_id}",
                    json={"description": "updated by runtime role"},
                )
                if updated.status_code != 200:
                    fail("Runtime-role service update API failed.")
                incident = client.post("/api/v1/incidents", json={
                    "service_id": service_id,
                    "title": "sync-probe-" + uuid.uuid4().hex,
                })
                if incident.status_code != 201:
                    fail("Runtime-role incident API create failed.")
                incident_id = incident.json()["id"]
                evidence = client.post(
                    f"/api/v1/incidents/{incident_id}/evidence",
                    json={
                        "evidence_type": "log",
                        "source": "final-sync-permission-probe",
                        "content": "temporary",
                        "metadata_json": {"probe": True},
                    },
                )
                if evidence.status_code != 201:
                    fail("Runtime-role evidence API create failed.")
                evidence_id = evidence.json()["id"]
                for resource, identifier in (
                    ("incidents", incident_id),
                    ("evidence", evidence_id),
                ):
                    expect_privilege_denial(
                        runtime_engine,
                        f"UPDATE public.{resource} SET id=id WHERE id='{identifier}'",
                    )
                for statement in (
                    "DELETE FROM public.services",
                    "TRUNCATE public.services",
                    "UPDATE public.alembic_version SET version_num=version_num",
                    "CREATE TABLE public.runtime_ddl_probe (id integer)",
                    "CREATE EXTENSION timescaledb",
                    f"CREATE ROLE {denied_role}",
                    f"CREATE DATABASE {denied_db}",
                ):
                    expect_privilege_denial(runtime_engine, statement)
            with migrator_engine.begin() as connection:
                connection.execute(text(
                    "CREATE TABLE public.migration_probe (id integer)"
                ))
                connection.execute(text(
                    "ALTER TABLE public.migration_probe ADD COLUMN note text"
                ))
                connection.execute(text("DROP TABLE public.migration_probe"))
            for statement in (
                "CREATE ROLE calmops_migrator_probe_denied",
                "CREATE DATABASE calmops_migrator_probe_denied",
                "CREATE EXTENSION timescaledb",
            ):
                expect_privilege_denial(migrator_engine, statement)
        finally:
            app.dependency_overrides.pop(get_db, None)
            app_engine.dispose()
            if runtime_engine is not None:
                runtime_engine.dispose()
            if migrator_engine is not None:
                migrator_engine.dispose()
    finally:
        admin_engine.dispose()
        if probe_created:
            identity_engine = create_engine(
                candidate_url.set(database="postgres"),
                pool_pre_ping=True,
            )
            try:
                identity = server_identity(identity_engine)[0]
            finally:
                identity_engine.dispose()
            if identity != EXPECTED_SYSTEM_ID:
                fail("Candidate identity changed before disposable database cleanup.")
            cleanup_engine = create_engine(candidate_url.set(database="postgres"), pool_pre_ping=True)
            try:
                with cleanup_engine.connect() as connection:
                    denied_db_state = connection.execute(text(
                        "SELECT pg_get_userbyid(d.datdba), "
                        "(SELECT count(*) FROM pg_stat_activity a "
                        "WHERE a.datid=d.oid AND a.backend_type='client backend') "
                        "FROM pg_database d WHERE d.datname=:name"
                    ), {"name": denied_db}).one_or_none()
                    denied_role_oid = connection.execute(text(
                        "SELECT oid FROM pg_roles WHERE rolname=:name"
                    ), {"name": denied_role}).scalar_one_or_none()
                    if denied_role_oid is not None:
                        role_memberships = connection.execute(text(
                            "SELECT count(*) FROM pg_auth_members "
                            "WHERE roleid=:oid OR member=:oid"
                        ), {"oid": denied_role_oid}).scalar_one()
                        role_dependencies = connection.execute(text(
                            "SELECT count(*) FROM pg_shdepend "
                            "WHERE refclassid='pg_authid'::regclass "
                            "AND refobjid=:oid AND deptype IN ('o', 'a')"
                        ), {"oid": denied_role_oid}).scalar_one()
                    else:
                        role_memberships = 0
                        role_dependencies = 0
                if denied_db_state is not None:
                    if denied_db_state != ("calmops_app_rw", 0):
                        fail("Refusing unsafe cleanup of an unexpected privilege-probe database.")
                    candidate_sql(cleanup_engine, "DROP DATABASE " + denied_db)
                if denied_role_oid is not None:
                    if role_memberships or role_dependencies:
                        fail("Refusing unsafe cleanup of an unexpected privilege-probe role.")
                    candidate_sql(cleanup_engine, "DROP ROLE " + denied_role)
                import time
                owner = None
                sessions = None
                session_summary = ""
                for _ in range(100):
                    with cleanup_engine.connect() as connection:
                        owner = connection.execute(text(
                            "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=:name"
                        ), {"name": probe_db}).scalar_one_or_none()
                        sessions = connection.execute(text(
                            "SELECT count(*) FROM pg_stat_activity WHERE datname=:name "
                            "AND backend_type='client backend' AND pid<>pg_backend_pid()"
                        ), {"name": probe_db}).scalar_one()
                        session_summary = connection.execute(text(
                            "SELECT COALESCE(string_agg(usename || ':' || application_name || ':' "
                            "|| state || ':' || backend_type, ',' "
                            "ORDER BY usename, application_name, state), '') FROM pg_stat_activity "
                            "WHERE datname=:name AND backend_type='client backend' "
                            "AND pid<>pg_backend_pid()"
                        ), {"name": probe_db}).scalar_one()
                    if owner != "calmops":
                        break
                    if not sessions:
                        break
                    time.sleep(0.1)
                if owner != "calmops" or sessions:
                    fail(
                        "Candidate disposable database cleanup refused "
                        f"(owner={owner!r}, active_sessions={sessions}, "
                        f"session_roles={session_summary!r})."
                    )
                candidate_sql(cleanup_engine, f"DROP DATABASE {probe_db}")
            finally:
                cleanup_engine.dispose()
    source_url_value, candidate_url = engines()
    source_engine = create_engine(source_url_value, pool_pre_ping=True)
    candidate_engine = create_engine(candidate_url, pool_pre_ping=True)
    try:
        manifest_data = json.loads((output / "data-manifest.json").read_text(
            encoding="utf-8"
        ))
        if {db: snapshot(source_engine, db) for db in DATABASES} != manifest_data["source"]:
            fail("Source records changed during disposable authorization/API tests.")
        final_candidate = {db: snapshot(candidate_engine, db) for db in DATABASES}
        expected_candidate = manifest_data["candidate_before_replacement"]
        matches_source = all(
            final_candidate[db]["tables"] == manifest_data["source"][db]["tables"]
            and final_candidate[db]["schema_sha256"]
                == manifest_data["source"][db]["schema_sha256"]
            for db in DATABASES
        )
        matches_before = all(
            final_candidate[db]["tables"] == expected_candidate[db]["tables"]
            and final_candidate[db]["schema_sha256"]
                == expected_candidate[db]["schema_sha256"]
            for db in DATABASES
        )
        if not (matches_source or matches_before):
            fail("Candidate application data changed during disposable API testing.")
    finally:
        source_engine.dispose()
        candidate_engine.dispose()
    return {
        "action": "security-tests",
        "runtime_api": "passed",
        "runtime_denials": "passed",
        "migrator_schema_permissions": "passed",
        "migration_admin_denials": "passed",
        "disposable_database_removed": probe_db,
    }

def main():
    output = Path(os.environ["CALMOPS_BACKUP_DIRECTORY"])
    action = os.environ["CALMOPS_SYNC_ACTION"]
    if action == "prepare":
        result = prepare()
    elif action == "preflight":
        result = preflight(output)
    elif action == "apply":
        result = apply(output)
    elif action == "security-tests":
        result = security_tests(output)
    else:
        fail("Unsupported synchronization action.")
    print("CALMOPS_FINAL_SYNC_RESULT=" + json.dumps(result, sort_keys=True))

try:
    main()
except SystemExit:
    raise
except Exception as error:
    state = sqlstate(error)
    detail = type(error).__name__
    if state:
        detail += "; SQLSTATE=" + state
    fail("Synchronization failed safely (" + detail + ").")
'@
}

function Invoke-PythonWorkflow {
    param(
        [Parameter(Mandatory)][string]$Action,
        [Parameter(Mandatory)][string]$Directory
    )

    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw 'Root .venv Python executable is unavailable.'
    }
    $code = Get-PythonWorkflow
    [IO.File]::WriteAllText($HelperPath, $code, [Text.UTF8Encoding]::new($false))
    $env:CALMOPS_SYNC_ACTION = $Action
    $env:CALMOPS_BACKUP_DIRECTORY = $Directory
    $env:CALMOPS_BACKEND_DIR = Join-Path $RepoRoot 'backend'
    $env:CALMOPS_CANDIDATE_PASSWORD_FILE = $script:CandidatePasswordFile
    $env:CALMOPS_TEST_ENV_FILE = $TestEnvironmentFile
    $env:CALMOPS_ROLE_CREDENTIAL_DIRECTORY = Join-Path $env:LOCALAPPDATA `
        'CalmOps\candidate-role-secrets'
    $env:CALMOPS_PARITY_SQL_FILE = Join-Path $PSScriptRoot 'verify-data-parity.sql'
    try {
        $previous = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $output = & $Python $HelperPath 2>&1
            $exitCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $previous
        }
        if ($exitCode -ne 0) {
            $safeMessages = @($output | ForEach-Object { "$_" } | Where-Object {
                $_ -match '^(A |An |Candidate |Source |Database |Custom |Active |The |Unexpected |Test |Runtime |MCP |PostgreSQL |Synchronization failed safely)'
            })
            if ($safeMessages.Count -gt 0) {
                $safeMessages | ForEach-Object {
                    Write-Host "Safe validation detail: $_"
                }
            }
            throw "Final synchronization $Action phase failed; detailed output was suppressed."
        }
        foreach ($line in $output) {
            if ("$line" -match '^CALMOPS_FINAL_SYNC_RESULT=') {
                Write-Host "$line"
            }
            elseif ("$line" -match '^\s*\{') {
                Write-Host "$line"
            }
        }
    }
    finally {
        Remove-Item Env:\CALMOPS_SYNC_ACTION -ErrorAction SilentlyContinue
        Remove-Item Env:\CALMOPS_BACKUP_DIRECTORY -ErrorAction SilentlyContinue
        Remove-Item Env:\CALMOPS_BACKEND_DIR -ErrorAction SilentlyContinue
        Remove-Item Env:\CALMOPS_CANDIDATE_PASSWORD_FILE -ErrorAction SilentlyContinue
        Remove-Item Env:\CALMOPS_TEST_ENV_FILE -ErrorAction SilentlyContinue
        Remove-Item Env:\CALMOPS_ROLE_CREDENTIAL_DIRECTORY -ErrorAction SilentlyContinue
        Remove-Item Env:\CALMOPS_PARITY_SQL_FILE -ErrorAction SilentlyContinue
    }
}

try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Docker CLI is unavailable.'
    }
    Assert-InfrastructureIdentity
    Assert-NoApplicationWriters
    if (-not (Test-Path -LiteralPath $TestEnvironmentFile -PathType Leaf)) {
        throw 'Private test database credential file is missing.'
    }
    Assert-CredentialFileAcl -Path $TestEnvironmentFile

    if ($ApproveCandidateReplacement) {
        if (-not $BackupDirectory) {
            throw 'A previously verified private backup directory is required for replacement.'
        }
        $backupRoot = Join-Path $env:USERPROFILE 'CalmOpsBackups\P3.5.1-02D-02'
        $resolvedBackup = (Resolve-Path -LiteralPath $BackupDirectory).Path
        if (-not $resolvedBackup.StartsWith(
            $backupRoot,
            [StringComparison]::OrdinalIgnoreCase
        )) {
            throw 'Backup directory must be under the approved private backup root.'
        }
        Assert-DirectoryAcl -Path $resolvedBackup
        Invoke-PythonWorkflow -Action 'preflight' -Directory $resolvedBackup
        Write-Host 'Pre-replacement identity, backup checksums, source snapshot, and strategy verified.'
        Invoke-PythonWorkflow -Action 'apply' -Directory $resolvedBackup
        Assert-InfrastructureIdentity
        Assert-NoApplicationWriters

        $previous = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            & (Join-Path $PSScriptRoot 'provision-roles.ps1') 2>&1
            $provisionExitCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $previous
        }
        if ($provisionExitCode -ne 0) {
            throw 'Candidate role security reapplication failed after database promotion.'
        }
        Invoke-PythonWorkflow -Action 'security-tests' -Directory $resolvedBackup
        Assert-InfrastructureIdentity
        Assert-NoApplicationWriters
        try {
            & (Join-Path $PSScriptRoot 'verify-readiness.ps1')
        }
        catch {
            throw 'Post-synchronization readiness validation failed; source remains unchanged and presync candidate databases were retained.'
        }
        Write-Host 'Candidate data synchronized; original candidate databases remain under retained presync names.'
    }
    else {
        if (-not $BackupDirectory) {
            $backupRoot = Join-Path $env:USERPROFILE 'CalmOpsBackups\P3.5.1-02D-02'
            if (-not (Test-Path -LiteralPath $backupRoot)) {
                $parent = Split-Path -Parent $backupRoot
                if (-not (Test-Path -LiteralPath $parent)) {
                    throw 'The existing private CalmOpsBackups parent directory is missing.'
                }
                New-Item -ItemType Directory -Path $backupRoot | Out-Null
            }
            $runName = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
            $BackupDirectory = Join-Path $backupRoot $runName
        }
        $backupRoot = Join-Path $env:USERPROFILE 'CalmOpsBackups\P3.5.1-02D-02'
        if (-not $BackupDirectory.StartsWith(
            $backupRoot,
            [StringComparison]::OrdinalIgnoreCase
        )) {
            throw 'Backup directory must be under the approved private backup root.'
        }
        $backupParent = Split-Path -Parent $BackupDirectory
        if (-not (Test-Path -LiteralPath $backupParent -PathType Container)) {
            throw 'Backup parent directory does not exist.'
        }
        New-PrivateDirectory -Path $BackupDirectory
        Assert-InfrastructureIdentity
        Assert-NoApplicationWriters
        Invoke-PythonWorkflow -Action 'prepare' -Directory $BackupDirectory
        Assert-InfrastructureIdentity
        Assert-NoApplicationWriters
        Write-Host 'PREPARE COMPLETE. No database was restored, replaced, or cleaned up.'
        Write-Host "Verified private backup directory: $BackupDirectory"
        Write-Host "Replacement requires separate operator approval for candidate cluster $ExpectedSystemIdentifier."
    }
}
finally {
    if (Test-Path -LiteralPath $HelperPath -PathType Leaf) {
        Remove-Item -LiteralPath $HelperPath -Force
    }
}
