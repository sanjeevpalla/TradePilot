# One-time set-up of the off-site backup copy: an encrypted folder in your Google Drive (HLD §13).
#
#   powershell -ExecutionPolicy Bypass -File scripts\offsite_setup.ps1            # first set-up
#   powershell -ExecutionPolicy Bypass -File scripts\offsite_setup.ps1 -Recover   # new PC: same passwords
#
# It installs rclone (winget) if needed, signs in to Google in your browser (access only to files rclone
# itself creates), and makes two rclone remotes in .\rclone\rclone.conf:
#   gdrive:    your Google Drive
#   tpbackup:  an encrypted folder, gdrive:TradePilot-backups (file contents and names encrypted)
# The backup container then copies every nightly dump to tpbackup:.
#
# Google sign-in uses your own OAuth client (Google Cloud Console, see README: "Off-site copy"); rclone's
# shared one is rate-limited. The script asks for its client ID and secret, or pass them:
#   ... offsite_setup.ps1 -ClientId <id>.apps.googleusercontent.com -ClientSecret <secret>
#
# The two encryption passwords are the only way to read the copies. They are written to
# .\rclone\RECOVERY-KEYS.txt: save them in your password manager (NOT on this PC only). If this PC is lost,
# run this script on the new PC with -Recover and type them in.
param([switch]$Recover, [string]$ClientId = "", [string]$ClientSecret = "")
# Not "Stop": Windows PowerShell turns any rclone stderr line (even a NOTICE) into an error. Each rclone
# call is judged by its exit code instead.
$ErrorActionPreference = "Continue"

$root = Split-Path $PSScriptRoot -Parent
$dir = Join-Path $root "rclone"
$conf = Join-Path $dir "rclone.conf"
$keys = Join-Path $dir "RECOVERY-KEYS.txt"
$folder = "TradePilot-backups"
New-Item -ItemType Directory -Force $dir | Out-Null

function Find-Rclone {
    $cmd = Get-Command rclone -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $link = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\rclone.exe"
    if (Test-Path $link) { return $link }
    $pkg = Get-ChildItem (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages") -Recurse -Filter rclone.exe `
        -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pkg) { return $pkg.FullName }
    return $null
}

function New-Password {
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return ([Convert]::ToBase64String($bytes)).Replace("+", "A").Replace("/", "B").Replace("=", "")
}

function Read-Plain([string]$prompt) {
    $secure = Read-Host -AsSecureString $prompt
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

$rclone = Find-Rclone
if (-not $rclone) {
    Write-Host "Installing rclone with winget..."
    winget install --id Rclone.Rclone -e --accept-source-agreements --accept-package-agreements
    $rclone = Find-Rclone
    if (-not $rclone) { throw "rclone not found after install; open a new terminal and run this again." }
}
Write-Host "rclone: $rclone"

$remotes = @()
if (Test-Path $conf) { $remotes = & $rclone --config $conf listremotes }

function Get-Client {
    if (-not $script:ClientId) {
        Write-Host ""
        Write-Host "Your Google OAuth client (Desktop app) from Google Cloud Console; see the README." -ForegroundColor Cyan
        $script:ClientId = (Read-Host "Client ID (ends in .apps.googleusercontent.com)").Trim()
    }
    if ($script:ClientId -and -not $script:ClientSecret) {
        $script:ClientSecret = (Read-Plain "Client secret (not shown)").Trim()
    }
    if (-not $script:ClientId -or -not $script:ClientSecret) { throw "A client ID and secret are needed." }
}

function Get-DriveToken {
    # rclone authorize opens the browser, waits for the sign-in and prints the token between two markers;
    # it is kept in a variable and never shown. The last argument is base64 of the remote's settings.
    $settings = @{ scope = "drive.file"; client_id = $script:ClientId; client_secret = $script:ClientSecret }
    # rclone reads the blob as URL-safe base64 without padding
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($settings | ConvertTo-Json -Compress)))
    $b64 = $b64.TrimEnd("=").Replace("+", "-").Replace("/", "_")
    Write-Host ""
    Write-Host "Your browser opens: sign in to Google and allow access. Then come back here." -ForegroundColor Cyan
    Write-Host "(Google may say the app is unverified: it is your own app; choose Continue.)"
    $log = Join-Path $env:TEMP "tp_rclone_authorize.log"
    # stdout carries the sign-in result (kept in a variable); stderr, rclone's log, goes to a file
    $out = (& $rclone --config $conf authorize "drive" $b64 2>$log) -join "`n"
    if ($out -notmatch '(?s)--->\s*(\S+)\s*<---') {
        Write-Host "rclone said:" -ForegroundColor Yellow
        Get-Content $log -Tail 8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  $_" }
        throw "Google sign-in did not finish; run this again."
    }
    $result = $Matches[1]
    if ($result.StartsWith("{")) {
        $token = $result  # the token itself
    } else {
        # given a settings blob, rclone answers with a base64 blob of settings: the token is in it
        $std = $result.Replace("-", "+").Replace("_", "/")
        $std += "=" * ((4 - $std.Length % 4) % 4)
        $answer = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($std)) | ConvertFrom-Json
        $token = if ($answer.token) { $answer.token } else { $answer.config_token }
        if ($token -isnot [string]) { $token = $token | ConvertTo-Json -Compress }
        if (-not $token) { throw "rclone's sign-in answer had no token." }
    }
    $token = $token -replace '\s+', ''
    # Windows PowerShell (before 7.3) drops the JSON's double quotes when calling rclone: escape them
    if (-not (Get-Variable PSNativeCommandArgumentPassing -ErrorAction SilentlyContinue)) {
        $token = $token.Replace('"', '\"')
    }
    return $token
}

