[CmdletBinding()]
param(
    [ValidateSet('Base', 'Telemetry')]
    [string]$SchemaStage = 'Base',
    [switch]$PostCutover,
    [switch]$PrintPlan
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$CandidateContainer = 'calmops-timescale-glibc-candidate'
$ExpectedCandidateImage = 'sha256:1ffef5d61cce5fd992f78fd9055340409e59ddcccbbf626c2219d4e3b3d44808'
$ExpectedCandidateVolume = 'infrastructure_timescale_glibc_data'
$ExpectedCandidateNetwork = 'calmops-timescale-glibc-validation_net'
$ExpectedSystemIdentifier = '7712579221430718502'
$ValidationDatabase = 'calmops_validation_p35102d_' + (
    [guid]::NewGuid().ToString('N').Substring(0, 12)
)
$SourceImage = 'sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf'
$RedisImage = 'sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$ReadinessSql = Join-Path $PSScriptRoot 'verify-readiness.sql'
$TelemetryReadinessSql = Join-Path $PSScriptRoot 'verify-readiness-telemetry.sql'
$SmokeSql = Join-Path $PSScriptRoot 'smoke-test.sql'
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$TestEnvironmentFile = Join-Path $env:LOCALAPPDATA 'CalmOps\calmops-test.env'
$CutoverStateFile = Join-Path $env:LOCALAPPDATA 'CalmOps\cutover-state\P3.5.1-02D-03.json'

$SchemaConfiguration = switch ($SchemaStage) {
    'Base' {
        [pscustomobject]@{
            ExpectedRevision = '59ebb7a59cce'
            ReadinessSql = $ReadinessSql
            RunApplicationRegression = $false
        }
    }
    'Telemetry' {
        [pscustomobject]@{
            ExpectedRevision = '3c8d9f4e6a10'
            ReadinessSql = $TelemetryReadinessSql
            RunApplicationRegression = $true
        }
    }
    default { throw 'Unsupported schema stage' }
}

if ($PrintPlan) {
    Write-Output "SchemaStage=$SchemaStage"
    Write-Output "ExpectedRevision=$($SchemaConfiguration.ExpectedRevision)"
    Write-Output "ReadinessSql=$($SchemaConfiguration.ReadinessSql)"
    Write-Output "RunApplicationRegression=$($SchemaConfiguration.RunApplicationRegression)"
    exit 0
}

$script:ValidationDatabaseCreated = $false
$script:CandidatePasswordFile = $null
$script:PythonHelper = $null
$script:CutoverState = $null
$script:PreviousTestUrl = $env:CALMOPS_TEST_DATABASE_URL
$script:PreviousTestEnvFile = $env:CALMOPS_TEST_ENV_FILE
$script:PreviousAdminPasswordFile = $env:CALMOPS_GLIBC_PASSWORD_FILE
$script:PreviousBackendDirectory = $env:CALMOPS_BACKEND_DIR
$script:PreviousRunTests = $env:CALMOPS_RUN_TESTS
$script:PreviousPostCutover = $env:CALMOPS_POST_CUTOVER

function Write-Pass {
    param([Parameter(Mandatory)][string]$Message)

    Write-Host "PASS: $Message"
}

function Assert-CredentialFileAcl {
    param(
        [Parameter(Mandatory)][string]$Path,
        [switch]$AllowCurrentUserModify
    )

    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) {
        throw 'Strict credential ACL gate failed: inheritance is enabled.'
    }

    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $systemSid = 'S-1-5-18'
    $administratorsSid = 'S-1-5-32-544'
    $allowedSids = @($userSid, $systemSid, $administratorsSid)
    $rules = @($acl.Access)
    foreach ($rule in $rules) {
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value
        if ($sid -notin $allowedSids -or
            $rule.AccessControlType -ne
                [Security.AccessControl.AccessControlType]::Allow) {
            throw 'Strict credential ACL gate failed: unexpected principal or deny rule.'
        }
    }

    foreach ($sid in $allowedSids) {
        $sidRules = @($rules | Where-Object {
            $_.IdentityReference.Translate(
                [Security.Principal.SecurityIdentifier]
            ).Value -eq $sid
        })
        if ($sid -eq $administratorsSid -and $sidRules.Count -eq 0) {
            continue
        }
        if ($sidRules.Count -eq 0) {
            throw 'Strict credential ACL gate failed: required SID is missing.'
        }

        $required = if ($sid -eq $administratorsSid) {
            [Security.AccessControl.FileSystemRights]::FullControl
        }
        else {
            [Security.AccessControl.FileSystemRights]::Read
        }
        if (-not (@($sidRules | Where-Object {
            ($_.FileSystemRights -band $required) -eq $required
        }).Count)) {
            throw 'Strict credential ACL gate failed: required SID lacks access.'
        }

        if ($sid -eq $userSid -and -not $AllowCurrentUserModify) {
            $writeRights = [Security.AccessControl.FileSystemRights]::WriteData `
                -bor [Security.AccessControl.FileSystemRights]::AppendData `
                -bor [Security.AccessControl.FileSystemRights]::WriteExtendedAttributes `
                -bor [Security.AccessControl.FileSystemRights]::WriteAttributes `
                -bor [Security.AccessControl.FileSystemRights]::Delete `
                -bor [Security.AccessControl.FileSystemRights]::ChangePermissions `
                -bor [Security.AccessControl.FileSystemRights]::TakeOwnership
            if (@($sidRules | Where-Object {
                ($_.FileSystemRights -band $writeRights) -ne 0
            }).Count) {
                throw 'Strict credential ACL gate failed: current user can modify the credential.'
            }
        }
    }
}

