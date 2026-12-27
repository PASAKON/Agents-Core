<#
.SYNOPSIS
    Restricted MT5 compile/backtest wrapper for project_head-7d219706 on winbox.
.DESCRIPTION
    Card: Q-20261227-0209-58ba (option 1).
    Accepts ONLY two verbs:
      - compile <name.mq5>
      - backtest <name.ini>
    Uses fixed paths C:\Users\passg\ea-v846 and C:\Users\passg\mt5-bt.
    Refuses path traversal, separators, reparse points, .ini credentials,
    running terminal64/metaeditor64 outside mt5-bt, and concurrent runs.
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
$EaRoot     = 'C:\Users\passg\ea-v846'
$Mt5Root    = 'C:\Users\passg\mt5-bt'
$MetaEditor = Join-Path $Mt5Root 'metaeditor64.exe'
$Terminal   = Join-Path $Mt5Root 'terminal64.exe'
$LockFile   = Join-Path $Mt5Root '.ea-backtest.lock'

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

function Assert-CleanIni([string]$IniPath) {
    $lines = Get-Content -LiteralPath $IniPath -ErrorAction Stop
    $section = ''
    $lineNo = 0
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
            if ($section -eq 'common' -and $key -in @('login', 'password', 'server', 'certpassword', 'proxylogin', 'proxypassword')) {
                Fail "ini line $lineNo sets forbidden [Common] key '$key'"
            }
            if ($key -in @('login', 'password', 'server', 'certpassword', 'proxylogin', 'proxypassword')) {
                Fail "ini line $lineNo sets forbidden credential key '$key'"
            }
            if ($val.Contains('..')) {
                Fail "ini line $lineNo contains '..' path traversal"
            }
        }
    }
}

function Assert-NoForeignMt5Process {
    $mt5Prefix = ([System.IO.Path]::GetFullPath($Mt5Root)).TrimEnd('\').ToLowerInvariant() + '\'
    $procs = @(Get-Process -Name 'terminal64', 'metaeditor64' -ErrorAction SilentlyContinue)
    foreach ($p in $procs) {
        $pPath = $null
        try {
            $pPath = $p.Path
        } catch {
            $pPath = $null
        }
        if ([string]::IsNullOrWhiteSpace($pPath)) {
            Fail "running $($p.ProcessName) (PID $($p.Id)) has an unreadable executable path; will not kill it"
        }
        $normP = ([System.IO.Path]::GetFullPath($pPath)).ToLowerInvariant()
        if (-not $normP.StartsWith($mt5Prefix)) {
            Fail "running $($p.ProcessName) (PID $($p.Id)) is outside $Mt5Root ($pPath); will not kill it"
        }
        Fail "another $($p.ProcessName) (PID $($p.Id)) is already active in $Mt5Root; will not kill it"
    }
}

# 1. Validate name and fixed directories.
Assert-SafeName -RawName $Name -ExpectedVerb $Verb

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
    # 3. Refuse any foreign or already-active terminal64/metaeditor64 (never kill it).
    Assert-NoForeignMt5Process

    if ($Verb -eq 'compile') {
        Assert-NoReparsePoint -FullPath $MetaEditor -StopAtRoot $Mt5Root
        if (-not (Test-Path -LiteralPath $MetaEditor -PathType Leaf)) {
            Fail "metaeditor64.exe not found in $Mt5Root"
        }

        $LogPath = [System.IO.Path]::GetFullPath((Join-Path $EaRoot ($Name + '.compile.log')))
        Assert-NoReparsePoint -FullPath $LogPath -StopAtRoot $EaRoot

        $startedProc = Start-Process `
            -FilePath $MetaEditor `
            -ArgumentList @("/compile:`"$TargetPath`"", "/log:`"$LogPath`"", '/portable') `
            -WorkingDirectory $Mt5Root `
            -PassThru

        if (-not $startedProc.WaitForExit($CompileTimeoutMs)) {
            if (-not $startedProc.HasExited) {
                $startedProc.Kill()
            }
            Fail "compile timed out after ${CompileTimeoutMs}ms (stopped only PID $($startedProc.Id) started by this wrapper)"
        }
        Write-Output "compile done: name=$Name exit=$($startedProc.ExitCode) log=$LogPath"
        exit $startedProc.ExitCode
    }

    # Verb == 'backtest'
    Assert-CleanIni -IniPath $TargetPath
    Assert-NoReparsePoint -FullPath $Terminal -StopAtRoot $Mt5Root
    if (-not (Test-Path -LiteralPath $Terminal -PathType Leaf)) {
        Fail "terminal64.exe not found in $Mt5Root"
    }

    $startedProc = Start-Process `
        -FilePath $Terminal `
        -ArgumentList @('/portable', "/config:`"$TargetPath`"") `
        -WorkingDirectory $Mt5Root `
        -PassThru

    if (-not $startedProc.WaitForExit($BacktestTimeoutMs)) {
        if (-not $startedProc.HasExited) {
            $startedProc.Kill()
        }
        Fail "backtest timed out after ${BacktestTimeoutMs}ms (stopped only PID $($startedProc.Id) started by this wrapper)"
    }
    Write-Output "backtest done: name=$Name exit=$($startedProc.ExitCode)"
    exit $startedProc.ExitCode
} finally {
    if ($null -ne $lockStream) {
        $lockStream.Dispose()
    }
}
