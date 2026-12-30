"""Pure-stdlib 2500x1686 PNG generator for LINE Rich Menu pilot images (zero Pillow dep)."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

WIDTH = 2500
HEIGHT = 1686
LINE_MAX_BYTES = 1_048_576  # 1 MB LINE Rich Menu image limit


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
    border = (203, 213, 225)
    active_blue = (29, 78, 216)
    inactive_tab = (226, 232, 240)
    white = (255, 255, 255)
    accent_bar = (15, 23, 42)
    tab_row_active = _solid_segment(*active_blue, 1250) + _solid_segment(*inactive_tab, 1250)
    tab_div_row = _solid_segment(*accent_bar, WIDTH)
    body_row = (
        _solid_segment(*white, 1247)
        + _solid_segment(*border, 6)
        + _solid_segment(*white, 1247)
    )
    horiz_div = _solid_segment(*border, WIDTH)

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
    border = (203, 213, 225)
    inactive_tab = (226, 232, 240)
    active_green = (21, 128, 61)
    white = (255, 255, 255)
    accent_bar = (15, 23, 42)
    tint_demo = (239, 246, 255)
    tab_row_ea = _solid_segment(*inactive_tab, 1250) + _solid_segment(*active_green, 1250)
    tab_div_row = _solid_segment(*accent_bar, WIDTH)
    body_row_top = (
        _solid_segment(*tint_demo, 830)
        + _solid_segment(*border, 6)
        + _solid_segment(*white, 828)
        + _solid_segment(*border, 6)
        + _solid_segment(*white, 830)
    )
    body_row_bot = (
        _solid_segment(*white, 830)
        + _solid_segment(*border, 6)
        + _solid_segment(*white, 828)
        + _solid_segment(*border, 6)
        + _solid_segment(*tint_demo, 830)
    )
    horiz_div = _solid_segment(*border, WIDTH)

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