function Get-ContainerInspection {
    param([Parameter(Mandatory)][string]$Name)

    $result = & docker inspect $Name 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Could not inspect container $Name."
    }

    return (($result -join "`n") | ConvertFrom-Json)[0]
}

function Assert-CutoverState {
    if (-not (Test-Path -LiteralPath $CutoverStateFile -PathType Leaf)) {
        throw 'Protected cutover state is required for post-cutover readiness.'
    }

    Assert-CredentialFileAcl -Path $CutoverStateFile
    $script:CutoverState = Get-Content -Raw -LiteralPath $CutoverStateFile |
        ConvertFrom-Json
    $requiredStages = @(
        'source_fenced',
        'configuration_applied',
        'database_roles_verified'
    )
    $baselineManifestProperty = $script:CutoverState.PSObject.Properties[
        'baseline_manifest_sha256'
    ]
    $baselineManifestHash = if ($null -ne $baselineManifestProperty) {
        $baselineManifestProperty.Value
    }
    else {
        ''
    }
    if ($script:CutoverState.task -ne 'P3.5.1-02D-03' -or
        $script:CutoverState.source_container -ne 'calmops-postgres' -or
        $script:CutoverState.source_system_identifier -ne '7712178372676849702' -or
        $script:CutoverState.candidate_container -ne $CandidateContainer -or
        $script:CutoverState.candidate_system_identifier -ne $ExpectedSystemIdentifier -or
        $script:CutoverState.endpoint -ne '127.0.0.1:5434' -or
        $script:CutoverState.database -ne 'calmops' -or
        $baselineManifestHash -notmatch '^[0-9a-f]{64}$' -or
        @($requiredStages | Where-Object {
            $_ -notin @($script:CutoverState.completed_stages)
        }).Count -gt 0) {
        throw 'Protected cutover state does not identify a completed candidate configuration transition.'
    }
}

function Invoke-CandidateShell {
    param([Parameter(Mandatory)][string]$Script)

    $hostScript = Join-Path $env:TEMP (
        'calmops-readiness-' + [guid]::NewGuid().ToString('N') + '.sh'
    )
    $containerScript = '/tmp/' + [IO.Path]::GetFileName($hostScript)
    [IO.File]::WriteAllText(
        $hostScript,
        $Script,
        (New-Object System.Text.UTF8Encoding($false))
    )
    & docker cp $hostScript "${CandidateContainer}:${containerScript}" 2>&1
    if ($LASTEXITCODE -ne 0) {
        Remove-Item -LiteralPath $hostScript -Force -ErrorAction SilentlyContinue
        throw 'Could not copy readiness command into the candidate container.'
    }
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $result = & docker exec $CandidateContainer sh $containerScript 2>&1
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
        & docker exec $CandidateContainer rm -f $containerScript 2>&1 | Out-Null
        Remove-Item -LiteralPath $hostScript -Force -ErrorAction SilentlyContinue
    }
    if ($exitCode -ne 0) {
        $details = ($result | ForEach-Object { "$_" }) -join "`n"
        throw "Candidate command failed with exit code $exitCode. $details"
    }

    return ($result | ForEach-Object { "$_" }) -join "`n"
}

