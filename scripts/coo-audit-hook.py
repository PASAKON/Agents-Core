#!/usr/bin/env python3
"""Compatibility shim: canonical module is scripts/cos-audit-hook.py."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

_TARGET = Path(__file__).with_name("cos-audit-hook.py")
_SPEC = importlib.util.spec_from_file_location("cos_audit_hook", _TARGET)
assert _SPEC and _SPEC.loader
_MOD = sys.modules.get("cos_audit_hook")
if _MOD is None:
    _MOD = importlib.util.module_from_spec(_SPEC)
    sys.modules["cos_audit_hook"] = _MOD
    _SPEC.loader.exec_module(_MOD)

if __name__ == "__main__":
    os._exit(_MOD.main())

sys.modules[__name__] = _MOD
globals().update(_MOD.__dict__)
