#!/usr/bin/env node
/**
 * Fixed-argument helper to switch an idle remote (Mac or winbox) Paseo room's provider/model/thinking
 * using @getpaseo/client installed beside the Paseo CLI that tools/paseo_ph.py uses.
 *
 * Usage:
 *   node scripts/paseo/shadow-set-model.mjs <room_id> <provider> <model_id> <effort> [--cli <paseo_cli>]
 *
 * Fails closed: refuses (exit 2) if arguments are invalid or @getpaseo/client is missing.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOM_RE = /^[0-9a-f]{8}$/;
const PROVIDERS = new Set(["claude", "codex", "antigravity"]);
const MODEL_RE = /^[A-Za-z0-9._:/\[\]-]{1,80}$/;
const SWITCH_NOTE = "[ระบบ] เปลี่ยน AI ของห้องนี้แล้ว อ่านบทสนทนาเดิมแล้วตอบสั้นๆ ว่าพร้อม ยังไม่ต้องเริ่มงานใหม่";
// Always named: without a mode a switch to Claude starts with permissions bypassed.
const MODES = { claude: "auto", codex: "auto", antigravity: "default" };
const EFFORTS = new Set(["default", "off", "low", "medium", "high", "xhigh", "max", "ultra", "persistent", "ultracode"]);

function fail(msg, code = 1) {
  process.stdout.write(JSON.stringify({ ok: false, error: String(msg) }) + "\n");
  process.exit(code);
}

function parseArgs(argv) {
  const rest = [];
  let cliPath = process.env.ORG_PASEO_CLI || "";
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--cli" && i + 1 < argv.length) {
      cliPath = argv[i + 1];
      i += 1;
    } else {
      rest.push(argv[i]);
    }
  }
  if (rest.length !== 4) {
    fail("usage: shadow-set-model.mjs <room_id> <provider> <model_id> <effort> [--cli <path>]", 2);
  }
  const [roomId, provider, modelId, effort] = rest;
  if (!ROOM_RE.test(roomId)) fail(`invalid room_id: ${roomId}`, 2);
  if (!PROVIDERS.has(provider)) fail(`invalid provider: ${provider}`, 2);
  if (!MODEL_RE.test(modelId)) fail(`invalid model_id: ${modelId}`, 2);
  if (!EFFORTS.has(effort)) fail(`invalid effort: ${effort}`, 2);
  return { roomId, provider, modelId, effort, cliPath };
}

function defaultHome() {
  if (process.env.ORG_PASEO_HOME) return process.env.ORG_PASEO_HOME;
  if (process.platform === "win32") {
    // Same rule as tools/paseo_ph.py home() on Windows.
    const local = process.env.LOCALAPPDATA || path.join(process.env.USERPROFILE || "", "AppData", "Local");
    return path.join(local, "mooniex-paseo", "home");
  }
  const mine = path.join(process.env.HOME || "", ".local/share/mooniex-paseo/home");
  const shared = "/opt/mooniex-paseo/home";
  if (!fs.existsSync(mine) && fs.existsSync(shared)) return shared;
  return mine;
}

export function resolveClientPath(cliPath, homeDir) {
  const effectiveCli = cliPath || path.join(path.dirname(homeDir), "app/node_modules/.bin/paseo");
  const candidates = [];
  const baseDirs = [];
  if (effectiveCli) {
    baseDirs.push(path.dirname(effectiveCli));
    try {
      const real = fs.realpathSync(effectiveCli);
      baseDirs.push(path.dirname(real));
    } catch {
      // Missing CLI symlink is handled by candidate check below.
    }
  }
  for (const dir of baseDirs) {
    candidates.push(path.resolve(dir, "..", "@getpaseo", "client"));
    // Windows runs the CLI at @getpaseo/cli/bin/paseo itself (no .bin symlink): the client is its sibling.
    candidates.push(path.resolve(dir, "..", "..", "client"));
    candidates.push(path.resolve(dir, "..", "..", "@getpaseo", "client"));
    candidates.push(path.resolve(dir, "..", "node_modules", "@getpaseo", "client"));
    candidates.push(path.resolve(dir, "..", "..", "node_modules", "@getpaseo", "client"));
  }
  const seen = new Set();
  for (const cand of candidates) {
    if (seen.has(cand)) continue;
    seen.add(cand);
    const pkgPath = path.join(cand, "package.json");
    if (fs.existsSync(pkgPath)) {
      return { cand, pkgPath };
    }
  }
  return null;
}

/** The file behind one public export of a package that is installed beside the client. */
function exportFile(pkgDir, sub) {
  const pkg = JSON.parse(fs.readFileSync(path.join(pkgDir, "package.json"), "utf8"));
  const exp = pkg.exports?.[sub];
  const rel = typeof exp === "string" ? exp : exp?.default || exp?.import;
  if (typeof rel !== "string") throw new Error(`${pkg.name || pkgDir} ${pkg.version || ""} has no export ${sub}`);
  return pathToFileURL(path.resolve(pkgDir, rel)).href;
}

