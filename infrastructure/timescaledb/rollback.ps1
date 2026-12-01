[CmdletBinding()]
param(
    [switch]$Preflight,
    [ValidateSet('P3.5.1-02D-03-ROLLBACK')]
    [string]$ExecuteApproval
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$SourceContainer = 'calmops-postgres'
$CandidateContainer = 'calmops-timescale-glibc-candidate'
$ExpectedSourceId = '7712178372676849702'
$ExpectedCandidateId = '7712579221430718502'
$ExpectedSourceImage = 'sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf'
$ExpectedCandidateImage = 'sha256:1ffef5d61cce5fd992f78fd9055340409e59ddcccbbf626c2219d4e3b3d44808'
$ExpectedSourceVolume = 'infrastructure_postgres_data'
$ExpectedCandidateVolume = 'infrastructure_timescale_glibc_data'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$SourceConfigFile = $null
$BackendEnv = Join-Path $RepoRoot 'backend\.env'
$TestEnv = Join-Path $env:LOCALAPPDATA 'CalmOps\calmops-test.env'
$StateFile = Join-Path $env:LOCALAPPDATA 'CalmOps\cutover-state\P3.5.1-02D-03.json'
$RollbackGateFile = Join-Path $env:LOCALAPPDATA 'CalmOps\cutover-state\P3.5.1-02D-03-rollback-gate.json'
$BackupDirectory = Join-Path $env:USERPROFILE 'CalmOpsBackups\P3.5.1-02D-03'

function Get-Container {
    param([Parameter(Mandatory)][string]$Name)
    $raw = & docker inspect $Name 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Container unavailable: $Name" }
    return (($raw -join "`n") | ConvertFrom-Json)[0]
}

function Get-ManifestHash {
    param([Parameter(Mandatory)][string]$Manifest)
    $hasher = [Security.Cryptography.SHA256]::Create()
    try {
        $normalized = $Manifest.TrimEnd("`r", "`n")
        return [BitConverter]::ToString(
            $hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($normalized))
        ).Replace('-', '').ToLowerInvariant()
    }
    finally {
        $hasher.Dispose()
    }
}

function Assert-PrivateAcl {
    param([Parameter(Mandatory)][string]$Path)
    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) {
        throw "Protected rollback configuration ACL is missing: $Path"
    }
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
            throw "Unexpected principal in protected rollback configuration: $Path"
        }
    }
}

function Set-PrivateFileAcl {
    param([Parameter(Mandatory)][string]$Path)
    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls.exe $Path '/inheritance:r' '/grant:r' "*${userSid}:(M)" `
        '/grant:r' '*S-1-5-18:(F)' '/grant:r' '*S-1-5-32-544:(F)' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not restrict restored configuration ACL: $Path" }
    Assert-PrivateAcl -Path $Path
}

function Get-SystemId {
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
database = os.environ["CALMOPS_SOURCE_DATABASE"]
if not database.isascii() or not database.replace("_", "").isalnum():
    raise SystemExit("Source database identity is invalid.")
script = (
    "IFS= read -r PGPASSWORD; export PGPASSWORD; "
    "psql -X -v ON_ERROR_STOP=1 -A -t -F '|' "
    f"-h 127.0.0.1 -p 5432 -U calmops -d {database} -f -"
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
    if ($LASTEXITCODE -ne 0) { throw "Candidate read-only query failed for $Database." }
    return ($raw | ForEach-Object { "$_" }) -join "`n"
}

function Invoke-Manifest {
    param(
        [Parameter(Mandatory)][string]$Container,
        [Parameter(Mandatory)][string]$Database
    )
    $sql = Get-Content -Raw (Join-Path $PSScriptRoot 'verify-data-parity.sql')
    if ($Container -eq $CandidateContainer) {
        return Invoke-CandidateReadonlySql -Database $Database -Sql $sql
    }
    if ($Container -eq $SourceContainer) {
        return Invoke-SourceReadonlySql -Database $Database -Sql $sql
    }
    throw 'Unexpected PostgreSQL container for manifest verification.'
}

