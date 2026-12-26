"""Compatibility shim: canonical module is scripts/paseo/cos-gate-check.py."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_TARGET = Path(__file__).with_name("cos-gate-check.py")
_SPEC = importlib.util.spec_from_file_location("cos_gate_check", _TARGET)
assert _SPEC and _SPEC.loader
_MOD = sys.modules.get("cos_gate_check")
if _MOD is None:
    _MOD = importlib.util.module_from_spec(_SPEC)
    sys.modules["cos_gate_check"] = _MOD
    _SPEC.loader.exec_module(_MOD)

if __name__ == "__main__":
    try:
        why = _MOD.problem(Path(sys.argv[1]), sys.argv[2])
    except Exception as e:  # noqa: BLE001 -- anything unexpected is a gate that is not confirmed
        why = f"{type(e).__name__}: {e}"
    if why:
        sys.exit(f"coo-gate-check: {why}")
    raise SystemExit(0)

sys.modules[__name__] = _MOD
globals().update(_MOD.__dict__)
