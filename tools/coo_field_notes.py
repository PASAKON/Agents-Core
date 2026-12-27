#!/usr/bin/env python3
"""Compatibility shim: tools.coo_field_notes -> tools.cos_field_notes (O-20261227-0235-6bba)."""
import runpy
import sys
from pathlib import Path

_NEW = Path(__file__).with_name("cos_field_notes.py")
_ROOT = str(_NEW.resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

if __name__ == "__main__":
    runpy.run_path(str(_NEW), run_name="__main__")
else:
    from tools import cos_field_notes as _new  # noqa: E402

    globals().update({k: v for k, v in _new.__dict__.items() if not k.startswith("__")})
    sys.modules[__name__] = _new
