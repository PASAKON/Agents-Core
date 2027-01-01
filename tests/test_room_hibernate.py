"""Tests for #186 Part A rework: daemon patch, policy map builder, and rotated-log report.

Covers:
  - COS never collected (via `never` and via `org-coo.json` fallback when config is bad/missing)
  - Each minute class (20 / 15 / 10 / 60 unclassified) and clamping (5..1440)
  - Bad/corrupted config keeps last good values in memory; cold start falls back to 60m + COS protected
  - Wrong sha256 causes apply-idle-patch.mjs to refuse (exit 1) without modifying the file
  - Idempotent apply when already patched (exit 0)
  - Existing isProtected (pending-message) and canStopRuntime vetoes remain intact;
    unread hub letters do NOT block runtime collection
  - build-policy resolves label:<sid> claims and writes atomically
  - report reads rotated *-daemon.log + daemon.log, deduplicates, and flags COS collection
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import room_hibernate as rh  # noqa: E402

PATCHER = ROOT / "scripts" / "paseo" / "apply-idle-patch.mjs"
VERSIONS = ROOT / "scripts" / "paseo" / "versions.conf"
STOCK_INDEX = Path("/opt/MoonieXHQ/Work/paseo-idle-stock/index.js")
COS_AID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CTO_AID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
BL_AID = "cccccccc-cccc-cccc-cccc-cccccccccccc"
DESK_AID = "dddddddd-dddd-dddd-dddd-dddddddddddd"
MISC_AID = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"


def test_build_policy_minute_classes_label_resolution_and_cos_protection(tmp_path: Path) -> None:
    paseo_home = tmp_path / "home"
    paseo_home.mkdir()
    (paseo_home / "org-coo.json").write_text(json.dumps({"agent": COS_AID}), encoding="utf-8")

    DESK2_AID = "ffffffff-ffff-ffff-ffff-ffffffffffff"
    agents = [
        {"id": COS_AID, "labels": {"org.role": "coo", "org.sid": "cos1"}},
        {"id": CTO_AID, "labels": {"org.role": "cto", "org.sid": "cto1"}},
        {"id": BL_AID, "labels": {"org.role": "project_head", "org.sid": "bl1", "org.project": "BlackLiquidity"}},
        {"id": DESK_AID, "labels": {"org.sid": "desk1"}},
        {"id": DESK2_AID, "labels": {"org.role": "project_head", "org.sid": "desk1"}},  # older unarchived record sharing org.sid
        {"id": MISC_AID, "labels": {}},
    ]
    # CtoDesk resolved via `label:<sid>` claim + project fallback for BOTH records sharing org.sid!
    claims = [
        {"role": "project_head", "sid": "desk1", "claim": "label:desk1", "project": "CtoDesk"},
    ]
    payload = rh.build_policy_map(
        paseo_home=paseo_home,
        locks_dir=tmp_path / "locks",
        agents_fn=lambda: agents,
        claims_fn=lambda _ld: claims,
        enforce_live_switch=False,
    )
    assert payload["version"] == 1
    assert payload["default_minutes"] == 60
    assert payload["never"] == [COS_AID]
    assert payload["rooms"][CTO_AID] == {"minutes": 20}
    assert payload["rooms"][BL_AID] == {"minutes": 15}
    assert payload["rooms"][DESK_AID] == {"minutes": 10}
    assert payload["rooms"][DESK2_AID] == {"minutes": 10}
    assert MISC_AID not in payload["rooms"]  # unclassified -> daemon default 60m

    out_file = paseo_home / "room-lifecycle.json"
    rh.write_policy_atomic(out_file, payload)
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded == payload
    assert not list(paseo_home.glob("*.tmp"))


def test_part_b_default_off_kill_switch_and_staged_rollout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paseo_home = tmp_path / "home"
    paseo_home.mkdir()
    (paseo_home / "org-coo.json").write_text(json.dumps({"agent": COS_AID}), encoding="utf-8")
    agents = [
        {"id": COS_AID, "labels": {"org.role": "coo", "org.sid": "cos1"}},
        {"id": CTO_AID, "labels": {"org.role": "cto", "org.sid": "cto1"}},
        {"id": BL_AID, "labels": {"org.role": "project_head", "org.sid": "bl1", "org.project": "BlackLiquidity"}},
        {"id": DESK_AID, "labels": {"org.role": "project_head", "org.sid": "desk1", "org.project": "CtoDesk"}},
        {"id": MISC_AID, "labels": {"org.role": "custom_no_policy", "org.sid": "m1"}},
    ]
    monkeypatch.setattr(rh, "_default_paseo_agents", lambda: agents)

    # 1. Default OFF (no hibernate-live.json): Paseo as shipped (rooms={}, never=[COS], default 60m).
    b_off = rh.build_policy_bundle(paseo_home=paseo_home, locks_dir=tmp_path / "locks", agents_fn=lambda: agents, claims_fn=lambda _ld: [])
    assert b_off["state"]["enabled"] is False
    assert b_off["policy"]["rooms"] == {}
    assert b_off["policy"]["default_minutes"] == 60
    assert b_off["policy"]["never"] == [COS_AID]
    assert b_off["pending_by_stage"] == {"CtoDesk": 1, "cto": 1, "project_head": 1}

    # 2. Staged rollout via CLI preserves saved_stages while OFF and across kill switch off/on.
    assert rh.main(["switch", "enable-stage", "CtoTools", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)]) == 0
    assert rh.main(["switch", "enable-stage", "CtoDesk", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)]) == 0
    st_off = rh.read_live_state(paseo_home)
    assert st_off["enabled"] is False
    assert st_off["saved_stages"] == ["CtoTools", "CtoDesk"]
    assert st_off["enabled_stages"] == []

    assert rh.main(["switch", "on", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)]) == 0
    p1 = rh.build_policy_map(paseo_home=paseo_home, locks_dir=tmp_path / "locks", agents_fn=lambda: agents, claims_fn=lambda _ld: [])
    assert p1["rooms"] == {DESK_AID: {"minutes": 10}}
    assert p1["never"] == [COS_AID]

    # 3. Adding project_head + cto still keeps never=[COS] only.
    cfg = rh.load_lifecycle_config()
    rh.write_live_state_atomic(paseo_home, enabled=True, enabled_stages=["CtoDesk", "project_head", "cto"], cfg=cfg)
    p2 = rh.build_policy_map(paseo_home=paseo_home, locks_dir=tmp_path / "locks", agents_fn=lambda: agents, claims_fn=lambda _ld: [])
    assert p2["rooms"] == {DESK_AID: {"minutes": 10}, BL_AID: {"minutes": 15}, CTO_AID: {"minutes": 20}}
    assert p2["never"] == [COS_AID]

    # 4. COS stage refused explicitly.
    with pytest.raises(ValueError, match="COS"):
        rh.write_live_state_atomic(paseo_home, enabled=True, enabled_stages=["coo"], cfg=cfg)

    # 5. `switch off` preserves saved_stages and emits Paseo-as-shipped policy (rooms={}, never=[COS]).
    assert rh.main(["switch", "off", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)]) == 0
    st_killed = rh.read_live_state(paseo_home, cfg)
    assert st_killed["kill_switch_active"] is True
    assert st_killed["saved_stages"] == ["CtoDesk", "project_head", "cto"]
    assert st_killed["enabled_stages"] == []
    p3 = rh.build_policy_map(paseo_home=paseo_home, locks_dir=tmp_path / "locks", agents_fn=lambda: agents, claims_fn=lambda _ld: [])
    assert p3["rooms"] == {}
    assert p3["never"] == [COS_AID]


def test_part_b_probe_harness_verifies_lifecycle_and_refuses_real_rooms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    probe_sid = "pr0b0001"
    (locks / f"probe-{probe_sid}.paseo").write_text(DESK_AID, encoding="utf-8")

    # Refuse real CXO/COS/PH rooms.
    for bad_role, bad_proj in (("coo", ""), ("cto", ""), ("project_head", "BlackLiquidity")):
        with pytest.raises(ValueError, match="refused"):
            rh.run_hibernate_probe(probe_sid=probe_sid, probe_role=bad_role, probe_project=bad_proj, locks_dir=locks)

    # Status turns idle on poll 3 before mailbox is drained (0), then drained (1) on poll 4.
    seq = iter([
        {"Id": DESK_AID, "Status": "idle", "SessionId": "conv-1"},
        {"Id": DESK_AID, "Status": "closed", "SessionId": "conv-1"},
        {"Id": DESK_AID, "Status": "idle", "SessionId": "conv-1"},
        {"Id": DESK_AID, "Status": "idle", "SessionId": "conv-1"},
    ])
    rss_seq = iter([320.5, 40.5])
    drain_seq = iter([0, 1])
    tok_seq = iter([1000, 1420])
    sent = []
    wakes = []
    t = [10.0]

    def _clock():
        return t[0]

    def _wake(sid, text, role):
        wakes.append((sid, text, role))
        t[0] += 3.25
        return {"woke": True, "reloaded": True, "agent_id": DESK_AID, "error": None}

    rep = rh.run_hibernate_probe(
        probe_sid=probe_sid,
        probe_role="probe",
        locks_dir=locks,
        inspect_fn=lambda _aid: next(seq),
        rss_mb_fn=lambda _info: next(rss_seq),
        send_letter_fn=lambda r, s, n: sent.append((r, s, n)),
        wake_fn=_wake,
        drain_count_fn=lambda _r, _s, _n: next(drain_seq),
        tokens_fn=lambda _info: next(tok_seq),
        clock_fn=_clock,
        sleep_fn=lambda _dt: None,
    )
    assert rep["verdict"] == "pass"
    assert rep["slept"] is True and rep["woke"] is True
    assert rep["same_agent_id"] is True and rep["same_conversation"] is True
    assert rep["letter_read_once"] is True
    assert rep["ram_freed_mb"] == 280.0
    assert rep["wake_seconds"] == 3.25
    assert rep["tokens_per_wake"] == 420
    assert len(sent) == 1 and len(wakes) == 1


def test_build_policy_bad_config_falls_back_and_keeps_cos(tmp_path: Path) -> None:
    paseo_home = tmp_path / "home"
    paseo_home.mkdir()
    (paseo_home / "org-coo.json").write_text(json.dumps({"agent": COS_AID}), encoding="utf-8")
    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text(":::not-yaml:::[", encoding="utf-8")

    payload = rh.build_policy_map(
        config_path=bad_cfg,
        paseo_home=paseo_home,
        locks_dir=tmp_path / "locks",
        agents_fn=lambda: pytest.fail("should not call paseo on invalid config"),
        claims_fn=lambda _ld: [],
    )
    assert payload == {"version": 1, "default_minutes": 60, "rooms": {}, "never": [COS_AID]}


def test_clamp_minutes_and_tier4_floor() -> None:
    assert rh.clamp_minutes(0) == 5
    assert rh.clamp_minutes(2) == 5
    assert rh.clamp_minutes(15) == 15
    assert rh.clamp_minutes(9999) == 1440
    assert rh.clamp_minutes("bad") is None
    assert rh.clamp_minutes(True) is None


def test_report_reads_rotated_logs_dedupes_and_flags_cos(tmp_path: Path) -> None:
    paseo_home = tmp_path / "home"
    paseo_home.mkdir()
    (paseo_home / "org-coo.json").write_text(json.dumps({"agent": COS_AID}), encoding="utf-8")
    now = datetime(2026, 12, 31, 13, 0, tzinfo=timezone.utc).timestamp()
    t_recent = int((now - 3600) * 1000)
    t_old = int((now - 30 * 3600) * 1000)

    ev_desk = json.dumps({
        "level": 30, "time": t_recent, "agentId": DESK_AID, "provider": "antigravity",
        "sessionId": "s1", "msg": "Collected idle agent runtime",
    })
    ev_old = json.dumps({
        "level": 30, "time": t_old, "agentId": BL_AID, "provider": "win-agy",
        "sessionId": "s2", "msg": "Collected idle agent runtime",
    })
    (paseo_home / "20261231-0407-01-daemon.log").write_text(ev_desk + "\n" + ev_old + "\n", encoding="utf-8")
    ev_policy_old = json.dumps({
        "level": 30, "time": t_old, "msg": "Loaded room lifecycle policy",
        "policyPath": "/opt/mooniex-paseo/home/room-lifecycle.json",
        "rooms": 4, "never": 1, "defaultMinutes": 60,
    })
    ev_policy_new = json.dumps({
        "level": 40, "time": t_recent + 500, "msg": "Room lifecycle policy unavailable; using fallback",
        "policyPath": "/opt/mooniex-paseo/home/room-lifecycle.json",
        "reason": "SyntaxError", "fallback": "last_good", "cosFallbackCount": 1,
    })
    (paseo_home / "daemon.log").write_text(
        ev_desk + "\n" + ev_policy_old + "\n" + ev_policy_new + "\nnot json\n", encoding="utf-8"
    )  # duplicate + policy lines + noise
    (paseo_home / "daemon.log.txt").write_text(ev_old + "\n", encoding="utf-8")  # ignored

    rep = rh.build_daemon_report(paseo_home=paseo_home, since_hours=24, now=now)
    assert rep["log_files"] == ["20261231-0407-01-daemon.log", "daemon.log"]
    assert rep["total_collected"] == 1
    assert rep["cos_collected_count"] == 0
    assert rep["critical_cos_alert"] is False
    assert rep["by_provider"] == {"antigravity": 1}
    assert rep["last_policy_event"]["msg"] == "Room lifecycle policy unavailable; using fallback"
    assert rep["last_policy_event"]["fallback"] == "last_good"
    assert rep["last_policy_event"]["cos_fallback_count"] == 1

    # COS collection must alert and return exit code 1.
    ev_cos = json.dumps({
        "level": 30, "time": t_recent + 1000, "agentId": COS_AID, "provider": "claude",
        "sessionId": "s-cos", "msg": "Collected idle agent runtime",
    })
    (paseo_home / "daemon.log").write_text(ev_cos + "\n", encoding="utf-8")
    assert rh.main(["report", "--paseo-home", str(paseo_home), "--since-hours", "48"]) == 1


def test_patcher_refuses_wrong_sha256_and_never_modifies_file(tmp_path: Path) -> None:
    if not shutil.which("node"):
        pytest.skip("node not installed")
    bad = tmp_path / "index.js"
    bad.write_text("// upgraded Paseo file\n", encoding="utf-8")
    before = hashlib.sha256(bad.read_bytes()).hexdigest()
    r = subprocess.run(
        ["node", str(PATCHER), str(bad), "--versions", str(VERSIONS)],
        capture_output=True, text=True, timeout=15,
    )
    assert r.returncode == 1
    assert "sha256 mismatch" in r.stderr
    assert hashlib.sha256(bad.read_bytes()).hexdigest() == before


@pytest.mark.skipif(not STOCK_INDEX.is_file() or not shutil.which("node"), reason="stock Paseo fixture or node absent")
def test_patched_daemon_cleanup_runtime_behavior(tmp_path: Path) -> None:
    # Copy stock file into a temp tree with stubbed ../../../utils/promise-timeout.js.
    cleanup_dir = tmp_path / "server" / "server" / "agent" / "idle-runtime-cleanup"
    utils_dir = tmp_path / "server" / "utils"
    cleanup_dir.mkdir(parents=True)
    utils_dir.mkdir(parents=True)
    (utils_dir / "promise-timeout.js").write_text("export async function withTimeout(p) { return p; }\n", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")

    target = cleanup_dir / "index.js"
    shutil.copy2(STOCK_INDEX, target)

    # First patch succeeds; second apply is idempotent.
    r1 = subprocess.run(["node", str(PATCHER), str(target), "--versions", str(VERSIONS)], capture_output=True, text=True, timeout=15)
    assert r1.returncode == 0, r1.stderr
    r2 = subprocess.run(["node", str(PATCHER), str(target), "--versions", str(VERSIONS)], capture_output=True, text=True, timeout=15)
    assert r2.returncode == 0 and "already patched" in r2.stdout, (r2.stdout, r2.stderr)

    # Exercise every required rule directly against the patched module in Node:
    # - COS never collected (in never + fallback via org-coo.json on cold corrupt JSON)
    # - 20m / 15m / 10m / 60m unclassified classes
    # - clamp <5 -> 5, >1440 -> 1440
    # - corrupted JSON after good load keeps lastGoodPolicy in memory
    # - existing isProtected and canStopRuntime vetoes preserved
    # - unread hub letters do NOT block collection (no hub reads inside daemon)
    driver = tmp_path / "driver.mjs"
    driver.write_text(f"""
