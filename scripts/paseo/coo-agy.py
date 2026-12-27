#!/usr/bin/env python3
"""Compatibility shim: canonical module is scripts/paseo/cos-agy.py."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_TARGET = Path(__file__).with_name("cos-agy.py")
_SPEC = importlib.util.spec_from_file_location("cos_agy", _TARGET)
assert _SPEC and _SPEC.loader
_MOD = sys.modules.get("cos_agy")
if _MOD is None:
    _MOD = importlib.util.module_from_spec(_SPEC)
    sys.modules["cos_agy"] = _MOD
    _SPEC.loader.exec_module(_MOD)

if __name__ == "__main__":
    raise SystemExit(_MOD.main(sys.argv[1:]))

sys.modules[__name__] = _MOD
globals().update(_MOD.__dict__)
