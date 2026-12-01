[CmdletBinding()]
param(
    [ValidateSet('Development', 'Test')]
    [string]$Environment = 'Development'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$directory = Join-Path $env:LOCALAPPDATA (
    'CalmOps\redis\' + $Environment.ToLowerInvariant()
)
$managedFiles = @(
    (Join-Path $directory 'users.acl'),
    (Join-Path $directory 'app-password.txt'),
    (Join-Path $directory 'admin-password.txt'),
    (Join-Path $directory 'compose.env')
)
if ($managedFiles | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf }) {
    throw 'Redis credential files already exist; refusing to replace protected credentials.'
}

function Set-PrivateAcl {
    param([Parameter(Mandatory)][string]$Path, [switch]$Directory)
    $permissions = if ($Directory) { '(OI)(CI)F' } else { 'F' }
    & icacls.exe $Path '/inheritance:r' '/grant:r' "*${userSid}:${permissions}" `
        '/grant:r' "*S-1-5-18:${permissions}" `
        '/grant:r' "*S-1-5-32-544:${permissions}" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not restrict Redis credential file permissions.'
    }
}

function New-Secret {
    $bytes = New-Object byte[] 32
    $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
        return ([BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant())
    }
    finally {
        [Array]::Clear($bytes, 0, $bytes.Length)
        $generator.Dispose()
    }
}

New-Item -ItemType Directory -Force -Path $directory | Out-Null
Set-PrivateAcl -Path $directory -Directory

$appPassword = New-Secret
$adminPassword = New-Secret
$aclPath = Join-Path $directory 'users.acl'
$appPasswordPath = Join-Path $directory 'app-password.txt'
$adminPasswordPath = Join-Path $directory 'admin-password.txt'
$composeEnvironmentPath = Join-Path $directory 'compose.env'
$acl = @(
    'user default off'
    "user calmops_app on >$appPassword ~calmops:* +ping +xadd +xgroup|create +xreadgroup +xack +xpending +xautoclaim +xinfo|stream +xinfo|groups +xinfo|consumers +xrange"
    "user calmops_admin on >$adminPassword ~* +@all"
) -join "`n"

[IO.File]::WriteAllText($aclPath, "$acl`n", [Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText(
    $appPasswordPath,
    "$appPassword`n",
    [Text.UTF8Encoding]::new($false)
)
[IO.File]::WriteAllText(
    $adminPasswordPath,
    "$adminPassword`n",
    [Text.UTF8Encoding]::new($false)
)
[IO.File]::WriteAllText(
    $composeEnvironmentPath,
    "CALMOPS_REDIS_ACL_FILE=$aclPath`nCALMOPS_REDIS_APP_PASSWORD_FILE=$appPasswordPath`n",
    [Text.UTF8Encoding]::new($false)
)

foreach ($path in @(
        $aclPath,
        $appPasswordPath,
        $adminPasswordPath,
        $composeEnvironmentPath
    )) {
    Set-PrivateAcl -Path $path
}

Write-Output "Protected Redis $Environment credentials created under the current user's LocalAppData."
Write-Output "Use the protected compose environment file at: $composeEnvironmentPath"
Write-Output 'The generated credentials were not displayed.'