/** Connect as the Paseo CLI does: ask @getpaseo/server where this home's daemon listens, then
 * open a host client from @getpaseo/client/node. The package root exports no daemon client. */
export async function connectDaemon(clientDir, homeDir) {
  const { createHostClient } = await import(exportFile(clientDir, "./node"));
  const { waitForDaemonReady } = await import(exportFile(path.join(clientDir, "..", "server"), "./daemon-files"));
  const ready = await waitForDaemonReady(homeDir, { timeoutMs: 10000 });
  const client = createHostClient(ready.ownerEndpoint ?? ready.listen, {
    clientId: `org-set-model-${process.pid}`,
    clientType: "cli",
    connectTimeoutMs: 10000,
    reconnect: { enabled: false },
  });
  try {
    await client.connect();
  } catch (err) {
    await client.close().catch(() => {});
    throw err;
  }
  return client;
}

/** Point one agent at provider/model/effort. Another provider needs a message to start on. */
export async function applyModel(client, agent, { provider, modelId, effort }) {
  const model = modelId === "default" ? null : modelId;
  const thinking = effort === "default" ? null : effort;
  if (String(agent.provider || "").toLowerCase() !== provider) {
    await client.switchAgentProvider(agent.id, {
      provider,
      modeId: MODES[provider],
      ...(model ? { model } : {}),
      ...(thinking ? { thinkingOptionId: thinking } : {}),
      text: SWITCH_NOTE,
    });
    return true;
  }
  if (model) await client.setAgentModel(agent.id, model);
  if (thinking) await client.setAgentThinkingOption(agent.id, thinking);
  return false;
}

async function main() {
  const { roomId, provider, modelId, effort, cliPath } = parseArgs(process.argv.slice(2));
  const homeDir = defaultHome();
  const found = resolveClientPath(cliPath, homeDir);
  if (!found) {
    fail("@getpaseo/client not found beside Paseo CLI", 2);
  }

  let client;
  try {
    client = await connectDaemon(found.cand, homeDir);
  } catch (err) {
    fail(`cannot reach the Paseo daemon: ${err?.message || err}`, 2);
  }
  let result;
  try {
    const rows = [];
    for (let cursor; ; ) {
      const page = await client.fetchAgents({ page: { limit: 200, ...(cursor ? { cursor } : {}) } });
      rows.push(...page.entries.map((e) => e.agent));
      cursor = page.pageInfo?.hasMore ? page.pageInfo.nextCursor : null;
      if (!cursor) break;
    }
    const matches = rows.filter(
      (a) => a && typeof a.id === "string" && a.id.toLowerCase().startsWith(roomId) && !a.archivedAt
    );
    if (matches.length !== 1) throw new Error(`expected exactly 1 active agent for room ${roomId}, found ${matches.length}`);
    const switched = await applyModel(client, matches[0], { provider, modelId, effort });
    result = { ok: true, room_id: roomId, provider, model: modelId, effort, switched_provider: switched };
  } catch (err) {
    result = { ok: false, error: String(err?.message || err) };
  } finally {
    await client.close().catch(() => {});
  }
  process.stdout.write(JSON.stringify(result) + "\n");
  process.exit(result.ok ? 0 : 1);
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  main().catch((err) => fail(err?.message || err, 1));
}