function Invoke-CandidateSql {
    param(
        [Parameter(Mandatory)][string]$Database,
        [Parameter(Mandatory)][string]$Sql
    )

    if ($Database -notmatch '^[a-z0-9_]+$') {
        throw 'Refusing an invalid candidate database identifier.'
    }

    $hostSql = Join-Path $env:TEMP (
        'calmops-readiness-' + [guid]::NewGuid().ToString('N') + '.sql'
    )
    $containerSql = '/tmp/' + [IO.Path]::GetFileName($hostSql)
    [IO.File]::WriteAllText(
        $hostSql,
        $Sql,
        (New-Object System.Text.UTF8Encoding($false))
    )
    & docker cp $hostSql "${CandidateContainer}:${containerSql}" 2>&1
    if ($LASTEXITCODE -ne 0) {
        Remove-Item -LiteralPath $hostSql -Force -ErrorAction SilentlyContinue
        throw 'Could not copy readiness SQL into the candidate container.'
    }
    Remove-Item -LiteralPath $hostSql -Force -ErrorAction SilentlyContinue

    $remoteScript = 'set -eu; export PGPASSWORD="$(cat /run/secrets/pg_password)"; ' +
        'psql -X -v ON_ERROR_STOP=1 -A -t -F ''|'' -h 127.0.0.1 -p 5432 ' +
        '-U calmops_glibc_admin -d ' + $Database + ' -f ' + $containerSql + '; ' +
        'status=$?; rm -f ' + $containerSql + '; exit $status'

    return Invoke-CandidateShell -Script $remoteScript
}