$hasToken = (Test-Path $conf) -and ((Get-Content $conf) -match '^token = \S')
if ($remotes -notcontains "gdrive:") {
    Get-Client
    $token = Get-DriveToken
    & $rclone --config $conf config create gdrive drive scope=drive.file "client_id=$ClientId" `
        "client_secret=$ClientSecret" "token=$token" --non-interactive | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not save the Google Drive remote." }
} elseif (-not $hasToken) {
    Write-Host "gdrive: has no Google sign-in yet"
    Get-Client
    $token = Get-DriveToken
    & $rclone --config $conf config update gdrive "client_id=$ClientId" "client_secret=$ClientSecret" `
        "token=$token" --non-interactive | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not save the Google sign-in." }
} else {
    Write-Host "gdrive: already set up"
}

if ($remotes -notcontains "tpbackup:") {
    if ($Recover) {
        $p1 = Read-Plain "Encryption password (password)"
        $p2 = Read-Plain "Encryption salt (password2)"
    } else {
        $p1 = New-Password
        $p2 = New-Password
    }
    & $rclone --config $conf config create tpbackup crypt "remote=gdrive:$folder" `
        filename_encryption=standard directory_name_encryption=true "password=$p1" "password2=$p2" --obscure | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not create the encrypted remote." }
    if (-not $Recover) {
        @"
TradePilot off-site backup: encryption keys
Save both in your password manager. Without them the copies in Google Drive cannot be read.

Google Drive folder: $folder (rclone crypt, file names encrypted)
password:  $p1
password2: $p2

Restore on a new PC: install Docker, clone TradePilot, then
  powershell -ExecutionPolicy Bypass -File scripts\offsite_setup.ps1 -Recover
  docker compose run --rm backup fetch
  docker compose run --rm backup restore <the fetched file>
"@ | Out-File -Encoding utf8 $keys
        Write-Host ""
        Write-Host "Encryption keys written to $keys" -ForegroundColor Yellow
        Write-Host "Copy them to your password manager now: they are the only way to read the backups." -ForegroundColor Yellow
    }
} else {
    Write-Host "tpbackup: already set up"
}

Write-Host ""
Write-Host "Checking the encrypted folder..."
& $rclone --config $conf mkdir tpbackup:
& $rclone --config $conf lsf tpbackup:
if ($LASTEXITCODE -ne 0) { throw "Cannot reach tpbackup: (see the error above)." }
Write-Host "Off-site backup is set up. The backup container copies the newest dump within 5 minutes;"
Write-Host "to copy it now: docker compose run --rm backup offsite"
