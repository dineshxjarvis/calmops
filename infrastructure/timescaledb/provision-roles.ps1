[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$CandidateContainer = 'calmops-timescale-glibc-candidate'
$ExpectedSystemIdentifier = '7712579221430718502'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$ProvisionSql = Join-Path $PSScriptRoot 'provision-roles.sql'
$VerifySql = Join-Path $PSScriptRoot 'verify-roles.sql'
$CredentialDirectory = Join-Path $env:LOCALAPPDATA 'CalmOps\candidate-role-secrets'
$Python = Join-Path $RepoRoot '.venv\Scripts\python.exe'

function Get-SecurePassword {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RNGCryptoServiceProvider]::new()
    try {
        $rng.GetBytes($bytes)
    }
    finally {
        $rng.Dispose()
    }
    $base64 = [Convert]::ToBase64String($bytes).TrimEnd('=')
    return $base64.Replace('+', '-').Replace('/', '_')
}

function Set-PrivateDirectoryAcl {
    param([Parameter(Mandatory)][string]$Path)

    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls.exe $Path '/inheritance:r' '/grant:r' `
        "*${userSid}:(OI)(CI)(M)" `
        '/grant:r' '*S-1-5-18:(OI)(CI)(F)' `
        '/grant:r' '*S-1-5-32-544:(OI)(CI)(F)' | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not restrict the private credential directory ACL.'
    }

    Assert-PrivateAcl -Path $Path -Directory
}

function Set-PrivateCredentialAcl {
    param(
        [Parameter(Mandatory)][string]$Path,
        [switch]$Writable
    )

    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $userRights = if ($Writable) { 'M' } else { 'R' }
    & icacls.exe $Path '/inheritance:r' "/grant:r" "*${userSid}:($userRights)" `
        '/grant:r' '*S-1-5-18:(F)' '/grant:r' '*S-1-5-32-544:(F)' | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not set private credential file ACL.'
    }

    Assert-PrivateAcl -Path $Path -Writable:$Writable
}

function Assert-PrivateAcl {
    param(
        [Parameter(Mandatory)][string]$Path,
        [switch]$Directory,
        [switch]$Writable
    )

    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) {
        throw 'Private credential ACL inheritance must be disabled.'
    }

    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $allowedSids = @($userSid, 'S-1-5-18', 'S-1-5-32-544')
    $rules = @($acl.Access)
    foreach ($rule in $rules) {
        $sid = $rule.IdentityReference.Translate(
            [Security.Principal.SecurityIdentifier]
        ).Value
        if ($sid -notin $allowedSids -or
            $rule.AccessControlType -ne
                [Security.AccessControl.AccessControlType]::Allow) {
            throw 'Private credential ACL contains an unexpected principal or deny rule.'
        }
    }

    foreach ($sid in $allowedSids) {
        $sidRules = @($rules | Where-Object {
            $_.IdentityReference.Translate(
                [Security.Principal.SecurityIdentifier]
            ).Value -eq $sid
        })
        if ($sidRules.Count -eq 0) {
            throw 'Private credential ACL is missing a required principal.'
        }
        $requiredRights = if ($sid -eq $userSid) {
            if ($Directory) {
                [Security.AccessControl.FileSystemRights]::Modify
            }
            elseif ($Writable) {
                [Security.AccessControl.FileSystemRights]::Modify
            }
            else {
                [Security.AccessControl.FileSystemRights]::Read
            }
        }
        else {
            [Security.AccessControl.FileSystemRights]::FullControl
        }
        $hasRequiredRights = $false
        foreach ($rule in $sidRules) {
            if (($rule.FileSystemRights -band $requiredRights) -eq
                $requiredRights) {
                $hasRequiredRights = $true
            }
        }
        if (-not $hasRequiredRights) {
            throw 'Private credential ACL is missing required access rights.'
        }
        if ($sid -eq $userSid -and -not $Directory -and -not $Writable -and
            ($rules | Where-Object {
                $_.IdentityReference.Translate(
                    [Security.Principal.SecurityIdentifier]
                ).Value -eq $sid -and
                ($_.FileSystemRights -band [Security.AccessControl.FileSystemRights]::Write) -ne 0
            })) {
            throw 'Private credential file grants the current user write access.'
        }
    }
}

