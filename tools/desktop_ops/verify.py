"""Prove every action landed before the ledger says done.

Two forms of proof (CTO_Knowledge_Winbox_DesktopGUI rules 1 and 8, LineAutomation
pixel_verify.py):
  * `prove()`: poll a read-back (DOM text, a state flag) until it is true or time runs out.
    Browser work uses this: "our reply text is now under that comment", "the heart is on".
  * `changed_pixels()`: count sampled pixels that changed in a region between two screenshots.
    Desktop-app work uses this (Pillow, imported lazily so the browser path needs no image lib).

A return code from click/type/SendKeys is never proof.
"""
from __future__ import annotations

import time
from typing import Any, Callable


class VerifyFailed(RuntimeError):
    """The read-back never showed the action. The ledger row must NOT be marked sent."""


def prove(
    read_back: Callable[[], Any],
    *,
    what: str,
    attempts: int = 4,
    delay_s: float = 1.5,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Call `read_back()` up to `attempts` times; return the first truthy value.
    A read_back that raises counts as "not yet", but the last error is chained on failure."""
    last_exc: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            val = read_back()
            if val:
                return val
        except Exception as exc:  # pragma: no cover - exercised through tests with a raising read_back
            last_exc = exc
        if i < attempts - 1:
            sleep(delay_s)
    err = VerifyFailed(f"could not verify: {what} (after {attempts} reads)")
    if last_exc is not None:
        raise err from last_exc
    raise err


def changed_pixels(img_a: Any, img_b: Any, box: tuple[int, int, int, int] | None = None, *,
                   step: int = 6, channel_tolerance: int = 6) -> int:
    """Count sampled pixels that differ inside `box` (PIL images). Sampling every 6th pixel keeps
    it fast and ignores anti-aliasing jitter."""
    a = img_a.convert("RGB")
    b = img_b.convert("RGB")
    w, h = min(a.width, b.width), min(a.height, b.height)
    if w <= 0 or h <= 0:
        return 0
    x0, y0, x1, y1 = box or (0, 0, w, h)
    x0, y0 = max(0, min(w, int(x0))), max(0, min(h, int(y0)))
    x1, y1 = max(x0, min(w, int(x1))), max(y0, min(h, int(y1)))
    pa, pb = a.load(), b.load()
    n = 0
    s = max(1, int(step))
    for y in range(y0, y1, s):
        for x in range(x0, x1, s):
            ra, ga, ba = pa[x, y]
            rb, gb, bb = pb[x, y]
            if abs(ra - rb) > channel_tolerance or abs(ga - gb) > channel_tolerance or abs(ba - bb) > channel_tolerance:
                n += 1
    return n


def require_pixel_change(img_before: Any, img_after: Any, box: tuple[int, int, int, int], *, min_px: int, what: str) -> int:
    n = changed_pixels(img_before, img_after, box)
    if n < min_px:
        raise VerifyFailed(f"{what}: only {n} sampled pixels changed (need >= {min_px})")
    return n
