# Paseo on winbox, for user passg. Keep this file ASCII (PowerShell 5.1).
# Paseo itself runs with limited rights. install and uninstall need an admin token (ssh has one)
# for one Windows Firewall rule of our own, $LockName: only the CEO's iPhones reach the port.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\paseo\winbox.ps1 plan|install|start|stop|status|uninstall
#
# It runs only through its own scheduled task "MooniexPaseo", in the logged-on session, where
# codex and agy can read their sign-in. "start" gives the task a logon trigger, so Paseo comes
# back after a reboot; "stop" takes it away.
# It never touches terminal64.exe, MoonieX-EA-* tasks or games, and never reboots.
param(
    [Parameter(Position = 0)][string]$Command = "",
    [string]$PasswordHash = "",
    [switch]$Yes,
    [switch]$KeepHome
)

$ErrorActionPreference = "Stop"
# cmd.exe over ssh keeps single quotes as part of the argument.
$PasswordHash = $PasswordHash.Trim("'")
$TaskName = "MooniexPaseo"
$LockName = "MooniexPaseoPortLock"
$PhoneCount = 2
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

function ConvertTo-Number([string]$Ip) {
    $bytes = ([ipaddress]$Ip).GetAddressBytes(); [Array]::Reverse($bytes)
    return [uint64][BitConverter]::ToUInt32($bytes, 0)
}

function ConvertTo-Ip([uint64]$Number) {
    $bytes = [BitConverter]::GetBytes([uint32]$Number); [Array]::Reverse($bytes)
    return ([ipaddress]$bytes).ToString()
}

# Every IPv4 range except the iPhones of this tailnet user. A block rule beats every allow rule
# (node.exe and Tailscale are allowed from anywhere here), so the rule lists who may NOT connect.
# The daemon listens on IPv4 only. No address is printed or stored outside the rule.
function Get-BlockedRanges {
    $exe = Join-Path $env:ProgramFiles "Tailscale\tailscale.exe"
    if (-not (Test-Path $exe)) { throw "port lock: tailscale.exe not found" }
    $net = (& $exe status --json | Out-String) | ConvertFrom-Json
    $phones = @($net.Peer.PSObject.Properties.Value |
        Where-Object { $_.OS -eq "iOS" -and $_.UserID -eq $net.Self.UserID } |
        ForEach-Object { $_.TailscaleIPs | Where-Object { $_ -match '^100\.\d+\.\d+\.\d+$' } })
    if ($phones.Count -ne $PhoneCount) { throw "port lock: expected $PhoneCount iPhones on the tailnet, found $($phones.Count)" }
    [uint64]$from = 0
    foreach ($phone in ($phones | ForEach-Object { ConvertTo-Number $_ } | Sort-Object)) {
        if ($phone -gt $from) { "$(ConvertTo-Ip $from)-$(ConvertTo-Ip ($phone - 1))" }
        $from = $phone + 1
    }
    "$(ConvertTo-Ip $from)-255.255.255.255"
}

