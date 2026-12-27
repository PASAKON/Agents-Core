"""Static safety checks for windows/install-capture-tools.ps1 (never executes the script)."""
from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "windows" / "install-capture-tools.ps1"


def test_install_script_uses_official_https_and_pinned_versions_and_sha256():
    text = SCRIPT.read_text(encoding="utf-8")
    urls = re.findall(r'https?://[^\s"\']+', text)
    assert urls, "expected pinned official download URLs"
    for url in urls:
        assert url.startswith("https://"), f"non-HTTPS URL: {url}"
        assert url.startswith("https://github.com/") or url.startswith("https://dl.google.com/"), (
            f"non-official URL: {url}"
        )
        assert "/releases/latest/" not in url, f"unpinned latest release URL: {url}"

    # scrcpy, platform-tools, auto-editor, Temurin JDK 17, cmdline-tools
    hashes = re.findall(r'Sha256\s*=\s*"([0-9a-f]{64})"', text)
    assert len(hashes) >= 5
    assert "Get-FileHash" in text
    assert "SHA-256 mismatch" in text
    assert "releases/download/31.13.0/auto-editor-windows-x86_64.exe" in text
    assert "temurin17-binaries" in text


def test_install_script_undo_and_install_root_are_hardened():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "$InstallRoot" in text
    # Must NOT accept InstallRoot as a caller parameter
    param_block = re.search(r"param\((.*?)\)", text, flags=re.DOTALL)
    assert param_block is not None
    assert "InstallRoot" not in param_block.group(1)
    assert 'C:\\mooniex\\capture-tools' in text
    assert "ReparsePoint" in text
    assert ".capture-tools-marker" in text
    assert "missing marker file" in text
    assert "prev_env" in text
    assert "Restored user env" in text


def test_install_script_checks_exit_codes_license_and_emulator_switches():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "[switch]$WithEmulator" in text
    assert "[switch]$AcceptAndroidLicense" in text
    assert "Assert-LastExitOk" in text
    assert "$LASTEXITCODE -ne 0" in text
    for check in (
        'Assert-LastExitOk "python -m venv"',
        'Assert-LastExitOk "pip upgrade"',
        'Assert-LastExitOk "pip install uiautomator2"',
        'Assert-LastExitOk "sdkmanager --licenses"',
        'Assert-LastExitOk "sdkmanager install"',
        'Assert-LastExitOk "avdmanager create avd"',
        'Assert-LastExitOk "adb version"',
        'Assert-LastExitOk "scrcpy --version"',
        'Assert-LastExitOk "auto-editor --version"',
        'Assert-LastExitOk "emulator -list-avds"',
    ):
        assert check in text
    assert "-accel-check" in text
    # Must never set JAVA_HOME at User or Machine scope
    assert 'SetEnvironmentVariable("JAVA_HOME"' not in text
    assert "$DiskLimitPct        = 90.0" in text
    assert 'uiautomator2==$Uiautomator2Version' in text


def test_install_script_never_touches_live_mt5():
    text = SCRIPT.read_text(encoding="utf-8")
    assert r"Program Files\MetaTrader 5" not in text
    assert "terminal64" not in text.lower()
    code_only = re.sub(r"<#.*?#>", "", text, flags=re.DOTALL)
    assert "ea-live" not in code_only.lower()
