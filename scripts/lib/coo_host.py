#!/usr/bin/env python3
"""Compatibility shim: canonical module is scripts/lib/cos_host.py."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_TARGET = Path(__file__).with_name("cos_host.py")
_SPEC = importlib.util.spec_from_file_location("scripts.lib.cos_host", _TARGET)
assert _SPEC and _SPEC.loader
_MOD = sys.modules.get("scripts.lib.cos_host")
if _MOD is None:
    _MOD = importlib.util.module_from_spec(_SPEC)
    sys.modules["scripts.lib.cos_host"] = _MOD
    _SPEC.loader.exec_module(_MOD)

if __name__ == "__main__":
    raise SystemExit(_MOD.main(sys.argv))

sys.modules[__name__] = _MOD
globals().update(_MOD.__dict__)