function Assert-CandidateIdentity {
    $dockerInfo = & docker info --format '{{.OSType}}'
    if ($LASTEXITCODE -ne 0 -or $dockerInfo.Trim() -ne 'linux') {
        throw 'Docker must be available in Linux-container mode.'
    }

    $source = Get-ContainerInspection -Name 'calmops-postgres'
    $redis = Get-ContainerInspection -Name 'calmops-redis'
    $candidate = Get-ContainerInspection -Name $CandidateContainer

    $sourceStateValid = if ($PostCutover) {
        $source.State.Status -eq 'exited'
    }
    else {
        $source.State.Status -eq 'running' -and
            $source.State.Health.Status -eq 'healthy'
    }
    if (-not $sourceStateValid -or
        $source.Image -ne $SourceImage -or
        -not ($source.Mounts | Where-Object {
            $_.Type -eq 'volume' -and
            $_.Name -eq 'infrastructure_postgres_data'
        })) {
        throw 'Source PostgreSQL fencing state, image, or volume differs from baseline.'
    }

    if ($redis.State.Status -ne 'running' -or
        $redis.State.Health.Status -ne 'healthy' -or
        $redis.Image -ne $RedisImage -or
        -not ($redis.Mounts | Where-Object {
            $_.Type -eq 'volume' -and
            $_.Name -eq 'infrastructure_redis_data'
        })) {
        throw 'Redis health, image, or volume differs from baseline.'
    }

    if ($candidate.Name.TrimStart('/') -ne $CandidateContainer -or
        $candidate.State.Status -ne 'running' -or
        $candidate.State.Health.Status -ne 'healthy' -or
        $candidate.Image -ne $ExpectedCandidateImage) {
        throw 'Candidate name, health, or image identity differs from baseline.'
    }

    $imagePlatform = & docker image inspect --format '{{.Os}}/{{.Architecture}}' $ExpectedCandidateImage
    if ($LASTEXITCODE -ne 0 -or $imagePlatform.Trim() -ne 'linux/amd64') {
        throw 'Candidate image must be the approved linux/amd64 image.'
    }

    $dataVolumes = @($candidate.Mounts | Where-Object {
        $_.Type -eq 'volume' -and
        $_.Destination -eq '/var/lib/postgresql/data'
    })
    if ($dataVolumes.Count -ne 1 -or
        $dataVolumes[0].Name -ne $ExpectedCandidateVolume) {
        throw 'Candidate data volume differs from the approved isolated volume.'
    }

    $candidateNetworks = @($candidate.NetworkSettings.Networks.PSObject.Properties.Name)
    if ($candidateNetworks.Count -ne 1 -or
        $candidateNetworks[0] -ne $ExpectedCandidateNetwork) {
        throw 'Candidate network differs from the approved isolated network.'
    }

    $publishedPorts = @($candidate.NetworkSettings.Ports.'5432/tcp')
    if ($publishedPorts.Count -ne 1 -or
        $publishedPorts[0].HostIp -ne '127.0.0.1' -or
        $publishedPorts[0].HostPort -ne '5434') {
        throw 'Candidate must publish PostgreSQL only on 127.0.0.1:5434.'
    }

    if (-not (Test-NetConnection -ComputerName '127.0.0.1' -Port 5434 `
        -InformationLevel Quiet -WarningAction SilentlyContinue)) {
        throw 'Candidate host port 5434 is not reachable.'
    }

    $secretMounts = @($candidate.Mounts | Where-Object {
        $_.Destination -eq '/run/secrets/pg_password'
    })
    if ($secretMounts.Count -ne 1 -or
        $secretMounts[0].RW -ne $false -or
        -not (Test-Path -LiteralPath $secretMounts[0].Source -PathType Leaf)) {
        throw 'Candidate private password file is missing or not mounted read-only.'
    }

    $script:CandidatePasswordFile = $secretMounts[0].Source
    Assert-CredentialFileAcl -Path $script:CandidatePasswordFile

    $systemIdentifier = (Invoke-CandidateSql `
        -Database 'postgres' `
        -Sql 'SELECT system_identifier FROM pg_control_system();').Trim()
    if ($systemIdentifier -ne $ExpectedSystemIdentifier) {
        throw 'Candidate cluster system identifier differs from the approved target.'
    }

    $databases = @(
        (Invoke-CandidateSql `
            -Database 'postgres' `
            -Sql "SELECT datname FROM pg_database WHERE datname IN ('calmops', 'calmops_test') ORDER BY datname;") `
            -split "`r?`n" |
            Where-Object { $_ }
    )
    if ($databases.Count -ne 2 -or
        $databases[0] -ne 'calmops' -or
        $databases[1] -ne 'calmops_test') {
        throw 'Both restored application databases must exist on the candidate.'
    }

    Write-Pass 'Docker Linux mode; PostgreSQL, Redis, and candidate are healthy.'
    Write-Pass 'Candidate image, amd64 platform, isolated volume/network, and loopback port match the approved target.'
    Write-Pass "Candidate system identifier is $ExpectedSystemIdentifier; both restored databases exist."
}

function Invoke-ReadinessSql {
    param([Parameter(Mandatory)][string]$Database)

    $expectedRevision = $SchemaConfiguration.ExpectedRevision
    $sqlPath = $SchemaConfiguration.ReadinessSql
    if (-not (Test-Path -LiteralPath $sqlPath -PathType Leaf)) {
        throw "$SchemaStage readiness SQL is missing."
    }
    $sql = Get-Content -Raw -LiteralPath $sqlPath
    $output = Invoke-CandidateSql -Database $Database -Sql $sql
    if ($output -notmatch [regex]::Escape("$Database|calmops_glibc_admin|5432|17.12") -or
        $output -notmatch [regex]::Escape($expectedRevision)) {
        throw "Readiness output for $Database did not include expected identity or baseline values."
    }
    if ($SchemaStage -eq 'Base' -and
        $output -notmatch 'timescaledb\|2\.32\.1') {
        throw "Readiness output for $Database did not include the expected TimescaleDB version."
    }
    if ($SchemaStage -eq 'Base' -and
        $output -notmatch '(^|\r?\n)0(\r?\n|$)') {
        throw "Readiness output for $Database did not include the expected Base hypertable baseline."
    }

    Write-Pass "$Database PostgreSQL 17.12, TimescaleDB 2.32.1 and preload checks."
    Write-Pass "$Database encoding, libc locale, collation version and database-owner checks."
    Write-Pass "$Database application schema, constraints, indexes and table-owner checks."
    Write-Pass "$Database HBA order/parsing, role grants, Alembic revision, hypertable and row-count checks."
}

function Invoke-HostConnectivityAndTests {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw 'Root .venv Python executable is missing.'
    }

    if (-not (Test-Path -LiteralPath $TestEnvironmentFile -PathType Leaf)) {
        throw 'Private test database configuration is missing.'
    }

    Assert-CredentialFileAcl -Path $TestEnvironmentFile -AllowCurrentUserModify

    $script:PythonHelper = Join-Path $env:TEMP (
        'calmops-timescale-readiness-' + [guid]::NewGuid().ToString('N') + '.py'
    )
    $pythonCode = @'
import os
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError

expected_system_identifier = "7712579221430718502"
test_values = dotenv_values(os.environ["CALMOPS_TEST_ENV_FILE"])
raw_test_url = test_values.get("DATABASE_URL")
if not raw_test_url:
    raise SystemExit("Private test URL is missing.")

test_url = make_url(raw_test_url).set(host="127.0.0.1", port=5434)
if (
    test_url.drivername,
    test_url.username,
    test_url.database,
    test_url.host,
    test_url.port,
) != (
    "postgresql+pg8000",
    "calmops_test_rw",
    "calmops_test",
    "127.0.0.1",
    5434,
):
    raise SystemExit("Test connection target does not match the candidate.")

test_engine = create_engine(test_url, pool_pre_ping=True)
try:
    with test_engine.connect() as connection:
        identity = connection.execute(
            text(
                "SELECT current_database(), current_user, inet_server_port(), "
                "current_setting('server_version')"
            )
        ).one()
        if (
            identity[0:3]
            != ("calmops_test", "calmops_test_rw", 5432)
            or not identity[3].startswith("17.12")
        ):
            raise SystemExit("Test-role endpoint identity is unexpected.")
        extension = connection.execute(
            text(
                "SELECT extversion FROM pg_extension "
                "WHERE extname = 'timescaledb'"
            )
        ).scalar_one()
        if extension != "2.32.1":
            raise SystemExit("Test database TimescaleDB version is unexpected.")
finally:
    test_engine.dispose()
print("PASS: pg8000 test-role connection reached candidate calmops_test via 127.0.0.1:5434.")

development_engine = create_engine(test_url.set(database="calmops"))
try:
    try:
        with development_engine.connect():
            raise SystemExit("Test role unexpectedly connected to calmops.")
    except SQLAlchemyError as error:
        original_args = getattr(error.orig, "args", ())
        server_error = original_args[0] if original_args else None
        sqlstate = (
            server_error.get("C")
            if isinstance(server_error, dict)
            else getattr(error.orig, "sqlstate", None)
        )
        if sqlstate != "28000":
            raise SystemExit(
                "Development database rejection was not the expected HBA denial."
            ) from None
finally:
    development_engine.dispose()
print("PASS: candidate HBA rejected test-role access to calmops (SQLSTATE 28000).")

password = Path(os.environ["CALMOPS_GLIBC_PASSWORD_FILE"]).read_text(
    encoding="utf-8"
).rstrip("\r\n")
admin_url = URL.create(
    "postgresql+pg8000",
    username="calmops_glibc_admin",
    password=password,
    host="127.0.0.1",
    port=5434,
    database="postgres",
)
admin_engine = create_engine(admin_url, pool_pre_ping=True)
try:
    with admin_engine.connect() as connection:
        identity = connection.execute(
            text(
                "SELECT system_identifier, inet_server_port(), "
                "current_setting('server_version') FROM pg_control_system()"
            )
        ).one()
        if (
            str(identity[0]) != expected_system_identifier
            or identity[1] != 5432
            or not identity[2].startswith("17.12")
        ):
            raise SystemExit("Admin pg8000 endpoint is not the approved candidate.")
finally:
    admin_engine.dispose()
print("PASS: pg8000 admin connection confirmed candidate cluster identity on host port 5434.")

post_cutover = os.environ.get("CALMOPS_POST_CUTOVER") == "1"
source_engine = None
if not post_cutover:
    source_values = dotenv_values(
        Path(os.environ["CALMOPS_BACKEND_DIR"]) / ".env"
    )
    raw_source_url = os.environ.get("CALMOPS_SOURCE_DATABASE_URL") or source_values.get(
        "DATABASE_URL"
    )
    if not raw_source_url:
        raise SystemExit("Source snapshot URL is not configured.")

    source_url = make_url(raw_source_url)
    if (
        source_url.drivername,
        source_url.username,
        source_url.database,
        source_url.port,
    ) != (
        "postgresql+pg8000",
        "calmops",
        "calmops",
        5432,
    ) or source_url.host not in ("localhost", "127.0.0.1", "::1"):
        raise SystemExit("Source snapshot URL does not target local source calmops.")

    source_engine = create_engine(
        source_url.set(host="127.0.0.1", port=5432),
        pool_pre_ping=True,
    )
candidate_data_engine = create_engine(
    admin_url.set(database="calmops"),
    pool_pre_ping=True,
)
snapshot_queries = {
    "services": (
        "SELECT id, name, description, environment, container_name, "
        "is_active, created_at, updated_at FROM public.services ORDER BY id"
    ),
    "incidents": (
        "SELECT id, service_id, title, description, severity, status, "
        "fingerprint, detected_at, resolved_at, created_at "
        "FROM public.incidents ORDER BY id"
    ),
    "evidence": (
        "SELECT id, incident_id, evidence_type, source, content, "
        "metadata_json, collected_at FROM public.evidence ORDER BY id"
    ),
}
schema_queries = {
    "columns": (
        "SELECT table_name, column_name, udt_name, data_type, "
        "character_maximum_length, numeric_precision, numeric_scale, "
        "datetime_precision, is_nullable, column_default, is_identity, "
        "identity_generation, is_generated, generation_expression "
        "FROM information_schema.columns WHERE table_schema = 'public' "
        "ORDER BY table_name, ordinal_position"
    ),
    "constraints": (
        "SELECT conname, contype, pg_get_constraintdef(oid, false), "
        "convalidated, condeferrable, condeferred FROM pg_constraint "
        "WHERE connamespace = 'public'::regnamespace ORDER BY conname"
    ),
    "indexes": (
        "SELECT tablename, indexname, indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' ORDER BY tablename, indexname"
    ),
}

def read_application_snapshot(engine):
    records = {}
    schema = {}
    with engine.connect() as connection:
        connection.execute(
            text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        )
        for table_name, query in snapshot_queries.items():
            records[table_name] = connection.execute(text(query)).all()
        for object_type, query in schema_queries.items():
            schema[object_type] = connection.execute(text(query)).all()
        connection.rollback()
    return records, schema

try:
    if source_engine is not None:
        source_snapshot, source_schema = read_application_snapshot(source_engine)
    candidate_snapshot, candidate_schema = read_application_snapshot(
        candidate_data_engine
    )
finally:
    if source_engine is not None:
        source_engine.dispose()
    candidate_data_engine.dispose()

if post_cutover:
    print(
        "PASS: candidate development records match the saved pre-cutover "
        "manifest; schema and role checks use the readiness SQL."
    )
else:
    if source_schema != candidate_schema:
        raise SystemExit(
            "Candidate application column, constraint, or index definitions "
            "differ from the source snapshot."
        )
    print(
        "PASS: candidate column definitions, constraints, foreign-key actions "
        "and index definitions match the source snapshot."
    )

    if source_snapshot != candidate_snapshot:
        source_counts = {name: len(rows) for name, rows in source_snapshot.items()}
        candidate_counts = {name: len(rows) for name, rows in candidate_snapshot.items()}
        raise SystemExit(
            "Candidate development records do not exactly match the source "
            f"snapshot (source counts={source_counts}, candidate counts={candidate_counts})."
        )
    print(
        "PASS: candidate development records match the read-only source snapshot, "
        "including UUIDs, timestamps, relationships and evidence content."
    )

if os.environ.get("CALMOPS_RUN_TESTS") == "1":
    child_env = os.environ.copy()
    candidate_url = test_url.render_as_string(hide_password=False)
    child_env["CALMOPS_TEST_DATABASE_URL"] = candidate_url
    child_env["DATABASE_URL"] = candidate_url
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q"],
        cwd=os.environ["CALMOPS_BACKEND_DIR"],
        env=child_env,
        check=False,
    )
    if result.returncode:
        raise SystemExit(result.returncode)
    print("PASS: pytest completed against the candidate test database.")