import assert from "node:assert/strict";
import {{ writeFileSync }} from "node:fs";
import {{ join }} from "node:path";
import {{ createIdleRuntimeCleanup }} from {json.dumps(target.as_uri())};

const home = {json.dumps(str(tmp_path / "paseo-home"))};
const policyFile = join(home, "room-lifecycle.json");
const cooFile = join(home, "org-coo.json");
process.env.ORG_PASEO_HOME = home;
process.env.ORG_ROOM_LIFECYCLE_FILE = policyFile;
process.env.ORG_COO_FILE = cooFile;

const {{ mkdirSync }} = await import("node:fs");
mkdirSync(home, {{ recursive: true }});
writeFileSync(cooFile, JSON.stringify({{ agent: "{COS_AID}" }}));
// Cold start with corrupt JSON -> stock 60m + COS still protected via org-coo.json!
writeFileSync(policyFile, "{{broken");

let clock = 0;
function mkRuntime(id, opts = {{}}) {{
  const r = {{
    identity: {{ id }},
    agentId: id,
    parentAgentId: opts.parentAgentId,
    provider: "antigravity",
    sessionId: "sess-" + id,
    lastActivityAt: 0,
    isEligible: () => opts.eligible ?? true,
    canStopRuntime: opts.canStopRuntime,
    closed: false,
    closeIfEligible: async (reval) => {{
      if (!reval()) return false;
      r.closed = true;
      return true;
    }},
  }};
  return r;
}}
const infoLogs = [];
const warnLogs = [];
const noopLog = {{
  debug() {{}},
  info(obj, msg) {{ infoLogs.push({{ ...obj, msg }}); }},
  warn(obj, msg) {{ warnLogs.push({{ ...obj, msg }}); }},
}};

