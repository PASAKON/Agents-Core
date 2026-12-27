#Requires -Version 5.1
<#
.SYNOPSIS
  Install or undo the Capture Operator Phase 1 toolchain on winbox (Q-20261227-0459-1343).

.DESCRIPTION
  Installs into the fixed path C:\mooniex\capture-tools only (never touches ea-live,
  MT5 in Program Files, or the org repo .venv). Uses official HTTPS download sources
  with pinned versions and strict SHA-256 verification (fail-closed on mismatch).

  Default (light tools):
    1. scrcpy v5.2 (Genymobile/scrcpy GitHub Releases)
    2. adb / Android SDK Platform-Tools r35.0.2 (dl.google.com)
    3. auto-editor 31.13.0 windows-x86_64.exe (WyattBlue/auto-editor GitHub Releases)
    4. uiautomator2==3.15.2 inside an isolated venv (C:\mooniex\capture-tools\venv)

  Optional (-WithEmulator, requires -AcceptAndroidLicense after CEO card approval):
    5. Eclipse Temurin JDK 17.0.21.1+2 zip inside C:\mooniex\capture-tools\jdk
       (JAVA_HOME set for this process only, never system/user-wide)
    6. Android SDK command-line tools 13114758 + emulator + Android 35 x86_64 AVD
       (checks emulator -accel-check; never enables Windows features or drivers)

  CTO reviews and runs this script; agents MUST NOT execute it.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File windows\install-capture-tools.ps1
  powershell -ExecutionPolicy Bypass -File windows\install-capture-tools.ps1 -WithEmulator -AcceptAndroidLicense
  powershell -ExecutionPolicy Bypass -File windows\install-capture-tools.ps1 -Undo
