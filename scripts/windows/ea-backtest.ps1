<#
.SYNOPSIS
    Restricted MT5 compile/backtest wrapper for project_head-7d219706 on winbox.
.DESCRIPTION
    Card: Q-20261227-0209-58ba (option 1).
    Accepts ONLY two verbs:
      - compile <name.mq5>
      - backtest <name.ini>
    Uses fixed paths C:\Users\passg\ea-v846 and C:\Users\passg\mt5-bt.
    - compile copies <name.mq5> to mt5-bt\MQL5\Experts\V846\, deletes old .ex5,
      refuses #import of any .dll, compiles there with /portable, and succeeds
      ONLY when a new .ex5 exists AND the compile log reports 0 errors
      (never trusts MetaEditor's exit code).
    - backtest refuses AllowDllImport!=0, AllowLiveTrading!=0, Expert outside V846\,
      and any [Common]/credential key; copies <name>.set (if present) to
      mt5-bt\MQL5\Profiles\Tester; copies changed files from Common\Files\v846
      to ea-v846\results after the run.
    - Refuses when terminal64.exe and metatester64.exe versions differ.
    - Refuses when any terminal64, metaeditor64, or metatester64 is already running
      or outside mt5-bt, EXCEPT the live C:\Users\passg\mt5-xm-micro\terminal64.exe
      (CEO Q-20261229-1658-ecac: allowed to run in parallel, never touched or stopped).
      Never kills any process it did not start.
#>
[CmdletBinding(PositionalBinding = $true)]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('compile', 'backtest')]
    [string]$Verb,

    [Parameter(Mandatory = $true, Position = 1)]
    [string]$Name
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Fixed paths - never configurable via arguments or environment.
$EaRoot              = 'C:\Users\passg\ea-v846'
$Mt5Root             = 'C:\Users\passg\mt5-bt'
$LiveXmMicroTerminal = 'C:\Users\passg\mt5-xm-micro\terminal64.exe'
$MinFreeRamGb        = 2.0
$ExpertsV846         = Join-Path $Mt5Root 'MQL5\Experts\V846'
$TesterProfiles = Join-Path $Mt5Root 'MQL5\Profiles\Tester'
$CommonV846     = Join-Path ([Environment]::GetFolderPath('ApplicationData')) 'MetaQuotes\Terminal\Common\Files\v846'
$ResultsDir     = Join-Path $EaRoot 'results'
$MetaEditor     = Join-Path $Mt5Root 'metaeditor64.exe'
$MetaTester     = Join-Path $Mt5Root 'metatester64.exe'
$Terminal       = Join-Path $Mt5Root 'terminal64.exe'
$LockFile       = Join-Path $Mt5Root '.ea-backtest.lock'

$CompileTimeoutMs  = 120000
$BacktestTimeoutMs = 1800000

function Fail([string]$Message) {
    [Console]::Error.WriteLine("Refused: $Message")
    exit 2
}