function Assert-QuiescedRollbackState {
    if (-not (Test-Path -LiteralPath $RollbackGateFile -PathType Leaf)) {
        throw 'BLOCKED: Protected writer-quiescence/write-enable state is missing; manual reconciliation is required.'
    }
    Assert-PrivateAcl -Path $RollbackGateFile
    try {
        $gate = Get-Content -Raw -LiteralPath $RollbackGateFile | ConvertFrom-Json
    }
    catch {
        throw 'BLOCKED: Protected writer-quiescence/write-enable state is invalid; manual reconciliation is required.'
    }
    if ($null -eq $gate) {
        throw 'BLOCKED: Protected writer-quiescence/write-enable state is unknown; manual reconciliation is required.'
    }
    $writerProperty = $gate.PSObject.Properties['writer_quiesced']
    $writeEnabledProperty = $gate.PSObject.Properties['write_enabled']
    $taskProperty = $gate.PSObject.Properties['task']
    $endpointProperty = $gate.PSObject.Properties['endpoint']
    $candidateIdProperty = $gate.PSObject.Properties[
        'candidate_system_identifier'
    ]
    if ($null -eq $taskProperty -or
        $taskProperty.Value -ne 'P3.5.1-02D-03' -or
        $null -eq $endpointProperty -or
        $endpointProperty.Value -ne '127.0.0.1:5434' -or
        $null -eq $candidateIdProperty -or
        $candidateIdProperty.Value -ne $ExpectedCandidateId -or
        $null -eq $writerProperty -or
        $writerProperty.Value -isnot [bool] -or
        -not $writerProperty.Value -or
        $null -eq $writeEnabledProperty -or
        $writeEnabledProperty.Value -isnot [bool] -or
        $writeEnabledProperty.Value) {
        throw 'BLOCKED: Writer quiescence or protected write-enable state is unknown or unsafe; manual reconciliation is required.'
    }

    $activeWriters = Invoke-CandidateReadonlySql -Database 'calmops' `
        -Sql "SELECT COUNT(*) FROM pg_stat_activity WHERE datname = 'calmops' AND usename IN ('calmops_app_rw', 'calmops_migrator') AND backend_type = 'client backend';"
    if ($activeWriters.Trim() -ne '0') {
        throw 'BLOCKED: Candidate application or migration sessions remain; manual reconciliation is required.'
    }
}

$execute = [bool]$ExecuteApproval
if (-not $Preflight -and -not $execute) { $Preflight = $true }
if ($execute -and $ExecuteApproval -ne 'P3.5.1-02D-03-ROLLBACK') {
    throw 'Explicit P3.5.1-02D-03-ROLLBACK approval is required.'
}

$source = Get-Container $SourceContainer
$candidate = Get-Container $CandidateContainer
if ($source.Image -ne $ExpectedSourceImage -or
    -not (@($source.Mounts) | Where-Object {
        $_.PSObject.Properties.Name -contains 'Name' -and
        $_.Name -eq $ExpectedSourceVolume
    })) {
    throw 'Source container image or preserved volume identity mismatch.'
}
if ($candidate.Image -ne $ExpectedCandidateImage -or
    -not (@($candidate.Mounts) | Where-Object {
        $_.PSObject.Properties.Name -contains 'Name' -and
        $_.Name -eq $ExpectedCandidateVolume
    })) {
    throw 'Candidate container image or preserved volume identity mismatch.'
}
if ($candidate.State.Status -ne 'running') {
    throw 'Candidate must remain running for rollback preflight; it was not started automatically.'
}
$candidateId = Get-SystemId $CandidateContainer
if ($candidateId -ne $ExpectedCandidateId) { throw 'Candidate identity mismatch.' }
$candidateManifest = Invoke-Manifest -Container $CandidateContainer -Database calmops
if (-not (Test-Path -LiteralPath $StateFile -PathType Leaf)) {
    throw 'Protected cutover state is unavailable; rollback cannot be validated.'
}
$state = Get-Content -Raw -LiteralPath $StateFile | ConvertFrom-Json
$baselineProperty = $state.PSObject.Properties['baseline_manifest_sha256']
$backupReferencesProperty = $state.PSObject.Properties[
    'configuration_backup_references'
]
$completedStagesProperty = $state.PSObject.Properties['completed_stages']
$completedStages = if ($null -ne $completedStagesProperty) {
    @($completedStagesProperty.Value)
}
else {
    @()
}
if ($state.task -ne 'P3.5.1-02D-03' -or
    $state.source_system_identifier -ne $ExpectedSourceId -or
    $state.candidate_system_identifier -ne $ExpectedCandidateId -or
    $state.endpoint -ne '127.0.0.1:5434' -or
    $null -eq $baselineProperty -or
    $baselineProperty.Value -notmatch '^[0-9a-f]{64}$' -or
    $null -eq $backupReferencesProperty -or
    @($backupReferencesProperty.Value).Count -lt 2 -or
    'source_fenced' -notin $completedStages -or
    'configuration_applied' -notin $completedStages) {
    throw 'Cutover state does not contain a valid synchronized candidate baseline.'
}
Assert-PrivateAcl -Path $StateFile
Assert-QuiescedRollbackState
$candidateManifestHash = Get-ManifestHash -Manifest $candidateManifest
if ($candidateManifestHash -ne $baselineProperty.Value) {
    Write-Host 'BLOCKED: Candidate/source development manifests differ; reconciliation is required.'
    Write-Host 'BLOCKED: Candidate development data changed since cutover; automatic rollback is disabled.'
    Write-Host 'BLOCKED: Source container and both database volumes are preserved.'
    exit 2
}

if (-not (Test-Path -LiteralPath $BackupDirectory -PathType Container)) {
    throw 'Protected cutover backup directory is unavailable.'
}
$backupReferences = @($backupReferencesProperty.Value)
if ($backupReferences.Count -lt 2) {
    throw 'Cutover state does not identify the application and test configuration backups.'
}
foreach ($backup in $backupReferences) {
    if (-not (Test-Path -LiteralPath $backup -PathType Leaf)) {
        throw 'A protected rollback configuration backup is missing.'
    }
    Assert-PrivateAcl -Path $backup
}
$SourceConfigFile = $backupReferences[0]

if ($Preflight) {
    Write-Host 'PASS: Rollback preflight identity and parity checks passed.'
    Write-Host 'PASS: Candidate development data still matches the pre-cutover manifest.'
    Write-Host 'PASS: Protected write-enable state is disabled and candidate writers are quiescent.'
    Write-Host 'PASS: Protected rollback backup is available.'
    if ($source.State.Status -ne 'running') {
        Write-Host 'PASS: Original source remains fenced; its container and volume identities match the saved cutover baseline.'
    } else {
        $sourceId = Get-SystemId $SourceContainer
        if ($sourceId -ne $ExpectedSourceId) { throw 'Source identity mismatch.' }
        $sourceManifest = Invoke-Manifest -Container $SourceContainer -Database calmops
        if ($sourceManifest -ne $candidateManifest) {
            throw 'Live source and candidate manifests differ; rollback requires data reconciliation.'
        }
        Write-Host 'PASS: Live source system identity and manifest match the candidate.'
    }
    Write-Host 'BLOCKED: Execution requires P3.5.1-02D-03-ROLLBACK approval.'
    exit 0
}

Assert-QuiescedRollbackState
if ($source.State.Status -ne 'running') {
    & docker start $SourceContainer | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not start source PostgreSQL for rollback identity verification.' }
}
$sourceId = Get-SystemId $SourceContainer
if ($sourceId -ne $ExpectedSourceId) { throw 'Source identity mismatch.' }
$sourceManifest = Invoke-Manifest -Container $SourceContainer -Database calmops
if ($sourceManifest -ne $candidateManifest) {
    throw 'Live source and candidate manifests differ; rollback requires data reconciliation.'
}

Copy-Item -LiteralPath $backupReferences[0] -Destination $BackendEnv -Force
Copy-Item -LiteralPath $backupReferences[1] -Destination $TestEnv -Force
Set-PrivateFileAcl -Path $BackendEnv
Set-PrivateFileAcl -Path $TestEnv
Write-Host 'PASS: Legacy configuration restored and source PostgreSQL restarted.'
