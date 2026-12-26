"""Compatibility shim: lib.coo_policy -> lib.cos_policy (O-20261227-0235-6bba)."""
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from lib import cos_policy as _new  # noqa: E402

globals().update({k: v for k, v in _new.__dict__.items() if not k.startswith("__")})
sys.modules[__name__] = _new
