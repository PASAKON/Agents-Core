"""shadow-set-model.mjs: finds the Paseo client, connects like the CLI, switches provider/model/effort."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

HELPER = Path(__file__).resolve().parents[1] / "scripts" / "paseo" / "shadow-set-model.mjs"
REAL = Path("/opt/mooniex-paseo/app/node_modules/@getpaseo/client")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _node(body: str) -> str:
    js = f"import assert from 'node:assert/strict';\nimport * as h from {json.dumps(HELPER.as_uri())};\n{body}"
    r = subprocess.run(["node", "--input-type=module", "-e", js], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr or r.stdout
    return r.stdout


def _package(folder: Path, exports: dict[str, str], files: dict[str, str]) -> None:
    folder.mkdir(parents=True)
    (folder / "package.json").write_text(
        json.dumps({"name": folder.name, "type": "module", "exports": {k: {"default": v} for k, v in exports.items()}}))
    for name, text in files.items():
        (folder / name).write_text(text)


def test_finds_the_client_beside_the_windows_cli_and_the_linux_bin(tmp_path: Path) -> None:
    scope = tmp_path / "node_modules" / "@getpaseo"
    _package(scope / "client", {}, {})
    for cli in (scope / "cli" / "bin" / "paseo", tmp_path / "node_modules" / ".bin" / "paseo"):
        cli.parent.mkdir(parents=True)
        cli.write_text("")
        out = _node(f"console.log(h.resolveClientPath({json.dumps(str(cli))}, '/none').cand)")
        assert out.strip() == str(scope / "client")


def test_connects_to_the_address_the_daemon_reports(tmp_path: Path) -> None:
    scope = tmp_path / "@getpaseo"
    _package(scope / "server", {"./daemon-files": "./files.js"},
             {"files.js": "export const waitForDaemonReady = async (home) => ({ listen: 'tcp', ownerEndpoint: home + '/own' });"})
    _package(scope / "client", {"./node": "./node.js"},
             {"node.js": "export const createHostClient = (at, cfg) => ({ at, cfg, connect: async () => {}, close: async () => {} });"})
    _node(f"""
const c = await h.connectDaemon({json.dumps(str(scope / "client"))}, "/home/x");
assert.equal(c.at, "/home/x/own");
assert.equal(c.cfg.clientType, "cli");
assert.equal(c.cfg.reconnect.enabled, false);""")


def test_another_provider_starts_in_the_org_mode_never_bypassed() -> None:
    _node("""
const calls = [];
const client = {
  switchAgentProvider: async (id, o) => calls.push(["switch", id, o]),
  setAgentModel: async (id, m) => calls.push(["model", id, m]),
  setAgentThinkingOption: async (id, t) => calls.push(["thinking", id, t]),
};
const agent = { id: "a1", provider: "antigravity" };
for (const [provider, mode] of [["claude", "auto"], ["codex", "auto"]]) {
  assert.equal(await h.applyModel(client, agent, { provider, modelId: "m", effort: "low" }), true);
  const [kind, id, o] = calls.pop();
  assert.deepEqual([kind, id, o.provider, o.modeId, o.model, o.thinkingOptionId], ["switch", "a1", provider, mode, "m", "low"]);
  assert.ok(o.text);
}
assert.equal(await h.applyModel(client, agent, { provider: "antigravity", modelId: "g", effort: "default" }), false);
assert.deepEqual(calls, [["model", "a1", "g"]]);""")


@pytest.mark.skipif(not (REAL / "package.json").is_file(), reason="Paseo is not installed on this host")
def test_the_installed_paseo_still_has_the_two_exports() -> None:
    _node(f"""
import fs from "node:fs";
for (const [dir, sub] of [["client", "./node"], ["server", "./daemon-files"]]) {{
  const p = JSON.parse(fs.readFileSync({json.dumps(str(REAL.parent))} + "/" + dir + "/package.json", "utf8"));
  assert.ok(p.exports[sub], dir + " " + sub);
}}""")
