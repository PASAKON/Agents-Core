"""Static safety checks for windows/install-capture-tools.ps1 (never executes the script)."""
from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "windows" / "install-capture-tools.ps1"


def test_install_script_uses_official_https_and_pinned_sha256():
    text = SCRIPT.read_text(encoding="utf-8")
    urls = re.findall(r'https?://[^\s"\']+', text)
    assert urls, "expected pinned official download URLs"
    for url in urls:
        assert url.startswith("https://"), f"non-HTTPS URL: {url}"
        assert url.startswith("https://github.com/") or url.startswith("https://dl.google.com/"), (
            f"non-official URL: {url}"
        )

    # Every binary download has a 64-hex SHA-256 pin
    hashes = re.findall(r'Sha256\s*=\s*"([0-9a-f]{64})"', text)
    assert len(hashes) >= 4
    assert "Get-FileHash" in text
    assert "SHA-256 mismatch" in text


def test_install_script_has_undo_disk_guard_and_never_touches_live_mt5():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "[switch]$Undo" in text
    assert "Invoke-Undo" in text
    assert "Remove-UserPathEntries" in text
    assert "$DiskLimitPct        = 90.0" in text
    assert 'uiautomator2==$Uiautomator2Version' in text
    # Must never execute or modify live MT5 / ea-live paths
    assert r"Program Files\MetaTrader 5" not in text
    assert "terminal64" not in text.lower()
    # Check code lines (excluding doc comment) don't touch ea-live
    code_only = re.sub(r"<#.*?#>", "", text, flags=re.DOTALL)
    assert "ea-live" not in code_only.lower()