'@

    [System.IO.File]::WriteAllText(
        $script:PythonHelper,
        $pythonCode,
        (New-Object System.Text.UTF8Encoding($false))
    )

    $env:CALMOPS_TEST_ENV_FILE = $TestEnvironmentFile
    $env:CALMOPS_GLIBC_PASSWORD_FILE = $script:CandidatePasswordFile
    $env:CALMOPS_BACKEND_DIR = Join-Path $RepoRoot 'backend'
    $env:CALMOPS_RUN_TESTS = if ($SchemaConfiguration.RunApplicationRegression) {
        '1'
    }
    else {
        '0'
    }
    if ($PostCutover) {
        $env:CALMOPS_POST_CUTOVER = '1'
    }

    & $Python $script:PythonHelper
    if ($LASTEXITCODE -ne 0) {
        throw 'pg8000 connectivity or pytest validation failed.'
    }
    if (-not $SchemaConfiguration.RunApplicationRegression) {
        Write-Host 'DEFERRED: Application regression requires the Telemetry schema stage; no tests were reported as passed.'
    }
}

function Assert-OriginalInfrastructure {
    $source = Get-ContainerInspection -Name 'calmops-postgres'
    $redis = Get-ContainerInspection -Name 'calmops-redis'
    $sourceVolume = @($source.Mounts | Where-Object {
        $_.Type -eq 'volume' -and
        $_.Name -eq 'infrastructure_postgres_data'
    })
    $redisVolume = @($redis.Mounts | Where-Object {
        $_.Type -eq 'volume' -and
        $_.Name -eq 'infrastructure_redis_data'
    })
    $sourceStateValid = if ($PostCutover) {
        $source.State.Status -eq 'exited'
    }
    else {
        $source.State.Status -eq 'running' -and
            $source.State.Health.Status -eq 'healthy'
    }
    if (-not $sourceStateValid -or
        $source.Image -ne $SourceImage -or
        $sourceVolume.Count -ne 1 -or
        $redis.State.Status -ne 'running' -or
        $redis.State.Health.Status -ne 'healthy' -or
        $redis.Image -ne $RedisImage -or
        $redisVolume.Count -ne 1) {
        throw 'Original PostgreSQL or Redis infrastructure changed during validation.'
    }

    if ($PostCutover) {
        Write-Pass 'Original PostgreSQL remains fenced; its container and volume are preserved. Redis is unchanged.'
    }
    else {
        Write-Pass 'Original PostgreSQL and Redis containers and image identities remain unchanged.'
    }
}