// Phase 1: cold start with bad JSON -> 59m collects nothing; 61m collects unclassified, NOT COS.
const rCos1 = mkRuntime("{COS_AID}");
const rMisc1 = mkRuntime("{MISC_AID}");
const r1All = [rCos1, rMisc1];
const c1 = createIdleRuntimeCleanup({{
  enabled: true,
  runtimes: () => r1All.filter((r) => !r.closed),
  now: () => clock,
  schedule: () => () => {{}},
  logger: noopLog,
}});
clock = 59 * 60000;
assert.equal((await c1.sweep()).collected.length, 0);
clock = 61 * 60000;
const s1 = await c1.sweep();
assert.deepEqual(s1.collected.map(e => e.agentId), ["{MISC_AID}"]);
assert.equal(rCos1.closed, false);
// Warn emitted ONCE across two sweeps (no per-sweep spam).
assert.equal(warnLogs.filter(e => e.msg === "Room lifecycle policy unavailable; using fallback").length, 1);
assert.equal(warnLogs[0].fallback, "stock_60m");
assert.equal(warnLogs[0].cosFallbackCount, 1);

// Phase 2: valid policy with 20 / 15 / 10 / clamp(2->5) / clamp(9999->1440) + vetoes.
clock = 0;
writeFileSync(policyFile, JSON.stringify({{
  version: 1,
  default_minutes: 60,
  rooms: {{
    "{CTO_AID}": {{ minutes: 20 }},
    "{BL_AID}": {{ minutes: 15 }},
    "{DESK_AID}": {{ minutes: 10 }},
    "low-id": {{ minutes: 2 }},
    "high-id": {{ minutes: 9999 }},
  }},
  never: [],
}}));
const rCos2 = mkRuntime("{COS_AID}");
const rCto = mkRuntime("{CTO_AID}");
const rBl = mkRuntime("{BL_AID}");
const rDesk = mkRuntime("{DESK_AID}");
const rLow = mkRuntime("low-id");
const rHigh = mkRuntime("high-id");
const rMisc2 = mkRuntime("{MISC_AID}");
const rPerm = mkRuntime("protected-id");
const rVeto = mkRuntime("veto-id", {{ canStopRuntime: async () => false }});
const r2All = [rCos2, rCto, rBl, rDesk, rLow, rHigh, rMisc2, rPerm, rVeto];
const c2 = createIdleRuntimeCleanup({{
  enabled: true,
  runtimes: () => r2All.filter((r) => !r.closed),
  isProtected: (id) => id === "protected-id",
  now: () => clock,
  schedule: () => () => {{}},
  logger: noopLog,
}});