function Test-CandidateRoleAuthentication {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw 'Root .venv Python executable is missing for role authentication checks.'
    }

    $helper = Join-Path $env:TEMP (
        'calmops-role-auth-' + [guid]::NewGuid().ToString('N') + '.py'
    )
    $code = @'
import os
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

credential_dir = Path(os.environ["CALMOPS_CANDIDATE_CREDENTIAL_DIRECTORY"])
for role in ("calmops_app_rw", "calmops_migrator"):
    password = (credential_dir / f"{role}.txt").read_text(
        encoding="utf-8"
    ).strip()
    url = URL.create(
        "postgresql+pg8000",
        username=role,
        password=password,
        host="127.0.0.1",
        port=5434,
        database="calmops",
    )
    engine = create_engine(url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            identity = connection.execute(
                text("SELECT current_database(), current_user, inet_server_port()")
            ).one()
            if identity != ("calmops", role, 5432):
                raise SystemExit("Candidate role authentication identity mismatch.")
    finally:
        engine.dispose()
print("PASS: Candidate runtime and migration role authentication.")
'@
    try {
        [IO.File]::WriteAllText(
            $helper,
            $code,
            [Text.UTF8Encoding]::new($false)
        )
        $previousCredentialDirectory = $env:CALMOPS_CANDIDATE_CREDENTIAL_DIRECTORY
        $env:CALMOPS_CANDIDATE_CREDENTIAL_DIRECTORY = $CredentialDirectory
        try {
            & $Python $helper
            if ($LASTEXITCODE -ne 0) {
                throw 'Candidate role authentication checks failed.'
            }
        }
        finally {
            if ($null -eq $previousCredentialDirectory) {
                Remove-Item Env:\CALMOPS_CANDIDATE_CREDENTIAL_DIRECTORY `
                    -ErrorAction SilentlyContinue
            }
            else {
                $env:CALMOPS_CANDIDATE_CREDENTIAL_DIRECTORY =
                    $previousCredentialDirectory
            }
        }
    }
    finally {
        if (Test-Path -LiteralPath $helper -PathType Leaf) {
            Remove-Item -LiteralPath $helper -Force
        }
    }
}

if (-not (Test-Path -LiteralPath $ProvisionSql -PathType Leaf) -or
    -not (Test-Path -LiteralPath $VerifySql -PathType Leaf)) {
    throw 'Candidate role SQL scripts are missing.'
}

$candidate = & docker inspect $CandidateContainer 2>&1
if ($LASTEXITCODE -ne 0) {
    throw 'Approved candidate container is unavailable.'
}
$candidate = ($candidate -join "`n" | ConvertFrom-Json)[0]
if ($candidate.State.Status -ne 'running' -or
    $candidate.State.Health.Status -ne 'healthy' -or
    $candidate.Image -ne 'sha256:1ffef5d61cce5fd992f78fd9055340409e59ddcccbbf626c2219d4e3b3d44808') {
    throw 'Candidate identity or health differs from the approved baseline.'
}

$systemSql = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('SELECT system_identifier FROM pg_control_system();'))
$identityRemote = 'set -eu; export PGPASSWORD="$(cat /run/secrets/pg_password)"; printf %s ' + $systemSql + ' | base64 -d | psql -X -v ON_ERROR_STOP=1 -A -t -h 127.0.0.1 -p 5432 -U calmops_glibc_admin -d postgres'
$identityRemote64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($identityRemote))
$systemIdentifier = & docker exec $CandidateContainer sh -c ('echo ' + $identityRemote64 + ' | base64 -d | sh')
if ($LASTEXITCODE -ne 0 -or $systemIdentifier.Trim() -ne $ExpectedSystemIdentifier) {
    throw 'Candidate system identifier differs from the approved target.'
}

New-Item -ItemType Directory -Force -Path $CredentialDirectory | Out-Null
Set-PrivateDirectoryAcl -Path $CredentialDirectory
$appFile = Join-Path $CredentialDirectory 'calmops_app_rw.txt'
$migratorFile = Join-Path $CredentialDirectory 'calmops_migrator.txt'
$credentialsExisted = Test-Path -LiteralPath $appFile
if ($credentialsExisted -xor (Test-Path -LiteralPath $migratorFile)) {
    throw 'Credential file set is incomplete; refusing to provision roles.'
}
if ($credentialsExisted) {
    Assert-PrivateAcl -Path $appFile
    Assert-PrivateAcl -Path $migratorFile
    $appPassword = (Get-Content -Raw -LiteralPath $appFile).Trim()
    $migratorPassword = (Get-Content -Raw -LiteralPath $migratorFile).Trim()
    if ($appPassword -cnotmatch '^[A-Za-z0-9_-]{43}$' -or
        $migratorPassword -cnotmatch '^[A-Za-z0-9_-]{43}$') {
        throw 'Existing private credential file has an invalid format or length.'
    }
}
else {
    $appPassword = Get-SecurePassword
    $migratorPassword = Get-SecurePassword
    New-Item -ItemType File -Path $appFile | Out-Null
    New-Item -ItemType File -Path $migratorFile | Out-Null
    Set-PrivateCredentialAcl -Path $appFile -Writable
    Set-PrivateCredentialAcl -Path $migratorFile -Writable
    [IO.File]::WriteAllText($appFile, $appPassword, [Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText($migratorFile, $migratorPassword, [Text.UTF8Encoding]::new($false))
    Set-PrivateCredentialAcl -Path $appFile
    Set-PrivateCredentialAcl -Path $migratorFile
}

if ($appPassword -cnotmatch '^[A-Za-z0-9_-]{43}$' -or
    $migratorPassword -cnotmatch '^[A-Za-z0-9_-]{43}$') {
    throw 'Candidate role credential has an invalid format or length.'
}

if ($credentialsExisted) {
    Test-CandidateRoleAuthentication
}
else {
    $rolePresenceSql = [Convert]::ToBase64String(
        [Text.Encoding]::UTF8.GetBytes(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('calmops_app_rw', 'calmops_migrator'));"
        )
    )
    $rolePresenceCommand = 'set -eu; export PGPASSWORD="$(cat /run/secrets/pg_password)"; printf %s ' +
        $rolePresenceSql +
        ' | base64 -d | psql -X -v ON_ERROR_STOP=1 -A -t -h 127.0.0.1 -p 5432 -U calmops_glibc_admin -d postgres'
    $rolePresenceCommand64 = [Convert]::ToBase64String(
        [Text.Encoding]::UTF8.GetBytes($rolePresenceCommand)
    )
    $rolePresence = & docker exec $CandidateContainer sh -c (
        'echo ' + $rolePresenceCommand64 + ' | base64 -d | sh'
    )
    if ($LASTEXITCODE -ne 0 -or $rolePresence.Trim() -ne 'f') {
        throw 'Role credentials are missing for existing candidate roles; refusing password replacement.'
    }
}

$preamble = "\set ON_ERROR_STOP on`n\set app_password '$appPassword'`n\set migrator_password '$migratorPassword'`n"
$payload = $preamble + (Get-Content -Raw -LiteralPath $ProvisionSql)
$remoteShell = 'set -eu; PGPASSWORD=`cat /run/secrets/pg_password`; export PGPASSWORD; psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 5432 -U calmops_glibc_admin -d postgres -f -'
$previousPreference = $ErrorActionPreference
try {
    $ErrorActionPreference = 'Continue'
    $provisionOutput = $payload | & docker exec -i $CandidateContainer `
        sh -c $remoteShell 2>&1
    $provisionExitCode = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $previousPreference
}
if ($provisionExitCode -ne 0) {
    throw 'Candidate role provisioning failed.'
}

$verifyPayload = "\set ON_ERROR_STOP on`n\connect calmops`n" + (Get-Content -Raw -LiteralPath $VerifySql)
$previousPreference = $ErrorActionPreference
try {
    $ErrorActionPreference = 'Continue'
    $verifyOutput = $verifyPayload | & docker exec -i $CandidateContainer `
        sh -c $remoteShell 2>&1
    $verifyExitCode = $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $previousPreference
}
if ($verifyExitCode -ne 0) {
    throw 'Candidate role verification failed.'
}

Test-CandidateRoleAuthentication

Write-Host 'PASS: Candidate-only runtime and migrator roles provisioned and verified.'
