"""Regression tests for tools/ui_callout.py and UI_CALLOUT_CENTERING_GATE (O-20261231-1245-df34)."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageDraw
import pytest
import yaml

from tools import ui_callout
from tools import video_qc

WORKTREE_ROOT = Path(__file__).resolve().parents[1]


def _make_gear_panel_image(path: Path, *, center: tuple[int, int] = (760, 320), outer_r: int = 34) -> Path:
    """Create a 1080x1920 dark UI screenshot with a crisp symmetric 8-tooth gear icon."""
    img = Image.new("RGB", (1080, 1920), (14, 18, 24))
    draw = ImageDraw.Draw(img)
    # Subtle header bar behind the gear (well within ROI, uniform dark slate).
    draw.rectangle([40, 210, 1040, 430], fill=(24, 30, 40))
    cx, cy = center
    fg = (232, 242, 250)
    inner_r = int(round(outer_r * 0.72))
    hole_r = int(round(outer_r * 0.32))
    # 8 symmetric gear teeth at 45-degree intervals.
    for k in range(8):
        ang = math.radians(k * 45)
        tx = cx + math.cos(ang) * (outer_r - 4)
        ty = cy + math.sin(ang) * (outer_r - 4)
        draw.ellipse([tx - 7, ty - 7, tx + 7, ty + 7], fill=fg)
    draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], fill=fg)
    draw.ellipse([cx - hole_r, cy - hole_r, cx + hole_r, cy + hole_r], fill=(24, 30, 40))
    img.save(path)
    return path


def test_detect_centered_gear_box_bbox_exact(tmp_path: Path) -> None:
    img_path = _make_gear_panel_image(tmp_path / "gear.png")
    measured = ui_callout.detect_centered_target_box(
        img_path,
        [680, 240, 840, 400],
        pad_x=14,
        pad_y=14,
        stroke_px=4,
        rule="auto",
        center_mode="bbox",
    )
    assert measured["err_x"] == 0.0
    assert measured["err_y"] == 0.0
    assert measured["pad_L"] == measured["pad_R"] == 14
    assert measured["pad_T"] == measured["pad_B"] == 14
    assert measured["roi_clipped"] is False


def test_detect_centered_gear_box_centroid_and_verify_pass(tmp_path: Path) -> None:
    img_path = _make_gear_panel_image(tmp_path / "gear_asym.png", center=(740, 340))
    # Add an asymmetric dot on the right side so centroid != bbox center.
    with Image.open(img_path) as im:
        dr = ImageDraw.Draw(im)
        dr.rectangle([782, 336, 788, 344], fill=(232, 242, 250))
        im.save(img_path)
    composed, spec = ui_callout.compose_callout(
        img_path,
        [660, 260, 830, 420],
        [100, 520, 420, 120],
        center_mode="centroid",
        style="cubic_bezier",
    )
    assert composed.size == (1080, 1920)
    assert spec["err_x"] <= 0.5
    assert spec["err_y"] <= 0.5
    qc = ui_callout.verify_callout_spec(img_path, spec)
    assert qc["ok"] is True, qc
    assert qc["status"] == "PASS"


@pytest.mark.parametrize("style", ["orthogonal_elbow", "cubic_bezier"])
def test_compose_callout_and_svg_overlay_pass(tmp_path: Path, style: str) -> None:
    img_path = _make_gear_panel_image(tmp_path / f"gear_{style}.png")
    composed, spec = ui_callout.compose_callout(
        img_path,
        [680, 240, 840, 400],
        [100, 260, 420, 120],
        style=style,
    )
    assert composed.size == (1080, 1920)
    assert spec["schema_version"] == "callout_manifest.v1"
    qc = ui_callout.verify_callout_spec(img_path, spec)
    assert qc["ok"] is True, qc
    assert qc["metrics"]["offset_px"] == 0.0
    assert qc["metrics"]["target_interior_overlap"] is False
    assert qc["metrics"]["card_interior_overlap"] is False

    svg = ui_callout.to_svg_overlay(spec, 1080, 1920)
    assert "<svg" in svg
    assert "<rect" in svg
    assert '<path d="M' in svg
    assert "<polygon points=" in svg


def test_verify_blocks_off_center_box_shifted_14px(tmp_path: Path) -> None:
    img_path = _make_gear_panel_image(tmp_path / "gear_offcenter.png")
    _, spec = ui_callout.compose_callout(
        img_path,
        [680, 240, 840, 400],
        [100, 260, 420, 120],
    )
    bad = copy.deepcopy(spec)
    bx, by, bw, bh = bad["target_box"]
    bad["target_box"] = [bx + 14, by, bw, bh]  # gear appears 14px left inside box
    qc = ui_callout.verify_callout_spec(img_path, bad)
    assert qc["ok"] is False
    assert qc["status"] == "BLOCK"
    joined = " | ".join(qc["errors"])
    assert "off-center" in joined
    assert "asymmetric" in joined


def test_verify_blocks_overlapping_pointer_detached_and_safe_zone(tmp_path: Path) -> None:
    img_path = _make_gear_panel_image(tmp_path / "gear_bad_ptr.png")
    _, spec = ui_callout.compose_callout(
        img_path,
        [680, 240, 840, 400],
        [100, 260, 420, 120],
    )
    # 1. Pointer shaft passing through the interior of target_box.
    overlap = copy.deepcopy(spec)
    bx, by, bw, bh = overlap["target_box"]
    overlap["pointer"]["points"] = [
        [526.0, 320.0],
        [bx + bw / 2.0, by + bh / 2.0],
        [bx + bw - 2.0, by + bh / 2.0],
    ]
    overlap["pointer"]["tip"] = [bx + bw - 2.0, by + bh / 2.0]
    qc_ov = ui_callout.verify_callout_spec(img_path, overlap)
    assert qc_ov["ok"] is False
    assert any("overlaps interior of target_box" in e for e in qc_ov["errors"])

    # 2. Detached pointer tip (>14px gap).
    detached = copy.deepcopy(spec)
    detached["pointer"]["tip"] = [bx - 40.0, by + bh / 2.0]
    qc_det = ui_callout.verify_callout_spec(img_path, detached, max_anchor_gap_px=14.0)
    assert qc_det["ok"] is False
    assert any("detached" in e for e in qc_det["errors"])

    # 3. TikTok right-rail and bottom safe-zone violations.
    right_rail = copy.deepcopy(spec)
    right_rail["card_box"] = [700, 960, 320, 120]  # x+w=1020 > 936 in rail y=[780..1720]
    qc_rr = ui_callout.verify_callout_spec(None, right_rail)
    assert qc_rr["ok"] is False
    assert any("right rail" in e for e in qc_rr["errors"])

    bottom = copy.deepcopy(spec)
    bottom["card_box"] = [100, 1620, 400, 120]  # y+h=1740 > 1680
    qc_bot = ui_callout.verify_callout_spec(None, bottom)
    assert qc_bot["ok"] is False
    assert any("bottom caption" in e for e in qc_bot["errors"])


def test_cli_measure_render_verify(tmp_path: Path) -> None:
    img_path = _make_gear_panel_image(tmp_path / "gear_cli.png")
    out_png = tmp_path / "rendered.png"
    out_svg = tmp_path / "overlay.svg"
    out_manifest = tmp_path / "manifest.json"
    bad_manifest = tmp_path / "bad_manifest.json"

    m = subprocess.run(
        [sys.executable, str(WORKTREE_ROOT / "tools/ui_callout.py"), "measure", "--image", str(img_path), "--roi", "680,240,840,400", "--json"],
        capture_output=True, text=True, check=False,
    )
    assert m.returncode == 0, m.stderr
    m_obj = json.loads(m.stdout)
    assert m_obj["err_x"] == 0.0 and m_obj["err_y"] == 0.0

    r = subprocess.run(
        [
            sys.executable, str(WORKTREE_ROOT / "tools/ui_callout.py"), "render",
            "--image", str(img_path), "--roi", "680,240,840,400", "--card-box", "100,260,420,120",
            "--out", str(out_png), "--svg-out", str(out_svg), "--manifest-out", str(out_manifest),
        ],
        capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert out_png.is_file() and out_svg.is_file() and out_manifest.is_file()

    v_ok = subprocess.run(
        [sys.executable, str(WORKTREE_ROOT / "tools/ui_callout.py"), "verify", "--spec", str(out_manifest), "--image", str(img_path), "--json"],
        capture_output=True, text=True, check=False,
    )
    assert v_ok.returncode == 0, v_ok.stdout

    spec_bad = json.loads(out_manifest.read_text(encoding="utf-8"))
    spec_bad["target_box"][0] += 14
    bad_manifest.write_text(json.dumps(spec_bad), encoding="utf-8")
    v_bad = subprocess.run(
        [sys.executable, str(WORKTREE_ROOT / "tools/ui_callout.py"), "verify", "--spec", str(bad_manifest), "--image", str(img_path), "--json"],
        capture_output=True, text=True, check=False,
    )
    assert v_bad.returncode == 1, v_bad.stdout
    assert json.loads(v_bad.stdout)["status"] == "BLOCK"


def test_video_qc_rules_1_3_2_and_gate_integration(tmp_path: Path) -> None:
    config_dir = WORKTREE_ROOT / "config/video_qc"
    rules_path = config_dir / "rules.yaml"
    cfg = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
    assert cfg["default_rules_version"] == "1.3.2"
    ver, rules = video_qc.load_rules_version(config_dir=config_dir, version=None)
    assert ver == "1.3.2"
    assert "UI_CALLOUT_CENTERING_GATE" in rules
    assert rules["UI_CALLOUT_CENTERING_GATE"]["enabled"] is True

    # Empty callouts: must not block or break legacy episodes.
    empty_findings = video_qc.check_ui_callout_centering_gate(
        spec={}, timeline={}, rule_meta=rules["UI_CALLOUT_CENTERING_GATE"], version=ver
    )
    assert empty_findings == []

    # Centered manifest: PASS via evaluate_qc.
    img_path = _make_gear_panel_image(tmp_path / "gear_vqc.png")
    _, valid_spec = ui_callout.compose_callout(
        img_path, [680, 240, 840, 400], [100, 260, 420, 120]
    )
    valid_spec["id"] = "gear_step_1"
    valid_spec["frame_path"] = str(img_path)

    pass_receipt = video_qc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        timeline={
            "on_screen_texts": ["เทรดทองแม่น 70% ทำไมพอร์ตไม่โต"],
            "ui_callouts": [valid_spec],
        },
        spec={"on_screen_texts": ["เทรดทองแม่น 70% ทำไมพอร์ตไม่โต"]},
        config_dir=config_dir,
        run_media_probes=False,
    )
    assert pass_receipt["rules_version"] == "1.3.2"
    uc_pass = [f for f in pass_receipt["findings"] if str(f["rule_id"]).startswith("UI_CALLOUT_CENTERING_GATE")]
    assert len(uc_pass) == 1 and uc_pass[0]["result"] == "PASS", uc_pass

    # Off-center + overlapping arrow: BLOCK via evaluate_qc.
    bad_spec = copy.deepcopy(valid_spec)
    bad_spec["id"] = "gear_bad"
    bad_spec["target_box"][0] += 14
    bx, by, bw, bh = bad_spec["target_box"]
    bad_spec["pointer"]["points"] = [[526.0, 320.0], [bx + bw / 2.0, by + bh / 2.0], [bx - 40.0, by + bh / 2.0]]
    bad_spec["pointer"]["tip"] = [bx - 40.0, by + bh / 2.0]

    block_receipt = video_qc.evaluate_qc(
        channel="mypasakon",
        fmt="9x16",
        platform="tiktok",
        timeline={
            "on_screen_texts": ["เทรดทองแม่น 70% ทำไมพอร์ตไม่โต"],
            "ui_callouts": [bad_spec],
        },
        spec={"on_screen_texts": ["เทรดทองแม่น 70% ทำไมพอร์ตไม่โต"]},
        config_dir=config_dir,
        run_media_probes=False,
    )
    assert block_receipt["overall_status"] == "BLOCK"
    uc_block = [f for f in block_receipt["findings"] if str(f["rule_id"]).startswith("UI_CALLOUT_CENTERING_GATE")]
    assert len(uc_block) == 1 and uc_block[0]["result"] == "BLOCK", uc_block
    assert "off-center" in uc_block[0]["actual"]
    assert "detached" in uc_block[0]["actual"]
    assert "overlaps interior of target_box" in uc_block[0]["actual"]


def test_org_pipes_registers_cmo_ui_callout() -> None:
    reg = yaml.safe_load((WORKTREE_ROOT / "config/org-pipes.yaml").read_text(encoding="utf-8"))
    matches = [p for p in reg["pipes"] if p["id"] == "cmo-ui-callout"]
    assert len(matches) == 1
    pipe = matches[0]
    assert pipe["owner_lane"] == "cmo"
    assert pipe["tool"] == "tools/ui_callout.py"
    assert pipe["status"] == "working"
    res = subprocess.run(
        [sys.executable, str(WORKTREE_ROOT / "tools/ui_callout.py"), "--help"],
        capture_output=True, text=True, check=False,
    )
    assert res.returncode == 0, res.stderr
