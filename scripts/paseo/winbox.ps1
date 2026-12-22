# Paseo on winbox, for user passg, without admin rights. Keep this file ASCII (PowerShell 5.1).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\paseo\winbox.ps1 plan|install|start|stop|status|uninstall
#
# It runs only through its own on-demand scheduled task "MooniexPaseo" (no trigger: never at
# boot or logon), in the logged-on session, where codex and agy can read their sign-in.
# It never touches terminal64.exe, MoonieX-EA-* tasks or games, and never reboots.
param(
    [Parameter(Position = 0)][string]$Command = "",
    [string]$Sink = "hash",
    [string]$PasswordHash = "",
    [switch]$RotatePassword,
    [switch]$Yes,
    [switch]$KeepHome
)

$ErrorActionPreference = "Stop"
# cmd.exe over ssh keeps single quotes as part of the argument.
$PasswordHash = $PasswordHash.Trim("'")
$TaskName = "MooniexPaseo"
$Kit = $PSScriptRoot
$Repo = (Resolve-Path (Join-Path $Kit "..\..")).Path
$Base = Join-Path $env:LOCALAPPDATA "mooniex-paseo"
$PaseoHome = Join-Path $Base "home"
$Config = Join-Path $PaseoHome "config.json"
$Manifest = Join-Path $Base "manifest.json"
$App = Join-Path $Base "app"
$RunCmd = Join-Path $Base "run.cmd"
$NpmCache = Join-Path $Base "npm-cache"
$Cli = Join-Path $App "node_modules\@getpaseo\cli\bin\paseo"
$CodexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE ".codex" }
$CodexToml = Join-Path $CodexHome "config.toml"

$Pins = @{}
foreach ($line in Get-Content (Join-Path $Kit "versions.conf")) {
    if ($line -match '^([A-Z0-9_]+)=(.*)$') { $Pins[$Matches[1]] = $Matches[2].Trim() }
}
$Port = [int]$Pins.PASEO_PORT
$MaxUsed = [int]$Pins.MAX_USED_PCT

$NodeCommand = Get-Command node.exe -ErrorAction SilentlyContinue
$Node = if ($NodeCommand) { $NodeCommand.Source } else { "" }

function Invoke-Kit {
    & $Node (Join-Path $Kit "kit.mjs") @args
    if ($LASTEXITCODE -ne 0) { throw "kit.mjs $($args[0]) failed" }
}

function Get-TailscaleIp {
    $exe = Get-Command tailscale.exe -ErrorAction SilentlyContinue
    $path = if ($exe) { $exe.Source } else { Join-Path $env:ProgramFiles "Tailscale\tailscale.exe" }
    if (-not (Test-Path $path)) { return "" }
    return [string](& $path ip -4 | Where-Object { $_ -like "100.*" } | Select-Object -First 1)
}

