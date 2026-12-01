[CmdletBinding()]
param(
    [switch]$Preflight,
    [ValidateSet('P3.5.1-02D-03')]
    [string]$ExecuteApproval
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$SourceContainer = 'calmops-postgres'
$CandidateContainer = 'calmops-timescale-glibc-candidate'
$RedisContainer = 'calmops-redis'
$ExpectedSourceId = '7712178372676849702'
$ExpectedCandidateId = '7712579221430718502'
$ExpectedSourceImage = 'sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf'
$ExpectedCandidateImage = 'sha256:1ffef5d61cce5fd992f78fd9055340409e59ddcccbbf626c2219d4e3b3d44808'
$ExpectedRedisImage = 'sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$CredentialDirectory = Join-Path $env:LOCALAPPDATA 'CalmOps\candidate-role-secrets'
$StateDirectory = Join-Path $env:LOCALAPPDATA 'CalmOps\cutover-state'
$StateFile = Join-Path $StateDirectory 'P3.5.1-02D-03.json'
$BackupDirectory = Join-Path $env:USERPROFILE 'CalmOpsBackups\P3.5.1-02D-03'
$BackendEnv = Join-Path $RepoRoot 'backend\.env'
$SourceConfigFile = $BackendEnv
$TestEnv = Join-Path $env:LOCALAPPDATA 'CalmOps\calmops-test.env'
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$script:ExecutionId = [guid]::NewGuid().ToString('N')
$script:ExecutionStartedAt = (Get-Date).ToUniversalTime().ToString('o')

function Get-Container {
    param([Parameter(Mandatory)][string]$Name)
    $raw = & docker inspect $Name 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Infrastructure identity check failed: container $Name is unavailable."
    }
    return (($raw -join "`n") | ConvertFrom-Json)[0]
}

function Assert-ContainerIdentity {
    $dockerOs = (& docker info --format '{{.OSType}}').Trim()
    if ($LASTEXITCODE -ne 0 -or $dockerOs -ne 'linux') {
        throw 'Docker must be available with the Linux engine.'
    }

    $source = Get-Container $SourceContainer
    $redis = Get-Container $RedisContainer
    $candidate = Get-Container $CandidateContainer

    if ($source.Image -ne $ExpectedSourceImage -or
        $source.State.Health.Status -ne 'healthy' -or
        -not (@($source.Mounts) | Where-Object {
            $_.PSObject.Properties.Name -contains 'Name' -and
            $_.Name -eq 'infrastructure_postgres_data'
        })) {
        throw 'Source identity or volume differs from the approved baseline.'
    }
    if ($redis.Image -ne $ExpectedRedisImage -or $redis.State.Health.Status -ne 'healthy' -or
        -not (@($redis.Mounts) | Where-Object {
            $_.PSObject.Properties.Name -contains 'Name' -and
            $_.Name -eq 'infrastructure_redis_data'
        })) {
        throw 'Redis identity or health differs from the approved baseline.'
    }
    if ($candidate.Image -ne $ExpectedCandidateImage -or
        -not (@($candidate.Mounts) | Where-Object {
            $_.PSObject.Properties.Name -contains 'Name' -and
            $_.Name -eq 'infrastructure_timescale_glibc_data'
        })) {
        throw 'Candidate identity or volume differs from the approved baseline.'
    }
    $portProperty = $candidate.NetworkSettings.Ports.PSObject.Properties['5432/tcp']
    if ($null -eq $portProperty -or $portProperty.Value.Count -eq 0 -or
        $portProperty.Value[0].HostPort -ne '5434') {
        throw 'Candidate endpoint is not the approved loopback port 5434.'
    }
}

function Get-SystemIdentifier {
    param([Parameter(Mandatory)][string]$Container)
    if ($Container -eq $CandidateContainer) {
        $identity = Invoke-CandidateReadonlySql -Database 'postgres' `
            -Sql 'SELECT system_identifier FROM pg_control_system();'
    }
    elseif ($Container -eq $SourceContainer) {
        $identity = Invoke-SourceReadonlySql -Database 'postgres' `
            -Sql 'SELECT system_identifier FROM pg_control_system();'
    }
    else {
        throw 'Unexpected PostgreSQL container identity.'
    }
    return $identity.Trim()
}