clock = 4 * 60000;
assert.deepEqual((await c2.sweep()).collected, []);
clock = 5 * 60000;
assert.deepEqual((await c2.sweep()).collected.map(e => e.agentId), ["low-id"]);
clock = 10 * 60000;
assert.deepEqual((await c2.sweep()).collected.map(e => e.agentId), ["{DESK_AID}"]);
// Corrupt the JSON now -> lastGoodPolicy stays in memory (15m and 20m still apply!).
writeFileSync(policyFile, "NOT_JSON");
clock = 15 * 60000;
assert.deepEqual((await c2.sweep()).collected.map(e => e.agentId), ["{BL_AID}"]);
clock = 20 * 60000;
assert.deepEqual((await c2.sweep()).collected.map(e => e.agentId), ["{CTO_AID}"]);
clock = 60 * 60000;
assert.deepEqual((await c2.sweep()).collected.map(e => e.agentId), ["{MISC_AID}"]);
clock = 1439 * 60000;
assert.deepEqual((await c2.sweep()).collected, []);
clock = 1440 * 60000;
assert.deepEqual((await c2.sweep()).collected.map(e => e.agentId), ["high-id"]);
assert.equal(rCos2.closed, false);
assert.equal(rPerm.closed, false);
assert.equal(rVeto.closed, false);
// Info emitted ONCE for valid policy; warn emitted ONCE when corrupted later (fallback=last_good).
const policyInfos = infoLogs.filter(e => e.msg === "Loaded room lifecycle policy");
assert.equal(policyInfos.length, 1);
assert.equal(policyInfos[0].rooms, 5);
assert.equal(policyInfos[0].never, 1);
const c2Warns = warnLogs.filter(e => e.msg === "Room lifecycle policy unavailable; using fallback");
assert.equal(c2Warns.length, 2);
assert.equal(c2Warns[1].fallback, "last_good");
console.log("PATCHED_DAEMON_TESTS_OK");
""", encoding="utf-8")
    r_run = subprocess.run(["node", str(driver)], capture_output=True, text=True, timeout=15)
    assert r_run.returncode == 0 and "PATCHED_DAEMON_TESTS_OK" in r_run.stdout, (r_run.stdout, r_run.stderr)


def test_generated_contabo_unit_and_mac_launcher_set_org_paseo_home(tmp_path: Path) -> None:
    base = tmp_path / "paseo-base"
    base.mkdir()
    sysd = tmp_path / "systemd"
    sysd.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "systemctl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (bin_dir / "systemctl").chmod(0o755)

    # Extract and run contabo.sh host_write_service in isolation (zero host changes).
    contabo_src = ROOT / "scripts" / "paseo" / "contabo.sh"
    contabo_test = f"""
