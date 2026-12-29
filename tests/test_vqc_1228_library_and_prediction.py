"""Offline unit tests for VQC-1228 4-class library, 4-layer permission gate,
and append-only pre-card Take-1 prediction / outcomes / growth CSVs.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path

import pytest

from tools import take1_prediction as tp
from tools import video_library as vl

H1 = "a" * 64
H2 = "b" * 64
H3 = "c" * 64


# ---------------------------------------------------------------------------
# 1. 4-Class Library + Cross-Channel Isolation + Revisions + Pin/Rollback
# ---------------------------------------------------------------------------

def test_four_classes_and_zero_cross_channel_inheritance(tmp_path: Path) -> None:
    store = tmp_path / "library.json"

    # 1) template: strictly separated by channel and format (9x16 vs 16x9).
    t1 = vl.propose_entry(
        store,
        asset_class="template",
        channel="@mypasakon",
        fmt="9x16",
        template_version="v1",
        module_id="master",
        file_hash=H1,
        source="design-01a2bcef-v1",
        licensed=True,
        preview="preview/mpk-v1.mp4",
    )
    assert t1["status"] == "proposed" and t1["revision"] == 1
    assert set(vl.AUDIT_KEYS) <= set(t1.keys())

    # Approve requires exact library_save + revision + file_hash.
    t1_ok = vl.approve_entry(
        store,
        asset_class="template",
        channel="mypasakon",
        fmt="9x16",
        template_version="v1",
        module_id="master",
        revision=1,
        approval_card="Q-20261229-1",
        approver="ceo",
        answer="เก็บ",
        layer="library_save",
        file_hash=H1,
    )
    assert t1_ok["status"] == "approved"

    # Zero cross-channel & cross-format inheritance!
    assert len(vl.query_library(store, channel="mypasakon", fmt="9x16", asset_class="template")) == 1
    assert vl.query_library(store, channel="mypasakon", fmt="16x9", asset_class="template") == []
    assert vl.query_library(store, channel="black_liquidity", fmt="9x16", asset_class="template") == []
    assert vl.query_library(store, channel="brand_new_channel", fmt="9x16") == []

    # 2) module: fixed / movable (bounds check) / reusable_style (locked font+frame).
    with pytest.raises(vl.LibraryError, match="fixed module"):
        vl.propose_entry(
            store, asset_class="module", channel="mypasakon", fmt="9x16",
            template_version="v1", module_id="logo", file_hash=H1, source="s",
            licensed=True, preview="p", module_kind="fixed", editable_fields=["color"],
        )
    mov = vl.propose_entry(
        store, asset_class="module", channel="mypasakon", fmt="9x16",
        template_version="v1", module_id="stat_card", file_hash=H1, source="s",
        licensed=True, preview="p", module_kind="movable",
        movable_bounds={"x_min": 40, "x_max": 200, "y_min": 100, "y_max": 400},
    )
    assert vl.validate_module_placement(mov, 120, 250) is True
    assert vl.validate_module_placement(mov, 201, 250) is False

    sty = vl.propose_entry(
        store, asset_class="module", channel="mypasakon", fmt="9x16",
        template_version="v1", module_id="callout", file_hash=H1, source="s",
        licensed=True, preview="p", module_kind="reusable_style",
        editable_fields=["headline", "value"],
    )
    assert vl.validate_reusable_style_edit(sty, {"headline": "2.5x"}) == (True, "ok")
    assert vl.validate_reusable_style_edit(sty, {"font": "Arial"}) == (False, "locked_field_forbidden:font")
    assert vl.validate_reusable_style_edit(sty, {"frame": "thin"}) == (False, "locked_field_forbidden:frame")
    assert vl.validate_reusable_style_edit(sty, {"bg": "red"}) == (False, "field_not_editable:bg")

    # 3) sfx: global shared pool; BOTH standalone + in-clip audio proof required.
    with pytest.raises(vl.LibraryError, match="standalone_audio_proof"):
        vl.propose_entry(
            store, asset_class="sfx", channel="mypasakon", fmt="all",
            template_version="global", module_id="whoosh_1", file_hash=H1,
            source="freesound:1", licensed=True, preview="p",
            standalone_audio_proof="sfx.wav", in_clip_audio_proof="",
        )
    sfx = vl.propose_entry(
        store, asset_class="sfx", channel="mypasakon", fmt="all",
        template_version="global", module_id="whoosh_1", file_hash=H1,
        source="freesound:1", licensed=True, preview="p",
        standalone_audio_proof="sfx.wav", in_clip_audio_proof="clip.mp4",
    )
    assert sfx["channel"] == "global"
    vl.approve_entry(
        store, asset_class="sfx", channel="global", fmt="all",
        template_version="global", module_id="whoosh_1", revision=1,
        approval_card="Q-SFX-1", approver="ceo", answer="save", file_hash=H1,
    )
    # Shared pool visible to a brand-new channel!
    assert len(vl.query_library(store, channel="new_ch", fmt="9x16", asset_class="sfx")) == 1

    # 4) transition: global_standard (Cut/Dissolve/Fade/Wipe) vs channel_themed.
    with pytest.raises(vl.LibraryError, match="before_after_proof"):
        vl.propose_entry(
            store, asset_class="transition", channel="global", fmt="all",
            template_version="global", module_id="Cut", file_hash=H1,
            source="std", licensed=True, preview="p",
            transition_kind="global_standard", duration_s=0.2,
        )
    with pytest.raises(vl.LibraryError, match="global_standard transition must be"):
        vl.propose_entry(
            store, asset_class="transition", channel="global", fmt="all",
            template_version="global", module_id="MatrixGlitch", file_hash=H1,
            source="std", licensed=True, preview="p",
            transition_kind="global_standard", before_after_proof="ba.mp4", duration_s=0.3,
        )
    tr_std = vl.propose_entry(
        store, asset_class="transition", channel="global", fmt="all",
        template_version="global", module_id="dissolve", file_hash=H1,
        source="std", licensed=True, preview="p",
        transition_kind="global_standard", before_after_proof="ba.mp4", duration_s=0.4,
    )
    assert tr_std["module_id"] == "Dissolve" and tr_std["channel"] == "global"
    vl.approve_entry(
        store, asset_class="transition", channel="global", fmt="all",
        template_version="global", module_id="Dissolve", revision=1,
        approval_card="Q-TR-1", approver="ceo", answer="save", file_hash=H1,
    )
    tr_ch = vl.propose_entry(
        store, asset_class="transition", channel="mypasakon", fmt="9x16",
        template_version="v1", module_id="neon_wipe", file_hash=H1,
        source="custom", licensed=True, preview="p",
        transition_kind="channel_themed", before_after_proof="ba2.mp4", duration_s=0.5,
    )
    vl.approve_entry(
        store, asset_class="transition", channel="mypasakon", fmt="9x16",
        template_version="v1", module_id="neon_wipe", revision=1,
        approval_card="Q-TR-2", approver="ceo", answer="save", file_hash=H1,
    )
    # New channel gets Dissolve (global_standard), NOT neon_wipe (channel_themed)!
    new_trs = [e["module_id"] for e in vl.query_library(store, channel="brand_new_ch", fmt="9x16", asset_class="transition")]
    assert new_trs == ["Dissolve"]


def test_revisions_unlicensed_block_pinning_and_rollback(tmp_path: Path) -> None:
    store = tmp_path / "library.json"
    vl.propose_entry(
        store, asset_class="template", channel="bl", fmt="9x16",
        template_version="v1", module_id="master", file_hash=H1,
        source="s1", licensed=False, preview="p1",
    )
    with pytest.raises(vl.LibraryError, match="unlicensed"):
        vl.approve_entry(
            store, asset_class="template", channel="bl", fmt="9x16",
            template_version="v1", module_id="master", revision=1,
            approval_card="Q-1", approver="ceo", answer="เก็บ", file_hash=H1,
        )

    # Revision 2 requires prior_approval_card + before_after_proof.
    with pytest.raises(vl.LibraryError, match="prior_approval_card"):
        vl.propose_entry(
            store, asset_class="template", channel="bl", fmt="9x16",
            template_version="v1", module_id="master", file_hash=H2,
            source="s2", licensed=True, preview="p2",
        )
    rev2 = vl.propose_entry(
        store, asset_class="template", channel="bl", fmt="9x16",
        template_version="v1", module_id="master", file_hash=H2,
        source="s2", licensed=True, preview="p2",
        prior_approval_card="Q-1", before_after_proof="before-after.png",
    )
    assert rev2["revision"] == 2
    vl.approve_entry(
        store, asset_class="template", channel="bl", fmt="9x16",
        template_version="v1", module_id="master", revision=2,
        approval_card="Q-2", approver="ceo", answer="เก็บ", file_hash=H2,
    )
    rev3 = vl.propose_entry(
        store, asset_class="template", channel="bl", fmt="9x16",
        template_version="v1", module_id="master", file_hash=H3,
        source="s3", licensed=True, preview="p3",
        prior_approval_card="Q-2", before_after_proof="ba-2-3.png",
    )
    assert rev3["revision"] == 3
    vl.approve_entry(
        store, asset_class="template", channel="bl", fmt="9x16",
        template_version="v1", module_id="master", revision=3,
        approval_card="Q-3", approver="ceo", answer="เก็บ", file_hash=H3,
    )

    # Pin rev 3, retire rev 2, then rollback instantaneously to previously approved rev 2!
    pin3 = vl.pin_project_version(
        store, project_id="EP87", channel="bl", fmt="9x16",
        asset_class="template", template_version="v1", module_id="master", revision=3,
    )
    assert pin3["revision"] == 3 and pin3["file_hash"] == H3
    vl.retire_entry(
        store, asset_class="template", channel="bl", fmt="9x16",
        template_version="v1", module_id="master", revision=2,
    )
    rb = vl.rollback_project_version(
        store, project_id="EP87", channel="bl", fmt="9x16",
        asset_class="template", template_version="v1", module_id="master", target_revision=2,
    )
    assert rb["revision"] == 2 and rb["file_hash"] == H2
    # Cross-channel pin forbidden.
    with pytest.raises(vl.LibraryError, match="entry not found"):
        vl.pin_project_version(
            store, project_id="EP99", channel="other_ch", fmt="9x16",
            asset_class="template", template_version="v1", module_id="master", revision=2,
        )


def test_four_layer_permission_split_fail_closed() -> None:
    # Direction choice (e.g. C Minimal) NEVER approves library_save, permanent_rule, or clip_approval!
    for target in ("library_save", "permanent_rule", "clip_approval"):
        v = vl.classify_card_decision(
            "C Minimal", layer="direction_choice", expected_layer=target,
            file_hash=H1, expected_file_hash=H1, revision=1, expected_revision=1,
        )
        assert v["approved"] is False and v["status"] == "waiting"
        assert v["auto_pass_allowed"] is False and v["empty_answer_counts_as_approval"] is False

    # Empty, whitespace, expired, mixed, multi-choice answers -> waiting!
    for bad in (None, "", "   ", [], ["เก็บ", "แก้"], "เก็บ+แก้", "ผสม A และ B", "เก็บ, แก้"):
        v = vl.classify_card_decision(
            bad, layer="library_save", expected_layer="library_save",
            file_hash=H1, expected_file_hash=H1, revision=1, expected_revision=1,
        )
        assert v["approved"] is False and v["status"] == "waiting"

    v_exp = vl.classify_card_decision(
        "เก็บ", layer="library_save", expected_layer="library_save",
        expired=True, file_hash=H1, expected_file_hash=H1, revision=1, expected_revision=1,
    )
    assert v_exp["approved"] is False and v_exp["status"] == "waiting"

    # library_save hash/revision mismatch -> refused!
    assert vl.classify_card_decision(
        "เก็บ", layer="library_save", expected_layer="library_save",
        file_hash=H2, expected_file_hash=H1, revision=1, expected_revision=1,
    )["approved"] is False
    assert vl.classify_card_decision(
        "เก็บ", layer="library_save", expected_layer="library_save",
        file_hash=H1, expected_file_hash=H1, revision=2, expected_revision=1,
    )["approved"] is False

    # clip_approval never grants publish_allowed or permanent_rule!
    ok_clip = vl.classify_card_decision(
        "รับโดยไม่แก้", layer="clip_approval", expected_layer="clip_approval",
        file_hash=H1, expected_file_hash=H1,
    )
    assert ok_clip["approved"] is True and ok_clip["publish_allowed"] is False and ok_clip["auto_pass_allowed"] is False
    assert vl.classify_card_decision(
        "รับโดยไม่แก้", layer="clip_approval", expected_layer="permanent_rule",
        file_hash=H1, expected_file_hash=H1,
    )["approved"] is False


# ---------------------------------------------------------------------------
# 2. Append-Only Pre-Card Prediction + Null-Not-90% + Wilson 95% + Brier
# ---------------------------------------------------------------------------

def test_cold_start_null_not_90_and_append_only_csv_headers(tmp_path: Path) -> None:
    pred_csv = tmp_path / "prediction.csv"
    out_csv = tmp_path / "outcomes.csv"
    grow_csv = tmp_path / "growth.csv"

    # Reject hardcoded 0.90 during cold start (n=0 < 10)!
    with pytest.raises(tp.PredictionError, match="Null-Not-90%"):
        tp.append_prediction(
            pred_csv, out_csv,
            work_id="EP1", channel="mypasakon", fmt="9x16",
            template_revision="v1", module_revisions="m1:r1", file_hash=H1,
            idea_by="cmo", script_by="cmo", hook_by="cmo", edit_by="editor",
            audio_by="ceo", render_by="mac", human_interventions="none",
            pipeline_mode="autonomous_full", model_version="pipeline-v0",
            cohort="mpk-9x16-v1", risks="sub near bottom",
            predicted_at_utc="2026-12-29T16:00:00Z",
            override_probability=0.90,
        )

    res = tp.append_prediction(
        pred_csv, out_csv,
        work_id="EP1", channel="mypasakon", fmt="9x16",
        template_revision="v1", module_revisions="m1:r1", file_hash=H1,
        idea_by="cmo", script_by="cmo", hook_by="cmo", edit_by="editor",
        audio_by="ceo", render_by="mac", human_interventions="none",
        pipeline_mode="autonomous_full", model_version="pipeline-v0",
        cohort="mpk-9x16-v1", risks="sub near bottom",
        predicted_at_utc="2026-12-29T16:00:00Z",
    )
    assert res["prior"]["p_estimate"] is None
    assert res["prior"]["uncertainty"] is None
    assert res["prior"]["display_label"] == "ยังประเมินไม่ได้"
    assert res["prior"]["cold_start"] is True
    assert res["row"]["probability"] == "" and res["row"]["uncertainty"] == ""

    # Exact duplicate (work_id, file_hash) refused (append-only)!
    with pytest.raises(tp.PredictionError, match="append-only"):
        tp.append_prediction(
            pred_csv, out_csv,
            work_id="EP1", channel="mypasakon", fmt="9x16",
            template_revision="v1", module_revisions="m1:r1", file_hash=H1,
            idea_by="cmo", script_by="cmo", hook_by="cmo", edit_by="editor",
            audio_by="ceo", render_by="mac", human_interventions="none",
            pipeline_mode="autonomous_full", model_version="pipeline-v0",
            cohort="mpk-9x16-v1", risks="dup",
            predicted_at_utc="2026-12-29T16:05:00Z",
        )

    # Record separate outcome + growth rows; verify exact CSV headers match spec files!
    tp.append_outcome(
        out_csv, work_id="EP1", file_hash=H1, take=1, card_id="RUN-1",
        decision="รับโดยไม่แก้", reviewed_at_utc="2026-12-29T16:10:00Z",
    )
    tp.append_growth(
        grow_csv, work_id="EP1", post_id="tt-1", channel="mypasakon",
        posted_at="2026-12-30T10:30:00Z", window_hours=72, topic="mt5",
        script="v7", hook="h1", effect="m1:r1", duration=110, paid_spend=0,
        views=2500, retention="58%", completion_rate="24%",
        attributed_sales=3, attribution_method="dm_keyword",
    )
    for path, expected in (
        (pred_csv, tp.PREDICTION_HEADERS),
        (out_csv, tp.OUTCOMES_HEADERS),
        (grow_csv, tp.GROWTH_HEADERS),
    ):
        with path.open("r", encoding="utf-8") as fh:
            assert tuple(next(csv.reader(fh))) == expected

    lock_block = tp.build_pre_submit_lock_block(res["prior"], video_sha256=H1)
    f = lock_block["pre_submit_take1_forecast"]
    assert f["p_estimate"] is None and f["uncertainty"] is None
    assert f["display_label"] == "ยังประเมินไม่ได้"
    assert f["human_verify_required"] is True and f["auto_pass_allowed"] is False


def test_measured_regime_wilson_95_brier_and_take1_exclusions(tmp_path: Path) -> None:
    pred_csv = tmp_path / "prediction.csv"
    out_csv = tmp_path / "outcomes.csv"

    # Seed 10 prior-only Take-1 works: 7 clean passes, 1 edit-on-accept (counts 0!), 2 rejects = 7/10.
    # Plus 1 waiting, 1 cancelled, and 1 human_assisted (separate mode — must NOT mix!).
    for idx in range(1, 14):
        wid = f"W{idx:02d}"
        fh = f"{idx:064x}"
        mode = "human_assisted" if idx == 13 else "autonomous_full"
        tp.append_prediction(
            pred_csv, out_csv,
            work_id=wid, channel="bl", fmt="9x16",
            template_revision="v2", module_revisions="m1:r1", file_hash=fh,
            idea_by="cmo", script_by="cmo", hook_by="cmo", edit_by="ed",
            audio_by="tts", render_by="mac", human_interventions="none" if mode == "autonomous_full" else "edit",
            pipeline_mode=mode, model_version="pipeline-v2",
            cohort="bl-9x16-v2", risks="",
            predicted_at_utc=f"2026-12-20T00:{idx:02d}:00Z",
        )
        if idx <= 7:
            dec, notes = "รับโดยไม่แก้", ""
        elif idx == 8:
            dec, notes = "รับโดยไม่แก้", "moved subtitle up 10px"  # even 1 edit = 0!
        elif idx <= 10:
            dec, notes = "ไม่รับ", "audio clip"
        elif idx == 11:
            dec, notes = "waiting", ""
        elif idx == 12:
            dec, notes = "cancelled", ""
        else:
            dec, notes = "รับโดยไม่แก้", ""
        tp.append_outcome(
            out_csv, work_id=wid, file_hash=fh, take=1, card_id=f"RUN-{idx}",
            decision=dec, revision_notes=notes,
            reviewed_at_utc=f"2026-12-21T00:{idx:02d}:00Z",
        )

    # Take 2 passing on W09 must NOT flip Take 1!
    tp.append_outcome(
        out_csv, work_id="W09", file_hash=f"{9:064x}", take=2, card_id="RUN-9-T2",
        decision="รับโดยไม่แก้", reviewed_at_utc="2026-12-22T00:00:00Z",
    )

    preds = tp._read_csv_rows(pred_csv, tp.PREDICTION_HEADERS)
    outs = tp._read_csv_rows(out_csv, tp.OUTCOMES_HEADERS)
    prior = tp.compute_take1_prior(
        preds, outs,
        channel="bl", fmt="9x16", template_revision="v2",
        pipeline_mode="autonomous_full", model_version="pipeline-v2",
        cohort="bl-9x16-v2", before_utc="2026-12-29T00:00:00Z",
    )
    assert prior["cold_start"] is False
    assert prior["k"] == 7 and prior["n"] == 10 and prior["p_estimate"] == 0.7
    assert prior["excluded"] == {"waiting": 1, "cancelled": 1, "other": 0}
    assert prior["human_verify_required"] is True and prior["auto_pass_allowed"] is False
    ci = prior["uncertainty"]
    assert ci["method"] == "wilson_95" and 0.39 < ci["low"] < 0.70 < ci["high"] < 0.90

    # Brier score math check.
    assert tp.brier_score([]) is None
    assert math.isclose(tp.brier_score([(0.7, 1), (0.7, 0)]), 0.29, rel_tol=1e-6)
    assert tp.wilson_95(10, 10)["high"] == 1.0