function Invoke-SourceReadonlySql {
    param(
        [Parameter(Mandatory)][string]$Database,
        [Parameter(Mandatory)][string]$Sql
    )
    if ($Database -notmatch '^[a-z0-9_]+$') { throw 'Invalid database name.' }
    if (-not (Test-Path -LiteralPath $SourceConfigFile -PathType Leaf)) {
        throw 'Protected source PostgreSQL configuration is unavailable.'
    }
    Assert-PrivateAcl -Path $SourceConfigFile

    $helperPath = Join-Path $env:TEMP (
        'calmops-source-readonly-' + [guid]::NewGuid().ToString('N') + '.py'
    )
    $sqlPath = Join-Path $env:TEMP (
        'calmops-source-readonly-' + [guid]::NewGuid().ToString('N') + '.sql'
    )
    $pythonCode = @'
import os
import subprocess
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

source_values = dotenv_values(os.environ["CALMOPS_SOURCE_CONFIG_FILE"])
raw_url = source_values.get("DATABASE_URL")
if not raw_url:
    raise SystemExit("Protected source database URL is unavailable.")
source_url = make_url(raw_url)
if (
    not source_url.drivername.startswith("postgresql")
    or source_url.username != "calmops"
    or source_url.host not in ("localhost", "127.0.0.1")
    or source_url.port not in (None, 5432)
    or not source_url.password
):
    raise SystemExit("Protected source database identity is invalid.")
password = source_url.password
sql = Path(os.environ["CALMOPS_SOURCE_SQL_FILE"]).read_bytes()
script = (
    "IFS= read -r PGPASSWORD; export PGPASSWORD; "
    "psql -X -v ON_ERROR_STOP=1 -A -t -F '|' "
    f"-h 127.0.0.1 -p 5432 -U calmops -d "
    f"{os.environ['CALMOPS_SOURCE_DATABASE']} -f -"
)
result = subprocess.run(
    [
        "docker", "exec", "-i", os.environ["CALMOPS_SOURCE_CONTAINER"],
        "bash", "-o", "pipefail", "-c", script,
    ],
    input=password.encode("utf-8") + b"\n" + sql,
    capture_output=True,
    check=False,
)
if result.returncode:
    raise SystemExit("Legacy PostgreSQL read-only query failed.")
print(result.stdout.decode("utf-8"), end="")
'@
    [IO.File]::WriteAllText($helperPath, $pythonCode, [Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText($sqlPath, $Sql, [Text.UTF8Encoding]::new($false))
    $previous = @{
        CALMOPS_SOURCE_CONTAINER = $env:CALMOPS_SOURCE_CONTAINER
        CALMOPS_SOURCE_CONFIG_FILE = $env:CALMOPS_SOURCE_CONFIG_FILE
        CALMOPS_SOURCE_DATABASE = $env:CALMOPS_SOURCE_DATABASE
        CALMOPS_SOURCE_SQL_FILE = $env:CALMOPS_SOURCE_SQL_FILE
    }
    try {
        $env:CALMOPS_SOURCE_CONTAINER = $SourceContainer
        $env:CALMOPS_SOURCE_CONFIG_FILE = $SourceConfigFile
        $env:CALMOPS_SOURCE_DATABASE = $Database
        $env:CALMOPS_SOURCE_SQL_FILE = $sqlPath
        $raw = & $Python $helperPath
        if ($LASTEXITCODE -ne 0) {
            throw 'Legacy PostgreSQL read-only query failed.'
        }
        return ($raw | ForEach-Object { "$_" }) -join "`n"
    }
    finally {
        Remove-Item -LiteralPath $helperPath, $sqlPath -Force -ErrorAction SilentlyContinue
        foreach ($variable in $previous.Keys) {
            $oldValue = $previous[$variable]
            if ($null -eq $oldValue) {
                Remove-Item "Env:\$variable" -ErrorAction SilentlyContinue
            }
            else {
                Set-Item "Env:\$variable" $oldValue
            }
        }
    }
}

function Invoke-CandidateReadonlySql {
    param(
        [Parameter(Mandatory)][string]$Database,
        [Parameter(Mandatory)][string]$Sql
    )
    if ($Database -notmatch '^[a-z0-9_]+$') { throw 'Invalid database name.' }
    $sql64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Sql))
    $remote = "set -eu; export PGPASSWORD=`"`$(cat /run/secrets/pg_password)`"; printf '%s' '$sql64' | base64 -d | psql -X -v ON_ERROR_STOP=1 -A -t -F '|' -h 127.0.0.1 -p 5432 -U calmops_glibc_admin -d $Database -f -"
    $remote64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($remote))
    $launcher = "echo '$remote64' | base64 -d | sh"
    $raw = & docker exec $CandidateContainer sh -c $launcher 2>&1
    if ($LASTEXITCODE -ne 0) {
        $details = ($raw | ForEach-Object { "$_" }) -join "`n"
        throw "Candidate read-only verification failed for $Database. $details"
    }
    return ($raw | ForEach-Object { "$_" }) -join "`n"
}