set -euo pipefail
source_body="$(sed -n '/^write_port_lock()/,/^host_running()/p' '{contabo_src}' | sed '$d')"
BASE='{base}'
UNIT='{sysd}/mooniex-paseo.service'
ANCHOR_UNIT='{sysd}/mooniex-tmux-anchor.service'
WAKE_UNIT='{sysd}/mooniex-paseo-wake.service'
PATH_DROPIN='$UNIT.d/path.conf'
NFT_FILE='{base}/port-lock.nft'
NFT_TABLE='mooniex_paseo'
NFT='/usr/sbin/nft'
PORT='6767'
PHONES=('100.64.0.10')
ORG_CODE='{ROOT}'
NODE='{base}/node22/bin/node'
MEMORY_HIGH='2048M'
MEMORY_MAX='2560M'
SWAP_MAX='256M'
ANCHOR_NAME='mooniex-tmux-anchor.service'
WAKE_NAME='mooniex-paseo-wake.service'
UNIT_NAME='mooniex-paseo.service'
service_path() {{ printf '/usr/bin:/bin'; }}
remove_path_dropin() {{ :; }}
PATH='{bin_dir}':"$PATH"
eval "$source_body"
host_write_service
"""
    rc = subprocess.run(["bash", "-c", contabo_test], capture_output=True, text=True, timeout=15)
    assert rc.returncode == 0, rc.stderr
    unit_text = (sysd / "mooniex-paseo.service").read_text(encoding="utf-8")
    wake_text = (sysd / "mooniex-paseo-wake.service").read_text(encoding="utf-8")
    assert f"Environment=ORG_PASEO_HOME={base}/home" in unit_text
    assert wake_text.count(f"Environment=ORG_PASEO_HOME={base}/home") == 1

    # Extract and run mac.sh host_write_service in isolation.
    mac_src = ROOT / "scripts" / "paseo" / "mac.sh"
    mac_test = f"""