try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Docker CLI is unavailable.'
    }
    if (-not (Test-Path -LiteralPath $ReadinessSql -PathType Leaf) -or
        -not (Test-Path -LiteralPath $TelemetryReadinessSql -PathType Leaf) -or
        -not (Test-Path -LiteralPath $SmokeSql -PathType Leaf)) {
        throw 'A readiness SQL entry point or smoke-test SQL is missing.'
    }

    if ($PostCutover) {
        Assert-CutoverState
    }

    Assert-CandidateIdentity
    Invoke-ReadinessSql -Database 'calmops'
    Invoke-ReadinessSql -Database 'calmops_test'

    Assert-CandidateIdentity
    if ($PostCutover) {
        $ValidationDatabase = 'calmops_test'
        Write-Pass 'Using the empty candidate test database for transactional TimescaleDB smoke checks; no database will be created or dropped.'
    }
    else {
        $databaseExists = (Invoke-CandidateSql `
            -Database 'postgres' `
            -Sql "SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = '$ValidationDatabase');").Trim()
        if ($databaseExists -ne 'f') {
            throw "Disposable database $ValidationDatabase already exists; refusing to reuse or drop it."
        }

        $createDatabaseSql = @"
CREATE DATABASE $ValidationDatabase
    WITH OWNER = calmops_glibc_admin
         ENCODING = 'UTF8'
         LOCALE_PROVIDER = libc
         LC_COLLATE = 'en_US.utf8'
         LC_CTYPE = 'en_US.utf8'
         TEMPLATE = template0;
"@
        Invoke-CandidateSql -Database 'postgres' -Sql $createDatabaseSql | Out-Null
        $script:ValidationDatabaseCreated = $true
        Write-Pass "Created disposable candidate database $ValidationDatabase with the approved locale."
    }

    Assert-CandidateIdentity
    $smokeOutput = Invoke-CandidateSql `
        -Database $ValidationDatabase `
        -Sql (Get-Content -Raw -LiteralPath $SmokeSql)
    if ($smokeOutput -notmatch '2026-01-01 10:00:00\+00\|3\|200' -or
        $smokeOutput -notmatch '2026-01-01 10:01:00\+00\|1\|400' -or
        $smokeOutput -notmatch 'Hypertable partition-key constraint verified') {
        throw 'TimescaleDB smoke output did not confirm both buckets and the unique-index restriction.'
    }

    $postRollbackHypertables = (Invoke-CandidateSql `
        -Database $ValidationDatabase `
        -Sql "SELECT COUNT(*) FROM timescaledb_information.hypertables WHERE hypertable_schema = 'calmops_validation';").Trim()
    if ($postRollbackHypertables -ne '0') {
        throw 'Smoke-test transaction left a hypertable after rollback.'
    }
    Write-Pass 'TimescaleDB extension, hypertable, aggregation, partition-key restriction, and rollback smoke checks passed.'

    Assert-CandidateIdentity
    Invoke-HostConnectivityAndTests

    & $Python -m compileall -q (Join-Path $RepoRoot 'backend')
    if ($LASTEXITCODE -ne 0) {
        throw 'Python compileall failed.'
    }
    Write-Pass 'Root .venv compileall passed.'

    & $Python -m pip check
    if ($LASTEXITCODE -ne 0) {
        throw 'Root .venv pip check failed.'
    }
    Write-Pass 'Root .venv pip check passed.'

    Assert-CandidateIdentity
    Invoke-ReadinessSql -Database 'calmops'
    Invoke-ReadinessSql -Database 'calmops_test'
    Assert-OriginalInfrastructure
}
finally {
    try {
        if ($script:ValidationDatabaseCreated) {
            Assert-CandidateIdentity
            Invoke-CandidateSql `
                -Database 'postgres' `
                -Sql "DROP DATABASE $ValidationDatabase;" | Out-Null
            $script:ValidationDatabaseCreated = $false
            Write-Pass "Removed only the disposable database created by this run: $ValidationDatabase."
        }
    }
    finally {
        if ($script:PythonHelper -and
            (Test-Path -LiteralPath $script:PythonHelper -PathType Leaf)) {
            Remove-Item -LiteralPath $script:PythonHelper -Force
        }

        $environmentNames = @(
            'CALMOPS_TEST_ENV_FILE',
            'CALMOPS_GLIBC_PASSWORD_FILE',
            'CALMOPS_BACKEND_DIR',
            'CALMOPS_RUN_TESTS',
            'CALMOPS_POST_CUTOVER'
        )
        foreach ($name in $environmentNames) {
            Remove-Item -Path "Env:\$name" -ErrorAction SilentlyContinue
        }
        if ($null -ne $script:PreviousTestUrl) {
            $env:CALMOPS_TEST_DATABASE_URL = $script:PreviousTestUrl
        }
        if ($null -ne $script:PreviousTestEnvFile) {
            $env:CALMOPS_TEST_ENV_FILE = $script:PreviousTestEnvFile
        }
        if ($null -ne $script:PreviousAdminPasswordFile) {
            $env:CALMOPS_GLIBC_PASSWORD_FILE = $script:PreviousAdminPasswordFile
        }
        if ($null -ne $script:PreviousBackendDirectory) {
            $env:CALMOPS_BACKEND_DIR = $script:PreviousBackendDirectory
        }
        if ($null -ne $script:PreviousRunTests) {
            $env:CALMOPS_RUN_TESTS = $script:PreviousRunTests
        }
        if ($null -ne $script:PreviousPostCutover) {
            $env:CALMOPS_POST_CUTOVER = $script:PreviousPostCutover
        }
    }
}

if ($PostCutover) {
    Write-Pass 'P3.5.1-02D-03 post-cutover readiness validation completed.'
}
else {
    Write-Pass 'P3.5.1-02C infrastructure readiness validation completed; no application cutover was performed.'
}