function Assert-PrivateAcl {
    param([Parameter(Mandatory)][string]$Path)
    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) { throw "Credential ACL gate failed for $Path." }
    $allowed = @(
        [Security.Principal.WindowsIdentity]::GetCurrent().User.Value,
        'S-1-5-18',
        'S-1-5-32-544'
    )
    foreach ($rule in $acl.Access) {
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value
        if ($sid -notin $allowed -or $rule.AccessControlType -ne
            [Security.AccessControl.AccessControlType]::Allow) {
            throw "Credential ACL contains an unexpected principal: $Path"
        }
    }
}

function Test-PrivateAcl {
    param([Parameter(Mandatory)][string]$Path)
    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) { return $false }
    $allowed = @(
        [Security.Principal.WindowsIdentity]::GetCurrent().User.Value,
        'S-1-5-18',
        'S-1-5-32-544'
    )
    foreach ($rule in $acl.Access) {
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value
        if ($sid -notin $allowed -or $rule.AccessControlType -ne
            [Security.AccessControl.AccessControlType]::Allow) {
            return $false
        }
    }
    return $true
}

function Set-PrivateStateAcl {
    New-Item -ItemType Directory -Force -Path $StateDirectory | Out-Null
    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls.exe $StateDirectory '/inheritance:r' '/grant:r' "*${userSid}:(OI)(CI)(M)" `
        '/grant:r' '*S-1-5-18:(OI)(CI)(F)' '/grant:r' '*S-1-5-32-544:(OI)(CI)(F)' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict cutover state ACL.' }
}

function Set-PrivateBackupAcl {
    param([Parameter(Mandatory)][string]$Path, [switch]$Directory)
    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($Directory) {
        & icacls.exe $Path '/inheritance:r' '/grant:r' "*${userSid}:(OI)(CI)(M)" `
            '/grant:r' '*S-1-5-18:(OI)(CI)(F)' '/grant:r' '*S-1-5-32-544:(OI)(CI)(F)' | Out-Null
    } else {
        & icacls.exe $Path '/inheritance:r' '/grant:r' "*${userSid}:(M)" `
            '/grant:r' '*S-1-5-18:(F)' '/grant:r' '*S-1-5-32-544:(F)' | Out-Null
    }
    if ($LASTEXITCODE -ne 0) { throw "Could not restrict private backup ACL: $Path" }
    Assert-PrivateAcl -Path $Path
}

function Save-State {
    param(
        [Parameter(Mandatory)][string]$Parity,
        [Parameter(Mandatory)][string[]]$Stages,
        [string]$ManifestHash = '',
        [string[]]$BackupReferences = @(),
        [string]$PriorStateBackupReference = '',
        [string]$Approval = ''
    )
    Set-PrivateStateAcl
    $stageTimestamps = @{}
    if (Test-Path -LiteralPath $StateFile -PathType Leaf) {
        $existing = Get-Content -Raw -LiteralPath $StateFile | ConvertFrom-Json
        $executionProperty = $existing.PSObject.Properties['execution_id']
        $sameExecution = $null -ne $executionProperty -and
            $executionProperty.Value -eq $script:ExecutionId
        if ($sameExecution) {
            $existingStateBackup = $existing.PSObject.Properties[
                'prior_state_backup_reference'
            ]
            if (-not $PriorStateBackupReference -and $null -ne $existingStateBackup) {
                $PriorStateBackupReference = $existingStateBackup.Value
            }
        }
        else {
            if (-not $PriorStateBackupReference -or
                -not (Test-Path -LiteralPath $PriorStateBackupReference -PathType Leaf)) {
                throw 'Existing cutover state must be preserved before it can be replaced.'
            }
            Assert-PrivateAcl -Path $PriorStateBackupReference
        }
        $stageProperties = $null
        $timestampsProperty = $existing.PSObject.Properties['timestamps']
        if ($null -ne $timestampsProperty) {
            $stageProperties = $timestampsProperty.Value.PSObject.Properties['stages']
        }
        if ($sameExecution -and $null -ne $stageProperties) {
            foreach ($property in $stageProperties.Value.PSObject.Properties) {
                $stageTimestamps[$property.Name] = $property.Value
            }
        }
        $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        & icacls.exe $StateFile "/grant:r" "*${userSid}:(M)" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Could not make the existing cutover state replaceable.' }
        Remove-Item -LiteralPath $StateFile -Force
    }
    $timestamp = (Get-Date).ToUniversalTime().ToString('o')
    foreach ($stage in $Stages) {
        if (-not $stageTimestamps.ContainsKey($stage)) {
            $stageTimestamps[$stage] = $timestamp
        }
    }
    $state = [ordered]@{
        task = 'P3.5.1-02D-03'
        execution_id = $script:ExecutionId
        source_container = $SourceContainer
        source_system_identifier = $ExpectedSourceId
        candidate_container = $CandidateContainer
        candidate_system_identifier = $ExpectedCandidateId
        redis_container = $RedisContainer
        endpoint = '127.0.0.1:5434'
        database = 'calmops'
        parity = $Parity
        baseline_manifest_sha256 = $ManifestHash
        timestamps = @{
            started_utc = $script:ExecutionStartedAt
            updated_utc = $timestamp
            stages = $stageTimestamps
        }
        completed_stages = $Stages
        approval = $Approval
        backup_directory = $BackupDirectory
        configuration_backup_references = $BackupReferences
        prior_state_backup_reference = $PriorStateBackupReference
    }
    if (Test-Path -LiteralPath $StateFile -PathType Leaf) {
        Remove-Item -LiteralPath $StateFile -Force
    }
    [IO.File]::WriteAllText(
        $StateFile,
        ($state | ConvertTo-Json -Depth 5),
        [Text.UTF8Encoding]::new($false)
    )
    & icacls.exe $StateFile '/inheritance:r' "/grant:r" "*$([Security.Principal.WindowsIdentity]::GetCurrent().User.Value):(R)" `
        '/grant:r' '*S-1-5-18:(F)' '/grant:r' '*S-1-5-32-544:(F)' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict cutover state file ACL.' }
}

