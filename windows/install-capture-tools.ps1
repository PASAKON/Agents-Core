#Requires -Version 5.1
<#
.SYNOPSIS
  Install or undo the Capture Operator Phase 1 toolchain on winbox (Q-20261227-0459-1343).

.DESCRIPTION
  Installs into C:\mooniex\capture-tools only (never touches ea-live, MT5 in
  Program Files, or the org repo .venv). Uses official HTTPS download sources
  with pinned versions and strict SHA-256 verification (fail-closed on mismatch).

  Tools installed:
    1. scrcpy v5.2 (Genymobile/scrcpy GitHub Releases)
    2. adb / Android SDK Platform-Tools r35.0.2 (dl.google.com)
    3. auto-editor windows-x86_64.exe (WyattBlue/auto-editor GitHub Releases)
    4. Android SDK command-line tools 13114758 + emulator + Android 35 x86_64 AVD (dl.google.com)
    5. uiautomator2==3.15.2 inside an isolated venv ($InstallRoot\venv)

  CTO reviews and runs this script; agents MUST NOT execute it.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File windows\install-capture-tools.ps1
  powershell -ExecutionPolicy Bypass -File windows\install-capture-tools.ps1 -Undo
#>
[CmdletBinding()]
param(
    [string]$InstallRoot = "C:\mooniex\capture-tools",
    [switch]$SkipAvd,
    [switch]$Undo
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# --- Pinned official sources (verify before running) ---
$ScrcpyVersion       = "5.2"
$ScrcpyUrl           = "https://github.com/Genymobile/scrcpy/releases/download/v5.2/scrcpy-win64-v5.2.zip"
$ScrcpySha256        = "f5f70ed1f7fa09577f1b6d79743623bfd52f325c5e4d3c37eec6771d8234e0fa"

$PlatformToolsVer    = "r35.0.2"
$PlatformToolsUrl    = "https://dl.google.com/android/repository/platform-tools_r35.0.2-win.zip"
$PlatformToolsSha256 = "2975a3eac0b19182748d64195375ad056986561d994fffbdc64332a516300bb9"

$AutoEditorUrl       = "https://github.com/WyattBlue/auto-editor/releases/latest/download/auto-editor-windows-x86_64.exe"
$AutoEditorSha256    = "fc56d3d9b787a9c675109216fb4817ef3d485d0751a4b30312de4ff8f03426b3"

$CmdlineBuild        = "13114758"
$CmdlineUrl          = "https://dl.google.com/android/repository/commandlinetools-win-13114758_latest.zip"
$CmdlineSha256       = "98b565cb657b012dae6794cefc0f66ae1efb4690c699b78a614b4a6a3505b003"

$Uiautomator2Version = "3.15.2"
$AndroidApiPackage   = "platforms;android-35"
$AndroidImagePackage = "system-images;android-35;google_apis;x86_64"
$AvdName             = "capture_pilot"
$EstimatedDiskGb     = 15.0
$DiskLimitPct        = 90.0

$ManifestPath = Join-Path $InstallRoot "install-manifest.json"
$DownloadsDir = Join-Path $InstallRoot "downloads"
$ScrcpyDir    = Join-Path $InstallRoot "scrcpy"
$ToolsDir     = Join-Path $InstallRoot "bin"
$SdkDir       = Join-Path $InstallRoot "android-sdk"
$AvdDir       = Join-Path $InstallRoot "avd"
$VenvDir      = Join-Path $InstallRoot "venv"

function Assert-HttpsOfficialUrl {
    param([string]$Url)
    $uri = [Uri]$Url
    if ($uri.Scheme -ne "https") {
        throw "Refusing non-HTTPS URL: $Url"
    }
    $allowed = @("github.com", "dl.google.com")
    if ($allowed -notcontains $uri.Host.ToLowerInvariant()) {
        throw "Refusing non-official download host: $($uri.Host)"
    }
}

function Get-VerifiedFile {
    param(
        [string]$Url,
        [string]$OutFile,
        [string]$ExpectedSha256
    )
    Assert-HttpsOfficialUrl -Url $Url
    Write-Host "[download] $Url"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing
    $actual = (Get-FileHash -Path $OutFile -Algorithm SHA256).Hash.ToLowerInvariant()
    $expect = $ExpectedSha256.ToLowerInvariant()
    if ($actual -ne $expect) {
        Remove-Item -Path $OutFile -Force -ErrorAction SilentlyContinue
        throw "SHA-256 mismatch for $OutFile (expected $expect, got $actual)"
    }
    Write-Host "[verified] $OutFile ($actual)"
}

function Assert-DiskUnderLimit {
    $drive = [System.IO.Path]::GetPathRoot($InstallRoot).TrimEnd("\")
    $vol = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$drive'"
    if (-not $vol -or $vol.Size -le 0) {
        throw "Cannot inspect free disk on $drive"
    }
    $totalGb = [double]$vol.Size / 1GB
    $freeGb  = [double]$vol.FreeSpace / 1GB
    $usedAfterPct = 100.0 * (1.0 - (($freeGb - $EstimatedDiskGb) / $totalGb))
    Write-Host ("[disk] {0}: free={1:N2} GB / {2:N2} GB (after ~{3:N1} GB install: {4:N1}%)" -f $drive, $freeGb, $totalGb, $EstimatedDiskGb, $usedAfterPct)
    if ($usedAfterPct -ge $DiskLimitPct) {
        throw ("Refusing install: {0} would reach {1:N1}% (>= {2:N0}% limit)" -f $drive, $usedAfterPct, $DiskLimitPct)
    }
}

function Add-UserPathEntries {
    param([string[]]$Entries)
    $current = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($current) {
        $parts = @($current -split ";" | Where-Object { $_ -ne "" })
    }
    $added = @()
    foreach ($entry in $Entries) {
        if ($parts -notcontains $entry) {
            $parts += $entry
            $added += $entry
        }
    }
    [Environment]::SetEnvironmentVariable("Path", ($parts -join ";"), "User")
    return $added
}

function Remove-UserPathEntries {
    param([string[]]$Entries)
    $current = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $current) { return }
    $parts = @($current -split ";" | Where-Object { $_ -ne "" -and ($Entries -notcontains $_) })
    [Environment]::SetEnvironmentVariable("Path", ($parts -join ";"), "User")
}

function Invoke-Undo {
    Write-Host "[undo] Removing Capture Operator tools under $InstallRoot"
    $pathEntries = @()
    if (Test-Path $ManifestPath) {
        $manifest = Get-Content -Path $ManifestPath -Raw | ConvertFrom-Json
        if ($manifest.added_path_entries) {
            $pathEntries = @($manifest.added_path_entries)
        }
    } else {
        $pathEntries = @(
            (Join-Path $ScrcpyDir "scrcpy-win64-v$ScrcpyVersion"),
            (Join-Path $SdkDir "platform-tools"),
            (Join-Path $SdkDir "emulator"),
            $ToolsDir,
            (Join-Path $VenvDir "Scripts")
        )
    }
    Remove-UserPathEntries -Entries $pathEntries

    foreach ($varName in @("ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_AVD_HOME")) {
        $val = [Environment]::GetEnvironmentVariable($varName, "User")
        if ($val -and $val.StartsWith($InstallRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            [Environment]::SetEnvironmentVariable($varName, $null, "User")
            Write-Host "[undo] Cleared user env $varName"
        }
    }

    if (Test-Path $InstallRoot) {
        Remove-Item -Path $InstallRoot -Recurse -Force
        Write-Host "[undo] Removed $InstallRoot"
    } else {
        Write-Host "[undo] Nothing to remove at $InstallRoot"
    }
}

if ($Undo) {
    Invoke-Undo
    exit 0
}

Assert-DiskUnderLimit

New-Item -ItemType Directory -Path $DownloadsDir, $ScrcpyDir, $ToolsDir, $SdkDir, $AvdDir -Force | Out-Null

# 1. scrcpy v5.2
$scrcpyZip = Join-Path $DownloadsDir "scrcpy-win64-v$ScrcpyVersion.zip"
Get-VerifiedFile -Url $ScrcpyUrl -OutFile $scrcpyZip -ExpectedSha256 $ScrcpySha256
Expand-Archive -Path $scrcpyZip -DestinationPath $ScrcpyDir -Force

# 2. adb / Android platform-tools r35.0.2
$ptZip = Join-Path $DownloadsDir "platform-tools_$PlatformToolsVer-win.zip"
Get-VerifiedFile -Url $PlatformToolsUrl -OutFile $ptZip -ExpectedSha256 $PlatformToolsSha256
Expand-Archive -Path $ptZip -DestinationPath $SdkDir -Force

# 3. auto-editor standalone executable (pinned SHA-256)
$aeExe = Join-Path $ToolsDir "auto-editor.exe"
Get-VerifiedFile -Url $AutoEditorUrl -OutFile $aeExe -ExpectedSha256 $AutoEditorSha256

# 4. Android command-line tools + emulator + Android 35 x86_64 system image
$cliZip = Join-Path $DownloadsDir "commandlinetools-win-${CmdlineBuild}_latest.zip"
Get-VerifiedFile -Url $CmdlineUrl -OutFile $cliZip -ExpectedSha256 $CmdlineSha256
$cliExtract = Join-Path $SdkDir "cmdline-tools-tmp"
Expand-Archive -Path $cliZip -DestinationPath $cliExtract -Force
$cliLatest = Join-Path $SdkDir "cmdline-tools\latest"
New-Item -ItemType Directory -Path (Split-Path $cliLatest -Parent) -Force | Out-Null
if (Test-Path $cliLatest) { Remove-Item -Path $cliLatest -Recurse -Force }
Move-Item -Path (Join-Path $cliExtract "cmdline-tools") -Destination $cliLatest
Remove-Item -Path $cliExtract -Recurse -Force

$env:ANDROID_HOME = $SdkDir
$env:ANDROID_SDK_ROOT = $SdkDir
$env:ANDROID_AVD_HOME = $AvdDir
[Environment]::SetEnvironmentVariable("ANDROID_HOME", $SdkDir, "User")
[Environment]::SetEnvironmentVariable("ANDROID_SDK_ROOT", $SdkDir, "User")
[Environment]::SetEnvironmentVariable("ANDROID_AVD_HOME", $AvdDir, "User")

$sdkManager = Join-Path $cliLatest "bin\sdkmanager.bat"
$avdManager = Join-Path $cliLatest "bin\avdmanager.bat"
& $sdkManager --sdk_root=$SdkDir "emulator" "platform-tools" $AndroidApiPackage $AndroidImagePackage
if (-not $SkipAvd) {
    "no" | & $avdManager create avd --force --name $AvdName --package $AndroidImagePackage --path (Join-Path $AvdDir $AvdName)
}

# 5. uiautomator2==3.15.2 inside isolated venv
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "python not found on PATH; cannot create isolated venv for uiautomator2"
}
python -m venv $VenvDir
$venvPy = Join-Path $VenvDir "Scripts\python.exe"
& $venvPy -m pip install --no-input --upgrade pip
& $venvPy -m pip install --no-input "uiautomator2==$Uiautomator2Version"

$pathEntries = @(
    (Join-Path $ScrcpyDir "scrcpy-win64-v$ScrcpyVersion"),
    (Join-Path $SdkDir "platform-tools"),
    (Join-Path $SdkDir "emulator"),
    $ToolsDir,
    (Join-Path $VenvDir "Scripts")
)
$addedPath = Add-UserPathEntries -Entries $pathEntries

$manifest = @{
    installed_at       = (Get-Date).ToUniversalTime().ToString("o")
    install_root       = $InstallRoot
    scrcpy_version     = $ScrcpyVersion
    scrcpy_sha256      = $ScrcpySha256
    platform_tools_ver = $PlatformToolsVer
    platform_tools_sha = $PlatformToolsSha256
    auto_editor_sha256 = $AutoEditorSha256
    cmdline_build      = $CmdlineBuild
    cmdline_sha256     = $CmdlineSha256
    uiautomator2_ver   = $Uiautomator2Version
    avd_name           = $AvdName
    added_path_entries = $addedPath
} | ConvertTo-Json -Depth 4
Set-Content -Path $ManifestPath -Value $manifest -Encoding UTF8

# Clean up downloaded archives after verification & extraction
Remove-Item -Path $DownloadsDir -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "[done] Capture Operator toolchain installed under $InstallRoot (manifest: $ManifestPath)"
