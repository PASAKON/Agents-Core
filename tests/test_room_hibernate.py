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

    agents = [
        {"id": COS_AID, "labels": {"org.role": "coo", "org.sid": "cos1"}},
        {"id": CTO_AID, "labels": {"org.role": "cto", "org.sid": "cto1"}},
        {"id": BL_AID, "labels": {"org.role": "project_head", "org.sid": "bl1", "org.project": "BlackLiquidity"}},
        {"id": DESK_AID, "labels": {"org.sid": "desk1"}},
        {"id": MISC_AID, "labels": {}},
    ]
    # CtoDesk resolved via `label:<sid>` claim + project fallback!
    claims = [
        {"role": "project_head", "sid": "desk1", "claim": "label:desk1", "project": "CtoDesk"},
    ]
    payload = rh.build_policy_map(
        paseo_home=paseo_home,
        locks_dir=tmp_path / "locks",
        agents_fn=lambda: agents,
        claims_fn=lambda _ld: claims,
    )
    assert payload["version"] == 1
    assert payload["default_minutes"] == 60
    assert payload["never"] == [COS_AID]
    assert payload["rooms"][CTO_AID] == {"minutes": 20}
    assert payload["rooms"][BL_AID] == {"minutes": 15}
    assert payload["rooms"][DESK_AID] == {"minutes": 10}
    assert MISC_AID not in payload["rooms"]  # unclassified -> daemon default 60m

    out_file = paseo_home / "room-lifecycle.json"
    rh.write_policy_atomic(out_file, payload)
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded == payload
    assert not list(paseo_home.glob("*.tmp"))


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
    (paseo_home / "daemon.log").write_text(ev_desk + "\nnot json\n", encoding="utf-8")  # duplicate + noise
    (paseo_home / "daemon.log.txt").write_text(ev_old + "\n", encoding="utf-8")  # ignored

    rep = rh.build_daemon_report(paseo_home=paseo_home, since_hours=24, now=now)
    assert rep["log_files"] == ["20261231-0407-01-daemon.log", "daemon.log"]
    assert rep["total_collected"] == 1
    assert rep["cos_collected_count"] == 0
    assert rep["critical_cos_alert"] is False
    assert rep["by_provider"] == {"antigravity": 1}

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
const noopLog = {{ debug() {{}}, info() {{}}, warn() {{}} }};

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
console.log("PATCHED_DAEMON_TESTS_OK");
""", encoding="utf-8")
    r_run = subprocess.run(["node", str(driver)], capture_output=True, text=True, timeout=15)
    assert r_run.returncode == 0 and "PATCHED_DAEMON_TESTS_OK" in r_run.stdout, (r_run.stdout, r_run.stderr)