function Test-PortBusy {
    return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Test-Running {
    # Our daemon is the node.exe whose command line holds this kit's own folder.
    $found = Get-CimInstance Win32_Process -Filter "Name='node.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($Base) }
    return [bool]$found
}

function Test-HasPassword {
    return (Test-Path $Config) -and [bool](Select-String -Path $Config -Pattern '"password": "\$2' -Quiet)
}

function Get-Problems {
    $problems = @()
    if (-not $Node) { $problems += "node: node.exe not found" }
    elseif ([version]((& $Node -v).TrimStart("v")) -lt [version]$Pins.NODE_MIN) {
        $problems += "node: older than $($Pins.NODE_MIN)"
    }
    $drive = (Get-Item $env:LOCALAPPDATA).PSDrive
    $freeGb = [math]::Floor($drive.Free / 1GB)
    $diskPct = [math]::Floor(100 * $drive.Used / ($drive.Used + $drive.Free))
    if ($freeGb -lt [int]$Pins.MIN_FREE_GB) { $problems += "disk: $freeGb GB free, need $($Pins.MIN_FREE_GB)" }
    if ($diskPct -ge $MaxUsed) { $problems += "disk: $diskPct% used, the limit is below $MaxUsed%" }
    $os = Get-CimInstance Win32_OperatingSystem
    $ramPct = [math]::Floor(100 * ($os.TotalVisibleMemorySize - $os.FreePhysicalMemory) / $os.TotalVisibleMemorySize)
    if ($ramPct -ge $MaxUsed) { $problems += "ram: $ramPct% used, the limit is below $MaxUsed%" }
    if (-not (Get-TailscaleIp)) { $problems += "tailscale: no 100.x address" }
    if ((Test-Path $Base) -and -not (Test-Path $Manifest) -and (Get-ChildItem $Base -Force)) {
        $problems += "$Base exists and has no manifest from this kit"
    }
    if ($PasswordHash) {
        if ($Sink -ne "hash") { $problems += "password: -PasswordHash goes with -Sink hash" }
        if ($PasswordHash -cnotmatch '^\$2[aby]\$12\$[./A-Za-z0-9]{53}\z') {
            $problems += "password: -PasswordHash is not a bcrypt cost-12 hash"
        }
    }
    $needsPassword = $RotatePassword -or -not (Test-HasPassword)
    if ($needsPassword -and $Sink -eq "hash") {
        if (-not $PasswordHash) {
            $problems += "password: no -PasswordHash. On the Mac run: bash scripts/paseo/mac.sh make-password winbox"
        }
    } elseif ($needsPassword) {
        if ($Sink -ne "infisical") { $problems += "password store: only hash or infisical exist on winbox" }
        if (-not $env:PASEO_INFISICAL_PROJECT) {
            $problems += "password store: set PASEO_INFISICAL_PROJECT (a CEO decision, see README)"
        }
        if (-not (Get-Command python.exe -ErrorAction SilentlyContinue)) { $problems += "password store: python.exe not found" }
    }
    return $problems
}

# install starts nothing, so a busy port only matters to start.
function Show-PortNote {
    if ((Test-PortBusy) -and -not (Test-Running)) {
        Write-Output "NOTE: something already listens on port $Port; start will refuse until it is free."
    }
}

function Show-Plan {
    Write-Output "PLAN for winbox. Nothing is changed."
    Write-Output "Paseo $($Pins.PASEO_VERSION), files under $Base"
    Write-Output "install would:"
    Write-Output "  create $Base with manifest.json, kit.mjs, app\, home\, run.cmd"
    Write-Output "  npm.cmd ci --ignore-scripts in $App, then run the node-pty and esbuild install scripts"
    if ($Sink -eq "hash") {
        Write-Output "  write the hash given with -PasswordHash (an existing password is kept if none is given)"
    } else {
        Write-Output "  generate a random daemon password, store it with sink $Sink, write only its hash (kept if already set)"
    }
    Write-Output "  register scheduled task $TaskName (no trigger, limited rights, below-normal priority)"
    Write-Output "  write $Config with listen $(Get-TailscaleIp):$Port, relay off"
    Write-Output "start would: run the task. stop would: paseo daemon stop. No reboot, no firewall change."
    Show-PortNote
    $problems = @(Get-Problems)
    if ($problems.Count -eq 0) { Write-Output "preflight: OK" }
    else {
        Write-Output "preflight: install would REFUSE now:"
        $problems | ForEach-Object { Write-Output "  - $_" }
    }
}

function Set-DaemonPassword {
    if ($PasswordHash) { Invoke-Kit set-hash $Config $PasswordHash; return }
    if ((Test-HasPassword) -and -not $RotatePassword) { Write-Output "password: already set, kept"; return }
    $expires = (Get-Date).AddDays(365).ToString("yyyy-MM-dd")
    $python = (Get-Command python.exe).Source
    Invoke-Kit set-password $Config $App command "--" $python (Join-Path $Repo "tools\infisical_setup.py") `
        put $env:PASEO_INFISICAL_PROJECT prod PASEO_WINBOX_PASSWORD --stdin `
        --comment "Paseo daemon login on winbox" --meta provider_name=self --meta console_url=n/a `
        --meta scope=paseo-daemon-login --meta "expires=$expires" --meta owner=cto
}

function Install-App {
    $lock = Join-Path $Kit "app\package-lock.json"
    $stampFile = Join-Path $App ".installed"
    $stamp = (Get-FileHash $lock -Algorithm SHA256).Hash
    if ((Test-Path $stampFile) -and ((Get-Content $stampFile) -eq $stamp)) { Write-Output "app: already installed"; return }
    New-Item -ItemType Directory -Force $App | Out-Null
    Copy-Item (Join-Path $Kit "app\package.json"), $lock $App
    $npm = Join-Path (Split-Path $Node) "npm.cmd"
    Push-Location $App
    try {
        & $npm ci --ignore-scripts --omit=dev --no-audit --no-fund --cache $NpmCache
        if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
        Set-Location (Join-Path $App "node_modules\node-pty")
        & $Node scripts\prebuild.js
        if ($LASTEXITCODE -ne 0) { throw "node-pty has no prebuilt binary for this platform" }
        & $Node scripts\post-install.js
        if ($LASTEXITCODE -ne 0) { throw "node-pty post-install failed" }
        Set-Location (Join-Path $App "node_modules\esbuild")
        & $Node install.js
        if ($LASTEXITCODE -ne 0) { throw "esbuild install failed" }
        Set-Location $App
        & $Node -e "require('node-pty')"
        if ($LASTEXITCODE -ne 0) { throw "node-pty does not load" }
    } finally { Pop-Location }
    Set-Content $stampFile $stamp
    if (Test-Path $NpmCache) { Remove-Item $NpmCache -Recurse -Force }
}

function Install-Paseo {
    if ((Test-Path $Manifest) -and (Test-Running)) { Write-Output "Already installed and running; nothing changed."; return }
    $problems = @(Get-Problems)
    if ($problems.Count -gt 0) { throw ("REFUSED:`n  - " + ($problems -join "`n  - ")) }
    Show-PortNote
    $madeBase = -not (Test-Path $Base)
    New-Item -ItemType Directory -Force $Base, $PaseoHome | Out-Null
    Invoke-Kit manifest-init $Manifest winbox $Base
    $made = @($App, $PaseoHome, (Join-Path $Base "kit.mjs"), $RunCmd, $NpmCache)
    if ($madeBase) { $made += $Base }
    Invoke-Kit manifest-add $Manifest @made
    Install-App
    Copy-Item (Join-Path $Kit "kit.mjs") $Base -Force
    Invoke-Kit render (Join-Path $Kit "config.template.json") (Get-TailscaleIp) $Port $Config
    Invoke-Kit codex-snapshot $Manifest $CodexToml
    Set-DaemonPassword
    Invoke-Kit check-config $Config
    $lines = @("@echo off", "rem Written by scripts\paseo\winbox.ps1")
    foreach ($name in "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "ORG_DB_URL", "PASEO_PASSWORD", "PASEO_LISTEN") {
        $lines += "set $name="
    }
    $lines += "`"$Node`" `"$(Join-Path $Base 'kit.mjs')`" check-config `"$Config`" || exit /b 1"
    $lines += "`"$Node`" `"$Cli`" daemon run --home `"$PaseoHome`" >> `"$(Join-Path $PaseoHome 'task.log')`" 2>&1"
    # OEM code page: cmd.exe reads batch files with it.
    Set-Content $RunCmd $lines -Encoding Oem
    $action = New-ScheduledTaskAction -Execute $env:ComSpec -Argument "/d /c `"$RunCmd`""
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -Priority 7 -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Settings $settings -Force | Out-Null
    Write-Output "Installed, not started. Next: winbox.ps1 start"
}

function Start-Paseo {
    if (-not (Test-Path $Manifest)) { throw "not installed; run install first" }
    Invoke-Kit check-config $Config
    if (Test-Running) { Write-Output "already running"; return }
    if (Test-PortBusy) { throw "port $Port is taken" }
    Start-ScheduledTask -TaskName $TaskName
    foreach ($i in 1..60) {
        Start-Sleep -Seconds 1
        if (Test-PortBusy) { Write-Output "started on port $Port"; return }
    }
    throw "task started but port $Port is not listening; see $PaseoHome\task.log (is passg logged on?)"
}

function Stop-Paseo {
    if (-not (Test-Running)) { Write-Output "not running"; return }
    & $Node $Cli daemon stop --home $PaseoHome
    if ($LASTEXITCODE -ne 0) { throw "paseo daemon stop failed" }
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Write-Output "stopped"
}

function Show-Status {
    if (-not (Test-Path $Manifest)) { Write-Output "not installed ($Base)"; return }
    Write-Output "installed: Paseo $($Pins.PASEO_VERSION) in $Base"
    Invoke-Kit check-config $Config
    Write-Output "running: $(Test-Running)  port ${Port} listening: $(Test-PortBusy)"
}

function Uninstall-Paseo {
    if (-not (Test-Path $Manifest)) { Write-Output "nothing installed at $Base"; return }
    if (-not $Yes) {
        Write-Output "uninstall removes what $Manifest lists (including chats in $PaseoHome) and task $TaskName."
        Write-Output "Run again with -Yes (add -KeepHome to keep chats, config and password)."
        return
    }
    Stop-Paseo
    Invoke-Kit codex-clean $Manifest $CodexToml $PaseoHome
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    if ($KeepHome) { Invoke-Kit remove-files $Manifest --keep-home }
    else { Invoke-Kit remove-files $Manifest }
    Write-Output "The password kept elsewhere (Mac Keychain or Infisical) is not deleted from here."
}

switch ($Command) {
    "plan" { Show-Plan }
    "install" { Install-Paseo }
    "start" { Start-Paseo }
    "stop" { Stop-Paseo }
    "status" { Show-Status }
    "uninstall" { Uninstall-Paseo }
    default { Write-Output "usage: winbox.ps1 plan|install|start|stop|status|uninstall [-RotatePassword] [-Yes] [-KeepHome]"; exit 2 }
}
