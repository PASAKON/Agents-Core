"""`footage_catalog.py dot`: editors can find Dot's raw files, stills included (#195)."""
import pytest

from tools import footage_catalog as fc

F = "application/vnd.google-apps.folder"
TREE = {
    fc.ASSETS_ROOT_ID: [{"id": "st", "name": "Dot Raw Staging", "mimeType": F}, {"id": "x", "name": "Audio", "mimeType": F}],
    "st": [{"id": "m", "name": "MYPASAKON", "mimeType": F}, {"id": "b", "name": "BLACK LIQUIDITY", "mimeType": F},
           {"id": "s", "name": "SHARED", "mimeType": F}, {"id": "mf", "name": "manifests", "mimeType": F}],
    "m": [{"id": "v1", "name": "DOT_mpk_ep1_0000_clip_gold-chart_V01.mp4", "mimeType": "video/mp4", "size": "9", "md5Checksum": "aa"}],
    "b": [{"id": "v2", "name": "DOT_bl_ep1_0000_clip_gold-bar_V01.mp4", "mimeType": "video/mp4"}],
    "s": [{"id": "i1", "name": "DOT_shared_x_0000_shot_fomc-statement_V01.png", "mimeType": "image/png", "size": "5", "md5Checksum": "bb"},
          {"id": "d1", "name": "note.txt", "mimeType": "text/plain"}],
    "mf": [{"id": "i2", "name": "fomc-sheet.png", "mimeType": "image/png"}],
}


def ids(*a):
    return [r["drive_id"] for r in fc.dot_rows(TREE.__getitem__, *a)]


def test_finds_stills_and_videos_but_not_notes_or_manifests():
    assert sorted(ids()) == ["i1", "v1", "v2"]
    assert ids("ALL", "FOMC statement") == ["i1"]


def test_channel_lists_its_own_files_and_shared_only():
    assert sorted(ids("MYPASAKON")) == ["i1", "v1"]
    assert sorted(ids("BL")) == ["i1", "v2"]
    assert ids("SHARED") == ["i1"]


def test_row_has_the_keys_episode_kit_reads():
    row = fc.dot_rows(TREE.__getitem__, "ALL", "fomc")[0]
    assert (row["drive_id"], row["md5"], row["local_rel_path"]) == (
        "i1", "bb", "shared/dot/DOT_shared_x_0000_shot_fomc-statement_V01.png")


def test_unknown_channel_and_missing_folder_stop_loudly():
    with pytest.raises(SystemExit):
        ids("ILAG")
    with pytest.raises(SystemExit):
        fc.dot_rows(lambda fid: [], "ALL")
