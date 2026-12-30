"""Pure-stdlib 2500x1686 PNG generator for LINE Rich Menu pilot images (zero Pillow dep)."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

WIDTH = 2500
HEIGHT = 1686
LINE_MAX_BYTES = 1_048_576  # 1 MB LINE Rich Menu image limit

# MoonieX Brand-Truth Palette (knowledge/brand-knowledge/brands/mooniex/BRAND.md)
NAVY_TOP = (12, 28, 43)       # #0c1c2b
NAVY_BOT = (10, 22, 34)       # #0a1622
CARD_SURFACE = (17, 36, 56)   # #112438
GOLD_PRIMARY = (205, 172, 101)  # #cdac65
GOLD_DARK = (118, 101, 64)    # #766540


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)


def _encode_rgb_grid_png(width: int, height: int, row_builder) -> bytes:
    """Encode a fast valid RGB PNG (8-bit) using row-level scanline generator."""
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0 (None)
        raw.extend(row_builder(y))
    idat = zlib.compress(bytes(raw), level=9)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _solid_segment(r: int, g: int, b: int, count: int) -> bytes:
    return bytes((r, g, b)) * count


def build_tab1_services_png() -> bytes:
    """2500x1686 PNG matching line_richmenu_tab1_services.json hitboxes (Services active)."""
    tab_row_active = _solid_segment(*GOLD_PRIMARY, 1250) + _solid_segment(*CARD_SURFACE, 1250)
    tab_div_row = _solid_segment(*GOLD_PRIMARY, WIDTH)
    body_row = (
        _solid_segment(*CARD_SURFACE, 1247)
        + _solid_segment(*GOLD_DARK, 6)
        + _solid_segment(*CARD_SURFACE, 1247)
    )
    horiz_div = _solid_segment(*GOLD_DARK, WIDTH)

    def row(y: int) -> bytes:
        if y < 234:
            return tab_row_active
        if y < 240:
            return tab_div_row
        if 960 <= y < 966:
            return horiz_div
        return body_row

    return _encode_rgb_grid_png(WIDTH, HEIGHT, row)


def build_tab2_ea_png() -> bytes:
    """2500x1686 PNG matching line_richmenu_tab2_ea.json hitboxes (EA 6-button active)."""
    tab_row_ea = _solid_segment(*CARD_SURFACE, 1250) + _solid_segment(*GOLD_PRIMARY, 1250)
    tab_div_row = _solid_segment(*GOLD_PRIMARY, WIDTH)
    body_row_top = (
        _solid_segment(*NAVY_TOP, 830)
        + _solid_segment(*GOLD_DARK, 6)
        + _solid_segment(*CARD_SURFACE, 828)
        + _solid_segment(*GOLD_DARK, 6)
        + _solid_segment(*CARD_SURFACE, 830)
    )
    body_row_bot = (
        _solid_segment(*CARD_SURFACE, 830)
        + _solid_segment(*GOLD_DARK, 6)
        + _solid_segment(*CARD_SURFACE, 828)
        + _solid_segment(*GOLD_DARK, 6)
        + _solid_segment(*NAVY_BOT, 830)
    )
    horiz_div = _solid_segment(*GOLD_DARK, WIDTH)

    def row(y: int) -> bytes:
        if y < 234:
            return tab_row_ea
        if y < 240:
            return tab_div_row
        if 960 <= y < 966:
            return horiz_div
        return body_row_top if y < 960 else body_row_bot

    return _encode_rgb_grid_png(WIDTH, HEIGHT, row)


def generate_to_dir(out_dir: Path | str) -> dict[str, dict[str, int | str]]:
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, int | str]] = {}
    for name, fn in (
        ("richmenu_tab1_services_2500x1686.png", build_tab1_services_png),
        ("richmenu_tab2_ea_2500x1686.png", build_tab2_ea_png),
    ):
        data = fn()
        if len(data) > LINE_MAX_BYTES:
            raise ValueError(f"{name} exceeds 1MB LINE limit: {len(data)} bytes")
        out_path = target / name
        out_path.write_bytes(data)
        results[name] = {"path": str(out_path), "bytes": len(data), "width": WIDTH, "height": HEIGHT}
    return results


if __name__ == "__main__":
    import json

    print(json.dumps(generate_to_dir(Path(__file__).resolve().parent / "generated"), indent=2))