set -euo pipefail
source_body="$(sed -n '/^agent_path()/,/^host_running()/p' '{mac_src}' | sed '$d')"
BASE='{base}'
LABEL='com.mooniex.paseo'
NODE='/opt/homebrew/bin/node'
HOME='{tmp_path}'
eval "$source_body"
host_write_service
"""
    rm = subprocess.run(["bash", "-c", mac_test], capture_output=True, text=True, timeout=15)
    assert rm.returncode == 0, rm.stderr
    run_sh = (base / "run.sh").read_text(encoding="utf-8")
    plist = (base / "com.mooniex.paseo.plist").read_text(encoding="utf-8")
    assert f'export ORG_PASEO_HOME="{base}/home"' in run_sh
    assert f"<key>ORG_PASEO_HOME</key><string>{base}/home</string>" in plist


def test_default_paseo_agents_uses_retry_and_raises_typed_error(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    def fake_retry(**kw):
        calls.append(kw)
        return [{"id": CTO_AID, "labels": {"org.role": "cto"}}]

    monkeypatch.setattr(rh.paseo_ph, "_retry_agent_ls", fake_retry)
    rows = rh._default_paseo_agents()
    assert calls == [{"attempts": 2, "timeout": 30}]
    assert rows == [{"id": CTO_AID, "labels": {"org.role": "cto"}}]

    monkeypatch.setattr(rh.paseo_ph, "_retry_agent_ls", lambda **_kw: None)
    with pytest.raises(rh.PaseoUnavailableError, match="paseo agent ls --json failed"):
        rh._default_paseo_agents()


def test_build_policy_keeps_fresh_last_good_file_on_paseo_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import os
    import time

    paseo_home = tmp_path / "home"
    paseo_home.mkdir()
    policy_path = paseo_home / "room-lifecycle.json"
    good_text = json.dumps({"version": 1, "default_minutes": 60, "rooms": {}, "never": [COS_AID]}) + "\n"
    policy_path.write_text(good_text, encoding="utf-8")
    monkeypatch.setattr(rh.paseo_ph, "_retry_agent_ls", lambda **_kw: None)

    rc = rh.main(["build-policy", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)])
    err = capsys.readouterr().err
    assert rc == 0
    assert err.count("WARN:") == 1
    assert "keeping last known good" in err
    assert policy_path.read_text(encoding="utf-8") == good_text

    # Missing file -> non-zero
    missing_home = tmp_path / "missing-home"
    missing_home.mkdir()
    assert rh.main(["build-policy", "--paseo-home", str(missing_home), "--state-dir", str(tmp_path)]) == 1

    # Stale (>= 30 min) -> non-zero
    old_ts = time.time() - 1805.0
    os.utime(policy_path, (old_ts, old_ts))
    assert rh.main(["build-policy", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)]) == 1

    # Invalid JSON / wrong schema -> non-zero even when fresh
    policy_path.write_text("{broken", encoding="utf-8")
    assert rh.main(["build-policy", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)]) == 1
    policy_path.write_text(json.dumps({"version": 1, "rooms": []}), encoding="utf-8")
    assert rh.main(["build-policy", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)]) == 1

    # Symlink to a fresh valid file -> refused (non-zero)
    target = tmp_path / "real-policy.json"
    target.write_text(good_text, encoding="utf-8")
    policy_path.unlink()
    policy_path.symlink_to(target)
    assert rh.main(["build-policy", "--paseo-home", str(paseo_home), "--state-dir", str(tmp_path)]) == 1


def test_org_room_lifecycle_map_service_headroom() -> None:
    unit = (ROOT / "deploy" / "systemd" / "org-room-lifecycle-map.service").read_text(encoding="utf-8")
    assert "MemoryMax=256M" in unit
    assert "MemoryMax=128M" not in unit
    assert "TimeoutStartSec=90s" in unit