function Assert-NoReparsePoint([string]$FullPath, [string]$StopAtRoot) {
    $normFull = [System.IO.Path]::GetFullPath($FullPath).TrimEnd('\')
    $normRoot = [System.IO.Path]::GetFullPath($StopAtRoot).TrimEnd('\')

    if (-not $normFull.Equals($normRoot, [System.StringComparison]::OrdinalIgnoreCase) -and
        -not $normFull.StartsWith($normRoot + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
        Fail "resolved path escaped fixed root $normRoot ($normFull)"
    }

    # Walk from the fixed root down to the target and reject any symlink or NTFS junction.
    $current = $normRoot
    if (Test-Path -LiteralPath $current) {
        $rootItem = Get-Item -LiteralPath $current -Force -ErrorAction Stop
        if (($rootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            Fail "fixed root is a reparse point (symlink/junction): $current"
        }
    }

    if ($normFull.Length -gt $normRoot.Length) {
        $rel = $normFull.Substring($normRoot.Length + 1)
        foreach ($segment in $rel.Split('\')) {
            if ([string]::IsNullOrEmpty($segment)) { continue }
            $current = Join-Path $current $segment
            if (Test-Path -LiteralPath $current) {
                $item = Get-Item -LiteralPath $current -Force -ErrorAction Stop
                if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                    Fail "path component is a reparse point (symlink/junction): $current"
                }
            }
        }
    }
}

function Assert-SafeName([string]$RawName, [string]$ExpectedVerb) {
    if ([string]::IsNullOrWhiteSpace($RawName)) {
        Fail 'name is empty'
    }
    if ($RawName.Contains('/') -or $RawName.Contains('\')) {
        Fail "name must not contain path separators: $RawName"
    }
    if ($RawName.Contains('..')) {
        Fail "name must not contain '..': $RawName"
    }
    if ($RawName.Contains(':') -or $RawName.Contains('~')) {
        Fail "name must not contain ADS ':' or 8.3 '~': $RawName"
    }
    if ($RawName.EndsWith('.') -or $RawName.EndsWith(' ')) {
        Fail "name must not end with a dot or space: $RawName"
    }
    if ($RawName -match '(?i)ea-live') {
        Fail "name must not reference ea-live: $RawName"
    }
    if ($RawName -match '(?i)(\.env($|\.)|\.(key|pem|p12)$)') {
        Fail "name must not reference a secret file: $RawName"
    }

    if ($ExpectedVerb -eq 'compile') {
        if ($RawName -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*\.mq5$') {
            Fail "compile requires a plain <name>.mq5 filename: $RawName"
        }
    } else {
        if ($RawName -cnotmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*\.ini$') {
            Fail "backtest requires a plain <name>.ini filename: $RawName"
        }
    }
}

function Assert-NoDllImport([string]$SourcePath) {
    $raw = Get-Content -LiteralPath $SourcePath -Raw -ErrorAction Stop
    if ($raw -match '(?i)#\s*import\s+["''][^"'']*\.dll') {
        Fail "source file contains forbidden #import of a .dll: $SourcePath"
    }
}

function Assert-CleanIni([string]$IniPath) {
    $lines = Get-Content -LiteralPath $IniPath -ErrorAction Stop
    $section = ''
    $lineNo = 0
    $shutdownTerminalVal = $null
    foreach ($line in $lines) {
        $lineNo++
        $trimmed = $line.Trim()
        if ($trimmed.Length -eq 0 -or $trimmed.StartsWith(';') -or $trimmed.StartsWith('#')) {
            continue
        }
        if ($trimmed -match '^\[([^\]]+)\]$') {
            $section = $Matches[1].Trim().ToLowerInvariant()
            continue
        }
        if ($trimmed -match '(?i)program files(?:\s*\(x86\))?[\\/]metatrader 5') {
            Fail "ini line $lineNo references Program Files MetaTrader 5"
        }
        if ($trimmed -match '(?i)ea-live') {
            Fail "ini line $lineNo references ea-live"
        }
        if ($trimmed -match '(?i)(\.env($|\.)|\.(key|pem|p12)\b)') {
            Fail "ini line $lineNo references a secret file"
        }
        if ($trimmed -match '^([^=]+?)\s*=\s*(.*)$') {
            $key = $Matches[1].Trim().ToLowerInvariant()
            $val = $Matches[2].Trim()
            if ($key -in @('login', 'password', 'server', 'certpassword', 'proxylogin', 'proxypassword')) {
                Fail "ini line $lineNo sets forbidden credential key '$key'"
            }
            if ($key -eq 'allowdllimport' -and $val -ne '0') {
                Fail "ini line $lineNo sets AllowDllImport=$val (must be 0)"
            }
            if ($key -eq 'allowlivetrading' -and $val -ne '0') {
                Fail "ini line $lineNo sets AllowLiveTrading=$val (must be 0)"
            }
            if ($key -eq 'shutdownterminal') {
                $shutdownTerminalVal = $val
                if ($val -ne '1') {
                    Fail "ini line $lineNo sets ShutdownTerminal=$val (must be 1)"
                }
            }
            if ($key -eq 'useremote' -and $val -ne '0') {
                Fail "ini line $lineNo sets UseRemote=$val (must be 0)"
            }
            if ($key -eq 'usecloud' -and $val -ne '0') {
                Fail "ini line $lineNo sets UseCloud=$val (must be 0)"
            }
            if ($key -eq 'expert') {
                if ($val.Contains('..') -or $val.Contains('/') -or $val.Contains(':') -or $val.Contains('~')) {
                    Fail "ini line $lineNo has unsafe Expert path: $val"
                }
                if ($val -notmatch '(?i)^V846\\[A-Za-z0-9][A-Za-z0-9_.-]*(\.ex5)?$') {
                    Fail "ini line $lineNo Expert must be directly under V846\\: $val"
                }
            }
            if ($val.Contains('..')) {
                Fail "ini line $lineNo contains '..' path traversal"
            }
        }
    }
    if ($shutdownTerminalVal -ne '1') {
        Fail "ini must set ShutdownTerminal=1 so mt5-bt exits automatically after backtest"
    }
}

function Assert-Mt5BinaryVersionsMatch {
    Assert-NoReparsePoint -FullPath $Terminal -StopAtRoot $Mt5Root
    Assert-NoReparsePoint -FullPath $MetaTester -StopAtRoot $Mt5Root
    if (-not (Test-Path -LiteralPath $Terminal -PathType Leaf)) {
        Fail "terminal64.exe not found in $Mt5Root"
    }
    if (-not (Test-Path -LiteralPath $MetaTester -PathType Leaf)) {
        Fail "metatester64.exe not found in $Mt5Root"
    }
    $termVer = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($Terminal).FileVersion
    $testVer = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($MetaTester).FileVersion
    if ([string]::IsNullOrWhiteSpace($termVer) -or [string]::IsNullOrWhiteSpace($testVer)) {
        Fail "could not read FileVersion from terminal64.exe or metatester64.exe"
    }
    if ($termVer.Trim() -ne $testVer.Trim()) {
        Fail "version mismatch between terminal64.exe ($($termVer.Trim())) and metatester64.exe ($($testVer.Trim()))"
    }
}

function Assert-FreeRamForRun([double]$MinGb = $MinFreeRamGb) {
    $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
    if ($null -eq $os -or $null -eq $os.FreePhysicalMemory) {
        Fail 'could not read FreePhysicalMemory before launching MT5'
    }
    $freeGb = [double]$os.FreePhysicalMemory / 1MB
    if ($freeGb -lt $MinGb) {
        Fail ("free RAM {0:N2} GB is below required {1:N2} GB to run alongside live mt5-xm-micro" -f $freeGb, $MinGb)
    }
}

function Set-LowImpactPriority([System.Diagnostics.Process]$Proc, [bool]$LimitAffinity) {
    try {
        $Proc.PriorityClass = [System.Diagnostics.ProcessPriorityClass]::BelowNormal
    } catch {
        # Best-effort only: process may have exited already.
    }
    if ($LimitAffinity) {
        try {
            # Cap backtest terminal to 2 logical cores (mask 0x3) to protect live mt5-xm-micro and gaming.
            $Proc.ProcessorAffinity = [IntPtr]3
        } catch {
            # Best-effort only: process may have exited or host may expose fewer than 2 cores.
        }
    }
}

function Assert-NoForeignMt5Process {
    $mt5Prefix = ([System.IO.Path]::GetFullPath($Mt5Root)).TrimEnd('\').ToLowerInvariant() + '\'
    $normLive = ([System.IO.Path]::GetFullPath($LiveXmMicroTerminal)).ToLowerInvariant()
    $procs = @(Get-Process -Name 'terminal64', 'metaeditor64', 'metatester64' -ErrorAction SilentlyContinue)
    foreach ($p in $procs) {
        $pPath = $null
        try {
            $pPath = $p.Path
        } catch {
            $pPath = $null
        }
        if ([string]::IsNullOrWhiteSpace($pPath)) {
            try {
                $pPath = (Get-CimInstance Win32_Process -Filter "ProcessId=$($p.Id)" -ErrorAction SilentlyContinue).ExecutablePath
            } catch {
                $pPath = $null
            }
        }
        if ([string]::IsNullOrWhiteSpace($pPath)) {
            Fail "running $($p.ProcessName) (PID $($p.Id)) has an unreadable executable path; will not kill it"
        }
        $normP = ([System.IO.Path]::GetFullPath($pPath)).ToLowerInvariant()
        # CEO Q-20261229-1658-ecac: allow ONLY live mt5-xm-micro terminal64.exe in parallel; never touch or signal it.
        if ($p.ProcessName -ieq 'terminal64' -and $normP.Equals($normLive, [System.StringComparison]::OrdinalIgnoreCase)) {
            continue
        }
        if (-not $normP.StartsWith($mt5Prefix)) {
            Fail "running $($p.ProcessName) (PID $($p.Id)) is outside $Mt5Root ($pPath); will not kill it"
        }
        Fail "another $($p.ProcessName) (PID $($p.Id)) is already active in $Mt5Root; will not kill it"
    }
}

function Snapshot-CommonFiles([string]$Dir) {
    $snap = @{}
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) {
        return $snap
    }
    Assert-NoReparsePoint -FullPath $Dir -StopAtRoot $Dir
    foreach ($f in Get-ChildItem -LiteralPath $Dir -File -Recurse -ErrorAction Stop) {
        if (($f.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
        $snap[$f.FullName.ToLowerInvariant()] = "$($f.LastWriteTimeUtc.Ticks)|$($f.Length)"
    }
    return $snap
}

function Copy-ChangedResults([string]$CommonDir, [string]$OutDir, [hashtable]$Before) {
    if (-not (Test-Path -LiteralPath $CommonDir -PathType Container)) {
        return 0
    }
    Assert-NoReparsePoint -FullPath $CommonDir -StopAtRoot $CommonDir
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    Assert-NoReparsePoint -FullPath $OutDir -StopAtRoot $EaRoot

    $prefix = ([System.IO.Path]::GetFullPath($CommonDir)).TrimEnd('\') + '\'
    $copied = 0
    foreach ($f in Get-ChildItem -LiteralPath $CommonDir -File -Recurse -ErrorAction Stop) {
        if (($f.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
        $full = [System.IO.Path]::GetFullPath($f.FullName)
        if (-not $full.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
        $key = $full.ToLowerInvariant()
        $sig = "$($f.LastWriteTimeUtc.Ticks)|$($f.Length)"
        if ($Before.ContainsKey($key) -and $Before[$key] -eq $sig) { continue }
        $rel = $full.Substring($prefix.Length)
        if ($rel.Contains('..') -or $rel -match '(?i)(\.env($|\.)|\.(key|pem|p12)$|ea-live)') { continue }
        $dest = [System.IO.Path]::GetFullPath((Join-Path $OutDir $rel))
        Assert-NoReparsePoint -FullPath $dest -StopAtRoot $EaRoot
        $destParent = Split-Path -Path $dest -Parent
        New-Item -ItemType Directory -Force -Path $destParent | Out-Null
        Assert-NoReparsePoint -FullPath $destParent -StopAtRoot $EaRoot
        Copy-Item -LiteralPath $full -Destination $dest -Force
        $copied++
    }
    return $copied
}

# 1. Validate name and fixed directories.
Assert-SafeName -RawName $Name -ExpectedVerb $Verb
$BaseName = [System.IO.Path]::GetFileNameWithoutExtension($Name)

if (-not (Test-Path -LiteralPath $EaRoot -PathType Container)) {
    Fail "fixed EA root does not exist: $EaRoot"
}
if (-not (Test-Path -LiteralPath $Mt5Root -PathType Container)) {
    Fail "fixed MT5 root does not exist: $Mt5Root"
}

$TargetPath = [System.IO.Path]::GetFullPath((Join-Path $EaRoot $Name))
Assert-NoReparsePoint -FullPath $TargetPath -StopAtRoot $EaRoot

if (-not (Test-Path -LiteralPath $TargetPath -PathType Leaf)) {
    Fail "target file does not exist: $TargetPath"
}

# 2. Acquire exclusive single-run lock inside fixed MT5 root.
Assert-NoReparsePoint -FullPath $LockFile -StopAtRoot $Mt5Root
$lockStream = $null
try {
    $lockStream = [System.IO.File]::Open(
        $LockFile,
        [System.IO.FileMode]::OpenOrCreate,
        [System.IO.FileAccess]::ReadWrite,
        [System.IO.FileShare]::None
    )
} catch [System.IO.IOException] {
    Fail 'another ea-backtest run is already active'
}

$startedProc = $null
try {
    # 3. Refuse any foreign or already-active terminal64/metaeditor64/metatester64 (never kill it).
    Assert-NoForeignMt5Process

    if ($Verb -eq 'compile') {
        Assert-NoDllImport -SourcePath $TargetPath
        Assert-NoReparsePoint -FullPath $MetaEditor -StopAtRoot $Mt5Root
        if (-not (Test-Path -LiteralPath $MetaEditor -PathType Leaf)) {
            Fail "metaeditor64.exe not found in $Mt5Root"
        }
        Assert-FreeRamForRun -MinGb $MinFreeRamGb

        New-Item -ItemType Directory -Force -Path $ExpertsV846 | Out-Null
        Assert-NoReparsePoint -FullPath $ExpertsV846 -StopAtRoot $Mt5Root

        $DestMq5 = [System.IO.Path]::GetFullPath((Join-Path $ExpertsV846 $Name))
        $DestEx5 = [System.IO.Path]::GetFullPath((Join-Path $ExpertsV846 ($BaseName + '.ex5')))
        $LogPath = [System.IO.Path]::GetFullPath((Join-Path $EaRoot ($BaseName + '.compile.log')))
        Assert-NoReparsePoint -FullPath $DestMq5 -StopAtRoot $Mt5Root
        Assert-NoReparsePoint -FullPath $DestEx5 -StopAtRoot $Mt5Root
        Assert-NoReparsePoint -FullPath $LogPath -StopAtRoot $EaRoot

        Copy-Item -LiteralPath $TargetPath -Destination $DestMq5 -Force
        if (Test-Path -LiteralPath $DestEx5) {
            Remove-Item -LiteralPath $DestEx5 -Force
        }
        if (Test-Path -LiteralPath $LogPath) {
            Remove-Item -LiteralPath $LogPath -Force
        }

        $startedProc = Start-Process `
            -FilePath $MetaEditor `
            -ArgumentList @('/portable', "/compile:`"$DestMq5`"", "/log:`"$LogPath`"") `
            -WorkingDirectory $Mt5Root `
            -PassThru
        Set-LowImpactPriority -Proc $startedProc -LimitAffinity $false

        if (-not $startedProc.WaitForExit($CompileTimeoutMs)) {
            if (-not $startedProc.HasExited) {
                $startedProc.Kill()
            }
            Fail "compile timed out after ${CompileTimeoutMs}ms (stopped only PID $($startedProc.Id) started by this wrapper)"
        }

        # Do NOT trust MetaEditor's exit code: require a brand-new .ex5 AND '0 errors' in the log.
        if (-not (Test-Path -LiteralPath $LogPath -PathType Leaf)) {
            Fail "compile log not written: $LogPath"
        }
        $logText = Get-Content -LiteralPath $LogPath -Raw -ErrorAction Stop
        $hasZeroErrors = ($logText -match '(?i)\b0\s+errors\b') -and ($logText -notmatch '(?i)\b[1-9]\d*\s+errors\b')
        if (-not (Test-Path -LiteralPath $DestEx5 -PathType Leaf)) {
            Get-Content -LiteralPath $LogPath | Select-String 'error' | Select-Object -First 10 | ForEach-Object { [Console]::Error.WriteLine($_) }
            Fail "compile failed: no .ex5 produced at $DestEx5"
        }
        Assert-NoReparsePoint -FullPath $DestEx5 -StopAtRoot $Mt5Root
        if (-not $hasZeroErrors) {
            Get-Content -LiteralPath $LogPath | Select-String 'error' | Select-Object -First 10 | ForEach-Object { [Console]::Error.WriteLine($_) }
            Fail "compile failed: log did not report 0 errors ($LogPath)"
        }
        Write-Output "compile ok: name=$Name ex5=$DestEx5 log=$LogPath"
        exit 0
    }

    # Verb == 'backtest'
    Assert-CleanIni -IniPath $TargetPath
    Assert-Mt5BinaryVersionsMatch
    Assert-FreeRamForRun -MinGb $MinFreeRamGb

    New-Item -ItemType Directory -Force -Path $TesterProfiles | Out-Null
    Assert-NoReparsePoint -FullPath $TesterProfiles -StopAtRoot $Mt5Root

    $SrcSet = [System.IO.Path]::GetFullPath((Join-Path $EaRoot ($BaseName + '.set')))
    if (Test-Path -LiteralPath $SrcSet -PathType Leaf) {
        Assert-NoReparsePoint -FullPath $SrcSet -StopAtRoot $EaRoot
        $DestSet = [System.IO.Path]::GetFullPath((Join-Path $TesterProfiles ($BaseName + '.set')))
        Assert-NoReparsePoint -FullPath $DestSet -StopAtRoot $Mt5Root
        Copy-Item -LiteralPath $SrcSet -Destination $DestSet -Force
    }

    $beforeSnap = Snapshot-CommonFiles -Dir $CommonV846

    $startedProc = Start-Process `
        -FilePath $Terminal `
        -ArgumentList @('/portable', "/config:`"$TargetPath`"") `
        -WorkingDirectory $Mt5Root `
        -PassThru
    Set-LowImpactPriority -Proc $startedProc -LimitAffinity $true

    if (-not $startedProc.WaitForExit($BacktestTimeoutMs)) {
        if (-not $startedProc.HasExited) {
            $startedProc.Kill()
        }
        Fail "backtest timed out after ${BacktestTimeoutMs}ms (stopped only PID $($startedProc.Id) started by this wrapper)"
    }

    $copiedResults = Copy-ChangedResults -CommonDir $CommonV846 -OutDir $ResultsDir -Before $beforeSnap
    Write-Output "backtest done: name=$Name exit=$($startedProc.ExitCode) results_copied=$copiedResults results_dir=$ResultsDir"
    exit $startedProc.ExitCode
} finally {
    if ($null -ne $lockStream) {
        $lockStream.Dispose()
    }
}