$execute = [bool]$ExecuteApproval
if (-not $Preflight -and -not $execute) {
    $Preflight = $true
}

if ($execute -and $ExecuteApproval -ne 'P3.5.1-02D-03') {
    throw 'Explicit P3.5.1-02D-03 cutover approval is required.'
}

if ($execute) {
    $candidateState = Get-Container $CandidateContainer
    if ($candidateState.State.Status -ne 'running') {
        & docker start $CandidateContainer | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Could not start the approved TimescaleDB candidate.' }
    }
}

Assert-ContainerIdentity
$sourceId = Get-SystemIdentifier -Container $SourceContainer
$candidateId = Get-SystemIdentifier -Container $CandidateContainer
if ($sourceId -ne $ExpectedSourceId) { throw 'Source system identifier mismatch.' }
if ($candidateId -ne $ExpectedCandidateId) { throw 'Candidate system identifier mismatch.' }

$appCredential = Join-Path $CredentialDirectory 'calmops_app_rw.txt'
$migratorCredential = Join-Path $CredentialDirectory 'calmops_migrator.txt'
foreach ($credential in @($appCredential, $migratorCredential, $TestEnv)) {
    if (-not (Test-Path -LiteralPath $credential -PathType Leaf)) {
        throw "Protected cutover credential is missing: $credential"
    }
    Assert-PrivateAcl -Path $credential
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Root .venv Python executable is missing.'
}

$sourceManifest = Invoke-SourceReadonlySql -Database calmops `
    -Sql (Get-Content -Raw (Join-Path $PSScriptRoot 'verify-data-parity.sql'))
$candidateManifest = Invoke-CandidateReadonlySql -Database calmops `
    -Sql (Get-Content -Raw (Join-Path $PSScriptRoot 'verify-data-parity.sql'))