function Test-Admin {
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    return $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# Reads the rule back: ours, on, and exactly the ranges wanted now.
function Test-PortLock {
    $rule = Get-NetFirewallRule -Name $LockName -ErrorAction SilentlyContinue
    if (-not $rule) { return $false }
    $filter = $rule | Get-NetFirewallPortFilter
    $have = @(($rule | Get-NetFirewallAddressFilter).RemoteAddress | Sort-Object) -join ","
    $want = @(Get-BlockedRanges | Sort-Object) -join ","
    return "$($rule.Enabled)" -eq "True" -and "$($rule.Action)" -eq "Block" -and "$($rule.Direction)" -eq "Inbound" -and
        "$($rule.Profile)" -eq "Any" -and $filter.Protocol -eq "TCP" -and "$($filter.LocalPort)" -eq "$Port" -and $have -eq $want
}

function Set-PortLock {
    if (Test-PortLock) { Write-Output "port lock: already on"; return }
    $ranges = @(Get-BlockedRanges)
    Get-NetFirewallRule -Name $LockName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -Name $LockName -DisplayName "MoonieX Paseo: port $Port only for the CEO's phones" -Direction Inbound `
        -Action Block -Protocol TCP -LocalPort $Port -RemoteAddress $ranges -Profile Any | Out-Null
    if (-not (Test-PortLock)) { throw "port lock: the rule read back is not the one wanted" }
    Write-Output "port lock: on, $PhoneCount phones may connect"
}

function Test-PortBusy {
    return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Test-Running {
    # Our daemon is the node.exe whose command line holds this kit's app folder (not kit.mjs helpers).
    $found = Get-CimInstance Win32_Process -Filter "Name='node.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($App) }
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
    if (-not (Test-Admin)) { $problems += "port lock: needs an admin token to add the firewall rule" }
    try { Get-BlockedRanges | Out-Null } catch { $problems += "$_" }
    if ((Test-Path $Base) -and -not (Test-Path $Manifest) -and (Get-ChildItem $Base -Force)) {
        $problems += "$Base exists and has no manifest from this kit"
    }
    if ($PasswordHash) {
        if ($PasswordHash -cnotmatch '^\$2[aby]\$12\$[./A-Za-z0-9]{53}\z') {
            $problems += "password: -PasswordHash is not a bcrypt cost-12 hash"
        }
    } elseif (-not (Test-HasPassword)) {
        $problems += "password: no -PasswordHash. On Contabo (Run card): contabo.sh make-passwords winbox"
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
    Write-Output "  write the hash given with -PasswordHash (an existing password is kept if none is given)"
    Write-Output "  register scheduled task $TaskName (limited rights, normal priority; start adds a logon trigger)"
    Write-Output "  add firewall rule ${LockName}: block TCP $Port in from every address except the CEO's $PhoneCount iPhones"
    Write-Output "  write $Config with listen $(Get-TailscaleIp):$Port, relay off"
    Write-Output "start would: run the task now and at logon. stop would: remove the logon trigger, stop. No reboot."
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
    Write-Output "password: already set, kept"
}

# The task with or without its logon trigger. Registering again replaces it; no admin rights.
# Priority 5, not the default 7: 7 also means low disk priority, and the task could not start its first program
# for 15 minutes while a Defender scan kept the disk busy (winbox, 2026-12-23).
function Register-PaseoTask {
    param([switch]$AtLogon)
    # Over ssh USERDOMAIN is the workgroup, which is no account; the identity always resolves.
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $task = @{
        TaskName  = $TaskName
        Action    = New-ScheduledTaskAction -Execute $env:ComSpec -Argument "/d /c `"$RunCmd`""
        Principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        Settings  = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -Priority 5 `
            -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    }
    if ($AtLogon) {
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $trigger.Delay = "PT1M"
        $task.Trigger = $trigger
    }
    Register-ScheduledTask @task -Force | Out-Null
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
    if ((Test-Path $Manifest) -and (Test-Running)) { Write-Output "Already installed and running; nothing changed. Stop it first to reinstall or rotate the password."; return }
    $problems = @(Get-Problems)
    if ($problems.Count -gt 0) { throw ("REFUSED:`n  - " + ($problems -join "`n  - ")) }
    Show-PortNote
    Set-PortLock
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
    $kitJs = Join-Path $Base "kit.mjs"
    $log = Join-Path $PaseoHome "task.log"
    $lines += "`"$Node`" `"$kitJs`" check-config `"$Config`" || exit /b 1"
    # Task Scheduler does not restart an action that only exits non-zero, so the retry is here.
    $lines += "set MOONIEX_TRIES=0"
    $lines += ":retry"
    $lines += "`"$Node`" `"$kitJs`" wait-address `"$Config`" 300 >> `"$log`" 2>&1 || goto again"
    $lines += "`"$Node`" `"$Cli`" daemon run --home `"$PaseoHome`" >> `"$log`" 2>&1"
    $lines += "if `"%errorlevel%`"==`"0`" exit /b 0"
    $lines += ":again"
    $lines += "set /a MOONIEX_TRIES+=1"
    $lines += "if %MOONIEX_TRIES% geq 10 exit /b 1"
    $lines += "ping -n 61 127.0.0.1 >nul"
    $lines += "goto retry"
    # OEM code page: cmd.exe reads batch files with it.
    Set-Content $RunCmd $lines -Encoding Oem
    Register-PaseoTask
    Write-Output "Installed, not started. Next: winbox.ps1 start"
}

function Start-Paseo {
    if (-not (Test-Path $Manifest)) { throw "not installed; run install first" }
    Invoke-Kit check-config $Config
    if (-not (Test-PortLock)) { throw "the port lock is missing or wrong; stop, then run install again" }
    if (Test-Running) { Register-PaseoTask -AtLogon; Write-Output "already running"; return }
    if (Test-PortBusy) { throw "port $Port is taken" }
    Register-PaseoTask -AtLogon
    Start-ScheduledTask -TaskName $TaskName
    foreach ($i in 1..240) {
        Start-Sleep -Seconds 1
        if (Test-PortBusy) { Write-Output "started on port $Port; it will start again at logon"; return }
    }
    throw "task started but port $Port is not listening yet; see $PaseoHome\task.log (is passg logged on?)"
}

function Stop-Paseo {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    # First the trigger, so nothing brings Paseo back.
    if ($task) { Register-PaseoTask }
    $code = 0
    if (Test-Running) {
        & $Node $Cli daemon stop --home $PaseoHome
        $code = $LASTEXITCODE
    }
    # Also ends a run.cmd that is still waiting for Tailscale or for a retry.
    if ($task) { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "paseo daemon stop failed" }
    foreach ($i in 1..30) { if (-not (Test-Running)) { break }; Start-Sleep -Seconds 1 }
    if (Test-Running) { throw "Paseo is still shutting down after 30 s; see status" }
    Write-Output "stopped"
}

function Show-Status {
    if (-not (Test-Path $Manifest)) { Write-Output "not installed ($Base)"; return }
    Write-Output "installed: Paseo $($Pins.PASEO_VERSION) in $Base"
    Invoke-Kit check-config $Config
    Write-Output "running: $(Test-Running)  port ${Port} listening: $(Test-PortBusy)  port lock: $(Test-PortLock)"
}

function Uninstall-Paseo {
    if (-not (Test-Path $Manifest)) { Write-Output "nothing installed at $Base"; return }
    if (-not $Yes) {
        Write-Output "uninstall removes what $Manifest lists (including chats in $PaseoHome) task $TaskName and firewall rule $LockName."
        Write-Output "Run again with -Yes (add -KeepHome to keep chats, config and password)."
        return
    }
    if (-not (Test-Admin)) { throw "uninstall needs an admin token to remove the firewall rule; nothing removed" }
    Stop-Paseo
    Get-NetFirewallRule -Name $LockName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Invoke-Kit codex-clean $Manifest $CodexToml $PaseoHome
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    if ($KeepHome) { Invoke-Kit remove-files $Manifest --keep-home }
    else { Invoke-Kit remove-files $Manifest }
    Write-Output "The password kept in Infisical is not deleted from here."
}

switch ($Command) {
    "plan" { Show-Plan }
    "install" { Install-Paseo }
    "start" { Start-Paseo }
    "stop" { Stop-Paseo }
    "status" { Show-Status }
    "uninstall" { Uninstall-Paseo }
    default { Write-Output "usage: winbox.ps1 plan|install|start|stop|status|uninstall [-PasswordHash '<hash>'] [-Yes] [-KeepHome]"; exit 2 }
}