#>
[CmdletBinding()]
param(
    [switch]$WithEmulator,
    [switch]$AcceptAndroidLicense,
    [switch]$SkipAvd,
    [switch]$Undo
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# --- Fixed install root (never parameterized, so -Undo cannot delete arbitrary paths) ---
$InstallRoot = "C:\mooniex\capture-tools"
$MarkerPath  = Join-Path $InstallRoot ".capture-tools-marker"

# --- Pinned official sources (verify before running) ---
$ScrcpyVersion       = "5.2"
$ScrcpyUrl           = "https://github.com/Genymobile/scrcpy/releases/download/v5.2/scrcpy-win64-v5.2.zip"
$ScrcpySha256        = "f5f70ed1f7fa09577f1b6d79743623bfd52f325c5e4d3c37eec6771d8234e0fa"

$PlatformToolsVer    = "r35.0.2"
$PlatformToolsUrl    = "https://dl.google.com/android/repository/platform-tools_r35.0.2-win.zip"
$PlatformToolsSha256 = "2975a3eac0b19182748d64195375ad056986561d994fffbdc64332a516300bb9"

$AutoEditorVersion   = "31.13.0"
$AutoEditorUrl       = "https://github.com/WyattBlue/auto-editor/releases/download/31.13.0/auto-editor-windows-x86_64.exe"
$AutoEditorSha256    = "fc56d3d9b787a9c675109216fb4817ef3d485d0751a4b30312de4ff8f03426b3"

$TemurinVersion      = "17.0.21.1+2"
$TemurinUrl          = "https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/OpenJDK17U-jdk_x64_windows_hotspot_17.0.21.1_2.zip"
$TemurinSha256       = "eafba0944f777abdc74d5aad16049c9b5a1275b6ce99e2939ba9f7f3e6f08c87"

$CmdlineBuild        = "13114758"
$CmdlineUrl          = "https://dl.google.com/android/repository/commandlinetools-win-13114758_latest.zip"
$CmdlineSha256       = "98b565cb657b012dae6794cefc0f66ae1efb4690c699b78a614b4a6a3505b003"

$Uiautomator2Version = "3.15.2"
$AndroidApiPackage   = "platforms;android-35"
$AndroidImagePackage = "system-images;android-35;google_apis;x86_64"
$AvdName             = "capture_pilot"
$DiskLimitPct        = 90.0
$EstimatedDiskGb     = if ($WithEmulator) { 15.0 } else { 1.0 }

$ManifestPath = Join-Path $InstallRoot "install-manifest.json"
$DownloadsDir = Join-Path $InstallRoot "downloads"
$ScrcpyDir    = Join-Path $InstallRoot "scrcpy"
$ToolsDir     = Join-Path $InstallRoot "bin"
$JdkDir       = Join-Path $InstallRoot "jdk"
$SdkDir       = Join-Path $InstallRoot "android-sdk"
$AvdDir       = Join-Path $InstallRoot "avd"
$VenvDir      = Join-Path $InstallRoot "venv"

$AndroidEnvVars = @("ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_AVD_HOME")

function Assert-SafeInstallRoot {
    $full = [System.IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")
    if ($full -ine "C:\mooniex\capture-tools") {
        throw "Refusing unexpected install root: $full"
    }
    if (Test-Path -LiteralPath $full) {
        $item = Get-Item -LiteralPath $full -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing symlink/junction at $full"
        }
    }
    $parent = Split-Path -Path $full -Parent
    if (Test-Path -LiteralPath $parent) {
        $pItem = Get-Item -LiteralPath $parent -Force
        if (($pItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing symlink/junction at parent $parent"
        }
    }
}

function Assert-LastExitOk {
    param([string]$Label)
    if ($LASTEXITCODE -ne 0) {
        throw "$Label failed with exit code $LASTEXITCODE"
    }
}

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
    Assert-SafeInstallRoot
    if (-not (Test-Path -LiteralPath $InstallRoot)) {
        Write-Host "[undo] Nothing to remove at $InstallRoot"
        return
    }
    if (-not (Test-Path -LiteralPath $MarkerPath)) {
        throw "Refusing undo: missing marker file $MarkerPath"
    }

    Write-Host "[undo] Removing Capture Operator tools under $InstallRoot"
    $pathEntries = @()
    $prevEnv = $null
    if (Test-Path -LiteralPath $ManifestPath) {
        $manifest = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
        if ($manifest.added_path_entries) {
            $pathEntries = @($manifest.added_path_entries)
        }
        if ($manifest.prev_env) {
            $prevEnv = $manifest.prev_env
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

    foreach ($varName in $AndroidEnvVars) {
        if ($null -ne $prevEnv -and ($prevEnv.PSObject.Properties.Name -contains $varName)) {
            $oldVal = $prevEnv.$varName
            [Environment]::SetEnvironmentVariable($varName, $oldVal, "User")
            Write-Host "[undo] Restored user env $varName"
        } else {
            $curVal = [Environment]::GetEnvironmentVariable($varName, "User")
            if ($curVal -and $curVal.StartsWith($InstallRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
                [Environment]::SetEnvironmentVariable($varName, $null, "User")
                Write-Host "[undo] Cleared user env $varName"
            }
        }
    }

    Remove-Item -LiteralPath $InstallRoot -Recurse -Force
    Write-Host "[undo] Removed $InstallRoot"
}

if ($Undo) {
    Invoke-Undo
    exit 0
}

Assert-SafeInstallRoot

if ($WithEmulator -and -not $AcceptAndroidLicense) {
    throw "Android SDK license acceptance required for -WithEmulator. Re-run with -AcceptAndroidLicense after CEO card approval."
}

Assert-DiskUnderLimit

New-Item -ItemType Directory -Path $DownloadsDir, $ScrcpyDir, $ToolsDir, $SdkDir, $AvdDir -Force | Out-Null
Set-Content -LiteralPath $MarkerPath -Value "capture-tools-v1" -Encoding ASCII

# Record previous user env values BEFORE modifying anything
$prevEnv = @{}
foreach ($varName in $AndroidEnvVars) {
    $prevEnv[$varName] = [Environment]::GetEnvironmentVariable($varName, "User")
}

# 1. scrcpy v5.2
$scrcpyZip = Join-Path $DownloadsDir "scrcpy-win64-v$ScrcpyVersion.zip"
Get-VerifiedFile -Url $ScrcpyUrl -OutFile $scrcpyZip -ExpectedSha256 $ScrcpySha256
Expand-Archive -Path $scrcpyZip -DestinationPath $ScrcpyDir -Force

# 2. adb / Android platform-tools r35.0.2
$ptZip = Join-Path $DownloadsDir "platform-tools_$PlatformToolsVer-win.zip"
Get-VerifiedFile -Url $PlatformToolsUrl -OutFile $ptZip -ExpectedSha256 $PlatformToolsSha256
Expand-Archive -Path $ptZip -DestinationPath $SdkDir -Force

# 3. auto-editor 31.13.0 standalone executable (pinned tag + SHA-256)
$aeExe = Join-Path $ToolsDir "auto-editor.exe"
Get-VerifiedFile -Url $AutoEditorUrl -OutFile $aeExe -ExpectedSha256 $AutoEditorSha256

# 4. uiautomator2==3.15.2 inside isolated venv
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "python not found on PATH; cannot create isolated venv for uiautomator2"
}
& python -m venv $VenvDir
Assert-LastExitOk "python -m venv"
$venvPy = Join-Path $VenvDir "Scripts\python.exe"
& $venvPy -m pip install --no-input --upgrade pip
Assert-LastExitOk "pip upgrade"
& $venvPy -m pip install --no-input "uiautomator2==$Uiautomator2Version"
Assert-LastExitOk "pip install uiautomator2"

$emulatorInstalled = $false
$accelCheckOutput = ""

# 5. Optional Android emulator + pinned Temurin JDK 17 (process-only JAVA_HOME)
if ($WithEmulator) {
    New-Item -ItemType Directory -Path $JdkDir -Force | Out-Null
    $jdkZip = Join-Path $DownloadsDir "temurin-jdk-17.zip"
    Get-VerifiedFile -Url $TemurinUrl -OutFile $jdkZip -ExpectedSha256 $TemurinSha256
    Expand-Archive -Path $jdkZip -DestinationPath $JdkDir -Force
    $jdkHome = Get-ChildItem -LiteralPath $JdkDir -Directory | Select-Object -First 1
    if (-not $jdkHome -or -not (Test-Path -LiteralPath (Join-Path $jdkHome.FullName "bin\java.exe"))) {
        throw "Extracted Temurin JDK 17 missing bin\java.exe under $JdkDir"
    }
    $env:JAVA_HOME = $jdkHome.FullName
    $env:Path = (Join-Path $jdkHome.FullName "bin") + ";" + $env:Path

    $cliZip = Join-Path $DownloadsDir "commandlinetools-win-${CmdlineBuild}_latest.zip"
    Get-VerifiedFile -Url $CmdlineUrl -OutFile $cliZip -ExpectedSha256 $CmdlineSha256
    $cliExtract = Join-Path $SdkDir "cmdline-tools-tmp"
    Expand-Archive -Path $cliZip -DestinationPath $cliExtract -Force
    $cliLatest = Join-Path $SdkDir "cmdline-tools\latest"
    New-Item -ItemType Directory -Path (Split-Path $cliLatest -Parent) -Force | Out-Null
    if (Test-Path -LiteralPath $cliLatest) { Remove-Item -LiteralPath $cliLatest -Recurse -Force }
    Move-Item -Path (Join-Path $cliExtract "cmdline-tools") -Destination $cliLatest
    Remove-Item -LiteralPath $cliExtract -Recurse -Force

    $env:ANDROID_HOME = $SdkDir
    $env:ANDROID_SDK_ROOT = $SdkDir
    $env:ANDROID_AVD_HOME = $AvdDir
    [Environment]::SetEnvironmentVariable("ANDROID_HOME", $SdkDir, "User")
    [Environment]::SetEnvironmentVariable("ANDROID_SDK_ROOT", $SdkDir, "User")
    [Environment]::SetEnvironmentVariable("ANDROID_AVD_HOME", $AvdDir, "User")

    $sdkManager = Join-Path $cliLatest "bin\sdkmanager.bat"
    $avdManager = Join-Path $cliLatest "bin\avdmanager.bat"
    # Only reached when -AcceptAndroidLicense was explicitly passed (after CEO card approval)
    ("y`n" * 20) | & $sdkManager --sdk_root=$SdkDir --licenses
    Assert-LastExitOk "sdkmanager --licenses"
    & $sdkManager --sdk_root=$SdkDir "emulator" "platform-tools" $AndroidApiPackage $AndroidImagePackage
    Assert-LastExitOk "sdkmanager install"

    $emulatorExe = Join-Path $SdkDir "emulator\emulator.exe"
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $accelCheckOutput = (& $emulatorExe -accel-check 2>&1 | Out-String).Trim()
    } finally {
        $ErrorActionPreference = $oldEap
    }
    Write-Host "[accel-check] $accelCheckOutput"

    if (-not $SkipAvd) {
        "no" | & $avdManager create avd --force --name $AvdName --package $AndroidImagePackage --path (Join-Path $AvdDir $AvdName)
        Assert-LastExitOk "avdmanager create avd"
    }
    $emulatorInstalled = $true
}

$pathEntries = @(
    (Join-Path $ScrcpyDir "scrcpy-win64-v$ScrcpyVersion"),
    (Join-Path $SdkDir "platform-tools"),
    $ToolsDir,
    (Join-Path $VenvDir "Scripts")
)
if ($emulatorInstalled) {
    $pathEntries += (Join-Path $SdkDir "emulator")
}
$addedPath = Add-UserPathEntries -Entries $pathEntries

# Smoke-check installed binaries before printing [done]
$adbExe    = Join-Path $SdkDir "platform-tools\adb.exe"
$scrcpyExe = Join-Path $ScrcpyDir "scrcpy-win64-v$ScrcpyVersion\scrcpy.exe"
& $adbExe version
Assert-LastExitOk "adb version"
& $scrcpyExe --version
Assert-LastExitOk "scrcpy --version"
& $aeExe --version
Assert-LastExitOk "auto-editor --version"
if ($emulatorInstalled) {
    $emulatorExe = Join-Path $SdkDir "emulator\emulator.exe"
    & $emulatorExe -list-avds
    Assert-LastExitOk "emulator -list-avds"
}

$manifest = @{
    installed_at       = (Get-Date).ToUniversalTime().ToString("o")
    install_root       = $InstallRoot
    scrcpy_version     = $ScrcpyVersion
    scrcpy_sha256      = $ScrcpySha256
    platform_tools_ver = $PlatformToolsVer
    platform_tools_sha = $PlatformToolsSha256
    auto_editor_ver    = $AutoEditorVersion
    auto_editor_sha256 = $AutoEditorSha256
    temurin_version    = if ($emulatorInstalled) { $TemurinVersion } else { $null }
    temurin_sha256     = if ($emulatorInstalled) { $TemurinSha256 } else { $null }
    cmdline_build      = if ($emulatorInstalled) { $CmdlineBuild } else { $null }
    cmdline_sha256     = if ($emulatorInstalled) { $CmdlineSha256 } else { $null }
    uiautomator2_ver   = $Uiautomator2Version
    with_emulator      = $emulatorInstalled
    accel_check        = $accelCheckOutput
    avd_name           = if ($emulatorInstalled -and -not $SkipAvd) { $AvdName } else { $null }
    added_path_entries = $addedPath
    prev_env           = $prevEnv
} | ConvertTo-Json -Depth 4
Set-Content -LiteralPath $ManifestPath -Value $manifest -Encoding UTF8

# Clean up downloaded archives after verification & extraction
Remove-Item -LiteralPath $DownloadsDir -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "[done] Capture Operator toolchain installed under $InstallRoot (manifest: $ManifestPath)"