if ($sourceManifest -ne $candidateManifest) {
    throw 'Source/candidate development data parity failed; do not synchronize or cut over.'
}
$manifestHasher = [Security.Cryptography.SHA256]::Create()
try {
    $manifestHash = [BitConverter]::ToString(
        $manifestHasher.ComputeHash(
            [Text.Encoding]::UTF8.GetBytes($candidateManifest.TrimEnd([char[]]@("`r", "`n")))
        )
    ).Replace('-', '').ToLowerInvariant()
}
finally {
    $manifestHasher.Dispose()
}

foreach ($database in @('calmops', 'calmops_test')) {
    Invoke-CandidateReadonlySql -Database $database `
        -Sql (Get-Content -Raw (Join-Path $PSScriptRoot 'verify-readiness.sql')) |
        Out-Null
}
Invoke-CandidateReadonlySql -Database 'calmops' `
    -Sql (Get-Content -Raw (Join-Path $PSScriptRoot 'verify-roles.sql')) |
    Out-Null

foreach ($container in @($SourceContainer, $CandidateContainer)) {
    $testCountSql = 'SELECT (SELECT COUNT(*) FROM public.services), (SELECT COUNT(*) FROM public.incidents), (SELECT COUNT(*) FROM public.evidence);'
    $testCounts = if ($container -eq $SourceContainer) {
        Invoke-SourceReadonlySql -Database calmops_test -Sql $testCountSql
    }
    else {
        Invoke-CandidateReadonlySql -Database calmops_test -Sql $testCountSql
    }
    if ($testCounts.Trim() -ne '0|0|0') {
        throw "Test database is not empty on $container; cutover is blocked."
    }
    $openSourceTransactions = Invoke-SourceReadonlySql -Database calmops `
        -Sql "SELECT COUNT(*) FROM pg_stat_activity WHERE datname = 'calmops' AND pid <> pg_backend_pid() AND backend_type = 'client backend' AND xact_start IS NOT NULL;"
    if ($openSourceTransactions.Trim() -ne '0') {
        throw 'Source has open client transactions; source writers must remain quiescent before cutover.'
    }
}

if ($Preflight) {
    Write-Host 'PASS: Cutover preflight identity, parity, empty-test, schema, extension, role, and HBA checks passed.'
    Write-Host 'PASS: No state file, configuration, or container state was changed.'
    $blocked = $false
    if ((Test-Path -LiteralPath $BackendEnv -PathType Leaf) -and
        -not (Test-PrivateAcl -Path $BackendEnv)) {
        Write-Host 'BLOCKED: backend .env ACL is not restricted; approved execution will back it up securely before applying a private ACL.'
        $blocked = $true
    }
    if (Test-Path -LiteralPath $StateFile -PathType Leaf) {
        $existingState = Get-Content -Raw -LiteralPath $StateFile | ConvertFrom-Json
        $baselineProperty = $existingState.PSObject.Properties['baseline_manifest_sha256']
        $backupProperty = $existingState.PSObject.Properties['configuration_backup_references']
        $stateStages = @()
        $stagesProperty = $existingState.PSObject.Properties['completed_stages']
        if ($null -ne $stagesProperty) { $stateStages = @($stagesProperty.Value) }
        $existingSource = Get-Container $SourceContainer
        if ($existingState.task -ne 'P3.5.1-02D-03' -or
            $null -eq $baselineProperty -or
            $baselineProperty.Value -notmatch '^[0-9a-f]{64}$' -or
            $null -eq $backupProperty -or
            @($backupProperty.Value).Count -ne 2 -or
            ($stateStages -contains 'source_fenced' -and
                $existingSource.State.Status -eq 'running')) {
            Write-Host 'BLOCKED: Existing cutover state is incomplete or conflicts with live source state; approved execution will preserve it before recording a new run.'
            $blocked = $true
        }
    }
    if ($blocked) { exit 2 }
    Write-Host 'BLOCKED: Execution requires explicit P3.5.1-02D-03 approval.'
    exit 0
}

$timestamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$runBackup = Join-Path $BackupDirectory $timestamp
New-Item -ItemType Directory -Force -Path $BackupDirectory | Out-Null
Set-PrivateBackupAcl -Path $BackupDirectory -Directory
Get-ChildItem -LiteralPath $BackupDirectory -Directory | ForEach-Object {
    Set-PrivateBackupAcl -Path $_.FullName -Directory
    Get-ChildItem -LiteralPath $_.FullName -File | ForEach-Object {
        Set-PrivateBackupAcl -Path $_.FullName
    }
}
New-Item -ItemType Directory -Force -Path $runBackup | Out-Null
Set-PrivateBackupAcl -Path $runBackup -Directory
foreach ($path in @($BackendEnv, $TestEnv)) {
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        $backupPath = Join-Path $runBackup ([IO.Path]::GetFileName($path))
        Copy-Item -LiteralPath $path -Destination $backupPath -Force
        Set-PrivateBackupAcl -Path $backupPath
    }
}
$priorStateBackupReference = ''
if (Test-Path -LiteralPath $StateFile -PathType Leaf) {
    $priorStateBackupReference = Join-Path $runBackup 'prior-cutover-state.json'
    Copy-Item -LiteralPath $StateFile -Destination $priorStateBackupReference
    Set-PrivateBackupAcl -Path $priorStateBackupReference
}
foreach ($path in @($BackendEnv, $TestEnv)) {
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        Set-PrivateBackupAcl -Path $path
    }
}
Save-State -Parity 'PASS: rechecked before execution' `
    -Stages @('preflight','identity','credential_acl','development_parity','test_database_empty','configuration_backup') `
    -ManifestHash $manifestHash `
    -BackupReferences @((Join-Path $runBackup '.env'), (Join-Path $runBackup 'calmops-test.env')) `
    -PriorStateBackupReference $priorStateBackupReference `
    -Approval $ExecuteApproval

$appPassword = (Get-Content -Raw -LiteralPath $appCredential).Trim()
$migratorPassword = (Get-Content -Raw -LiteralPath $migratorCredential).Trim()
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Root .venv is unavailable.' }

& docker stop $SourceContainer | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Could not fence the source PostgreSQL container.' }
$sourceAfterFence = Get-Container $SourceContainer
if ($sourceAfterFence.State.Status -ne 'exited') {
    throw 'Source PostgreSQL did not remain fenced after the stop request.'
}
Save-State -Parity 'PASS: rechecked before source fencing and configuration transition' `
    -Stages @('preflight','identity','credential_acl','development_parity','test_database_empty','configuration_backup','source_fenced') `
    -ManifestHash $manifestHash `
    -BackupReferences @((Join-Path $runBackup '.env'), (Join-Path $runBackup 'calmops-test.env')) `
    -PriorStateBackupReference $priorStateBackupReference `
    -Approval $ExecuteApproval

$urlHelper = Join-Path $env:TEMP ("calmops-cutover-" + [guid]::NewGuid().ToString('N') + '.py')
$urlCode = @'
import os
from pathlib import Path
from sqlalchemy.engine import URL

credential_dir = Path(os.environ["CALMOPS_CREDENTIAL_DIRECTORY"])
backend_env = Path(os.environ["CALMOPS_BACKEND_ENV"])
test_env = Path(os.environ["CALMOPS_TEST_ENV"])

app_password = (credential_dir / "calmops_app_rw.txt").read_text(encoding="utf-8").strip()
migrator_password = (credential_dir / "calmops_migrator.txt").read_text(encoding="utf-8").strip()

def render(role, password, database):
    return URL.create(
        "postgresql+pg8000",
        username=role,
        password=password,
        host="127.0.0.1",
        port=5434,
        database=database,
    ).render_as_string(hide_password=False)

test_values = {}
for line in test_env.read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.lstrip().startswith("#"):
        key, value = line.split("=", 1)
        test_values[key] = value
from sqlalchemy import make_url
raw_test = test_values.get("DATABASE_URL")
if not raw_test:
    raise SystemExit("CALMOPS_TEST_DATABASE_URL is missing.")
test_url = make_url(raw_test)
if (
    test_url.drivername != "postgresql+pg8000"
    or test_url.database != "calmops_test"
    or test_url.username != "calmops_test_rw"
    or test_url.host not in ("localhost", "127.0.0.1", "::1")
    or test_url.port not in (None, 5432, 5434)
    or not test_url.password
):
    raise SystemExit("Test URL identity validation failed.")
test_url = test_url.set(host="127.0.0.1", port=5434)

backend_bytes = backend_env.read_bytes()
if backend_bytes and not any(backend_bytes):
    lines = []
else:
    backend_text = backend_bytes.decode("utf-8-sig")
    if "\x00" in backend_text:
        raise SystemExit("Backend environment file contains unexpected NUL bytes.")
    lines = backend_text.splitlines()
updated = []
database_seen = False
migration_seen = False
for line in lines:
    if line.startswith("DATABASE_URL="):
        updated.append("DATABASE_URL=" + render("calmops_app_rw", app_password, "calmops"))
        database_seen = True
    elif line.startswith("MIGRATION_DATABASE_URL="):
        updated.append("MIGRATION_DATABASE_URL=" + render("calmops_migrator", migrator_password, "calmops"))
        migration_seen = True
    else:
        updated.append(line)
if not database_seen:
    updated.append("DATABASE_URL=" + render("calmops_app_rw", app_password, "calmops"))
if not migration_seen:
    updated.append("MIGRATION_DATABASE_URL=" + render("calmops_migrator", migrator_password, "calmops"))
if not any(line.startswith("APP_NAME=") for line in updated):
    updated.insert(0, "APP_NAME=CalmOps")
if not any(line.startswith("APP_VERSION=") for line in updated):
    updated.append("APP_VERSION=0.1.0")
if not any(line.startswith("DEBUG=") for line in updated):
    updated.append("DEBUG=true")
if not any(line.startswith("REDIS_URL=") for line in updated):
    updated.append("REDIS_URL=redis://localhost:6379/0")
backend_env.write_text("\n".join(updated) + "\n", encoding="utf-8")
test_env.write_text(
    "\n".join(
        ("DATABASE_URL=" + test_url.render_as_string(hide_password=False)
         if line.startswith("DATABASE_URL=") else line)
        for line in test_env.read_text(encoding="utf-8").splitlines()
    ) + "\n",
    encoding="utf-8",
)
'@
[IO.File]::WriteAllText($urlHelper, $urlCode, [Text.UTF8Encoding]::new($false))
try {
    $previous = @{
        CredentialDirectory = $env:CALMOPS_CREDENTIAL_DIRECTORY
        BackendEnv = $env:CALMOPS_BACKEND_ENV
        TestEnv = $env:CALMOPS_TEST_ENV
    }
    $env:CALMOPS_CREDENTIAL_DIRECTORY = $CredentialDirectory
    $env:CALMOPS_BACKEND_ENV = $BackendEnv
    $env:CALMOPS_TEST_ENV = $TestEnv
    & $Python $urlHelper
    if ($LASTEXITCODE -ne 0) { throw 'Candidate URL configuration failed.' }
}
finally {
    Remove-Item -LiteralPath $urlHelper -Force -ErrorAction SilentlyContinue
    if ($null -eq $previous.CredentialDirectory) { Remove-Item Env:\CALMOPS_CREDENTIAL_DIRECTORY -ErrorAction SilentlyContinue } else { $env:CALMOPS_CREDENTIAL_DIRECTORY = $previous.CredentialDirectory }
    if ($null -eq $previous.BackendEnv) { Remove-Item Env:\CALMOPS_BACKEND_ENV -ErrorAction SilentlyContinue } else { $env:CALMOPS_BACKEND_ENV = $previous.BackendEnv }
    if ($null -eq $previous.TestEnv) { Remove-Item Env:\CALMOPS_TEST_ENV -ErrorAction SilentlyContinue } else { $env:CALMOPS_TEST_ENV = $previous.TestEnv }
}

Write-Host 'PASS: Configuration backup and candidate URL construction completed.'

$authHelper = Join-Path $env:TEMP ("calmops-cutover-auth-" + [guid]::NewGuid().ToString('N') + '.py')
$authCode = @'
import os
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

credential_dir = Path(os.environ["CALMOPS_CREDENTIAL_DIRECTORY"])
backend_values = dotenv_values(os.environ["CALMOPS_BACKEND_ENV"])
test_values = dotenv_values(os.environ["CALMOPS_TEST_ENV"])
raw_test = test_values.get("DATABASE_URL")
if not raw_test:
    raise SystemExit("Candidate test URL is missing.")
test_url = make_url(raw_test)
if (
    test_url.drivername != "postgresql+pg8000"
    or test_url.username != "calmops_test_rw"
    or test_url.database != "calmops_test"
    or test_url.host != "127.0.0.1"
    or test_url.port != 5434
    or not test_url.password
):
    raise SystemExit("Candidate test configuration identity mismatch.")

for role, filename, config_key in (
    ("calmops_app_rw", "calmops_app_rw.txt", "DATABASE_URL"),
    ("calmops_migrator", "calmops_migrator.txt", "MIGRATION_DATABASE_URL"),
):
    password = (credential_dir / filename).read_text(encoding="utf-8").strip()
    raw_url = backend_values.get(config_key)
    if not raw_url:
        raise SystemExit(f"{config_key} is missing from backend configuration.")
    url = make_url(raw_url)
    if (
        url.drivername != "postgresql+pg8000"
        or url.username != role
        or url.password != password
        or url.host != "127.0.0.1"
        or url.port != 5434
        or url.database != "calmops"
    ):
        raise SystemExit(f"{config_key} does not match the approved candidate identity.")
    engine = create_engine(url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            identity = connection.execute(
                text("SELECT current_database(), current_user, inet_server_port()")
            ).one()
            if identity != ("calmops", role, 5432):
                raise SystemExit("Candidate runtime identity mismatch.")
    finally:
        engine.dispose()

test_engine = create_engine(test_url, pool_pre_ping=True)
try:
    with test_engine.connect() as connection:
        identity = connection.execute(
            text("SELECT current_database(), current_user")
        ).one()
        if identity != ("calmops_test", "calmops_test_rw"):
            raise SystemExit("Candidate test-role identity mismatch.")
finally:
    test_engine.dispose()
print("PASS: Runtime, migration and test role authentication identities.")
'@
[IO.File]::WriteAllText($authHelper, $authCode, [Text.UTF8Encoding]::new($false))
try {
    $previous = @{
        CredentialDirectory = $env:CALMOPS_CREDENTIAL_DIRECTORY
        TestEnv = $env:CALMOPS_TEST_ENV
        BackendEnv = $env:CALMOPS_BACKEND_ENV
    }
    $env:CALMOPS_CREDENTIAL_DIRECTORY = $CredentialDirectory
    $env:CALMOPS_TEST_ENV = $TestEnv
    $env:CALMOPS_BACKEND_ENV = $BackendEnv
    & $Python $authHelper
    if ($LASTEXITCODE -ne 0) { throw 'Actual candidate runtime authentication verification failed.' }
}
finally {
    Remove-Item -LiteralPath $authHelper -Force -ErrorAction SilentlyContinue
    if ($null -eq $previous.CredentialDirectory) { Remove-Item Env:\CALMOPS_CREDENTIAL_DIRECTORY -ErrorAction SilentlyContinue } else { $env:CALMOPS_CREDENTIAL_DIRECTORY = $previous.CredentialDirectory }
    if ($null -eq $previous.TestEnv) { Remove-Item Env:\CALMOPS_TEST_ENV -ErrorAction SilentlyContinue } else { $env:CALMOPS_TEST_ENV = $previous.TestEnv }
    if ($null -eq $previous.BackendEnv) { Remove-Item Env:\CALMOPS_BACKEND_ENV -ErrorAction SilentlyContinue } else { $env:CALMOPS_BACKEND_ENV = $previous.BackendEnv }
}

Set-PrivateBackupAcl -Path $BackendEnv
Set-PrivateBackupAcl -Path $TestEnv
Save-State -Parity 'PASS: source/candidate parity and runtime role authentication completed' `
    -Stages @('preflight','identity','credential_acl','development_parity','test_database_empty','configuration_backup','source_fenced','configuration_applied','database_roles_verified') `
    -ManifestHash $manifestHash `
    -BackupReferences @((Join-Path $runBackup '.env'), (Join-Path $runBackup 'calmops-test.env')) `
    -PriorStateBackupReference $priorStateBackupReference `
    -Approval $ExecuteApproval
Write-Host 'PASS: Cutover configuration applied; normal application writes remain gated on acceptance checks.'
