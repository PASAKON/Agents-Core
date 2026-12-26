"""Unit tests for shadow-set-model.mjs entry resolution (string/object exports)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest


HELPER = Path(__file__).resolve().parents[1] / "scripts" / "paseo" / "shadow-set-model.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_resolve_client_entry_handles_string_and_object_exports(tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.js").write_text("export default {};\n", encoding="utf-8")

    js = f"""
import assert from "node:assert/strict";
import {{ resolveClientEntry }} from {json.dumps(HELPER.as_uri())};

assert.equal(resolveClientEntry({{ exports: "./dist/index.js" }}, {json.dumps(str(tmp_path))}), "./dist/index.js");
assert.equal(resolveClientEntry({{ exports: {{ ".": "./dist/index.js" }} }}, {json.dumps(str(tmp_path))}), "./dist/index.js");
assert.equal(resolveClientEntry({{ exports: {{ ".": {{ import: "./esm/index.js" }} }} }}, {json.dumps(str(tmp_path))}), "./esm/index.js");
assert.equal(resolveClientEntry({{ exports: {{ ".": {{ import: {{ default: "./esm/def.js" }} }} }} }}, {json.dumps(str(tmp_path))}), "./esm/def.js");
assert.equal(resolveClientEntry({{ exports: {{ ".": {{ default: "./lib/def.js" }} }} }}, {json.dumps(str(tmp_path))}), "./lib/def.js");
assert.equal(resolveClientEntry({{ module: "./mod/index.js" }}, {json.dumps(str(tmp_path))}), "./mod/index.js");
assert.equal(resolveClientEntry({{ main: "./cjs/index.js" }}, {json.dumps(str(tmp_path))}), "./cjs/index.js");
assert.equal(resolveClientEntry({{}}, {json.dumps(str(tmp_path))}), "./dist/index.js");
assert.equal(resolveClientEntry({{}}, "/nonexistent-dir-for-test"), "./index.js");
console.log("OK");
"""
    proc = subprocess.run(["node", "--input-type=module", "-e", js], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "OK" in proc.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_resolve_client_entry_matches_real_paseo_package_json() -> None:
    pkg_dir = Path("/opt/mooniex-paseo/app/node_modules/@getpaseo/client")
    pkg_json = pkg_dir / "package.json"
    if not pkg_json.is_file():
        pytest.skip("real @getpaseo/client not installed on this host")
    js = f"""
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {{ resolveClientEntry }} from {json.dumps(HELPER.as_uri())};
const dir = {json.dumps(str(pkg_dir))};
const pkg = JSON.parse(fs.readFileSync(path.join(dir, "package.json"), "utf8"));
const entry = resolveClientEntry(pkg, dir);
assert.ok(fs.existsSync(path.resolve(dir, entry)), "resolved entry missing: " + entry);
console.log(entry);
"""
    proc = subprocess.run(["node", "--input-type=module", "-e", js], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "dist/index.js" in proc.stdout
