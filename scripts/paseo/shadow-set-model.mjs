#!/usr/bin/env node
/**
 * Fixed-argument helper to switch an idle Mac Paseo room's provider/model/thinking
 * using @getpaseo/client installed beside the Paseo CLI that tools/paseo_ph.py uses.
 *
 * Usage:
 *   node scripts/paseo/shadow-set-model.mjs <room_id> <provider> <model_id> <effort> [--cli <paseo_cli>]
 *
 * Fails closed: refuses (exit 2) if arguments are invalid or @getpaseo/client is missing.
 */
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOM_RE = /^[0-9a-f]{8}$/;
const PROVIDERS = new Set(["claude", "codex", "antigravity"]);
const MODEL_RE = /^[A-Za-z0-9._:/\[\]-]{1,80}$/;
const EFFORTS = new Set(["default", "low", "medium", "high", "xhigh", "max"]);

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
  const mine = path.join(process.env.HOME || "", ".local/share/mooniex-paseo/home");
  const shared = "/opt/mooniex-paseo/home";
  if (!fs.existsSync(mine) && fs.existsSync(shared)) return shared;
  return mine;
}

function resolveClientPath(cliPath, homeDir) {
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

export function resolveClientEntry(pkg, candDir) {
  let entry = null;
  if (typeof pkg.exports === "string") {
    entry = pkg.exports;
  } else if (pkg.exports && typeof pkg.exports === "object") {
    const rootExp = pkg.exports["."];
    if (typeof rootExp === "string") {
      entry = rootExp;
    } else if (rootExp && typeof rootExp === "object") {
      entry = rootExp.import?.default || rootExp.import || rootExp.default || null;
    }
  }
  if (!entry) entry = pkg.module || pkg.main || null;
  if (!entry) {
    entry = fs.existsSync(path.join(candDir, "dist/index.js")) ? "./dist/index.js" : "./index.js";
  }
  return entry;
}

async function loadClientModule(found) {
  const pkg = JSON.parse(fs.readFileSync(found.pkgPath, "utf8"));
  const req = createRequire(import.meta.url);
  if (
    pkg.type === "module" ||
    typeof pkg.exports === "string" ||
    (pkg.exports && typeof pkg.exports === "object" && (typeof pkg.exports["."] === "string" || pkg.exports["."]?.import))
  ) {
    const entry = resolveClientEntry(pkg, found.cand);
    return await import(pathToFileURL(path.resolve(found.cand, entry)).href);
  }
  return req(found.cand);
}

async function main() {
  const { roomId, provider, modelId, effort, cliPath } = parseArgs(process.argv.slice(2));
  const homeDir = defaultHome();
  const found = resolveClientPath(cliPath, homeDir);
  if (!found) {
    fail("@getpaseo/client not found beside Paseo CLI", 2);
  }

  let mod;
  try {
    mod = await loadClientModule(found);
  } catch (err) {
    fail(`failed to import @getpaseo/client: ${err?.message || err}`, 2);
  }

  const connectFn =
    (typeof mod.connectToDaemon === "function" && mod.connectToDaemon) ||
    (typeof mod.createDaemonClient === "function" && mod.createDaemonClient) ||
    (typeof mod.default?.connectToDaemon === "function" && mod.default.connectToDaemon) ||
    null;
  const ClientCtor = mod.DaemonClient || mod.PaseoClient || mod.default?.DaemonClient || mod.default;
  if (!connectFn && typeof ClientCtor !== "function") {
    fail("@getpaseo/client does not export connectToDaemon or a daemon client constructor", 2);
  }

  const client = connectFn ? await connectFn({ home: homeDir }) : new ClientCtor({ home: homeDir });
  try {
    if (typeof client.connect === "function") await client.connect();
    const agents = typeof client.listAgents === "function" ? await client.listAgents() : null;
    const rows = Array.isArray(agents) ? agents : Array.isArray(agents?.agents) ? agents.agents : [];
    const matches = rows.filter(
      (a) => a && typeof a.id === "string" && a.id.toLowerCase().startsWith(roomId) && !a.archivedAt
    );
    if (matches.length !== 1) {
      fail(`expected exactly 1 active agent for room ${roomId}, found ${matches.length}`, 2);
    }
    const agent = matches[0];
    const currentProvider = String(agent.provider || agent.Provider || "").toLowerCase();
    let switchedProvider = false;
    if (currentProvider && currentProvider !== provider) {
      if (typeof client.switchAgentProvider !== "function") {
        fail("client lacks switchAgentProvider", 2);
      }
      const payload = modelId === "default" ? { provider } : { provider, model: modelId };
      await client.switchAgentProvider(agent.id, payload);
      switchedProvider = true;
    } else if (modelId !== "default") {
      if (typeof client.setAgentModel !== "function") {
        fail("client lacks setAgentModel", 2);
      }
      await client.setAgentModel(agent.id, modelId);
    }
    if (effort !== "default") {
      if (typeof client.setAgentThinkingOption !== "function") {
        fail("client lacks setAgentThinkingOption", 2);
      }
      await client.setAgentThinkingOption(agent.id, effort);
    }
    process.stdout.write(
      JSON.stringify({
        ok: true,
        room_id: roomId,
        provider,
        model: modelId,
        effort,
        switched_provider: switchedProvider,
      }) + "\n"
    );
  } finally {
    if (typeof client.disconnect === "function") {
      await client.disconnect().catch(() => {});
    } else if (typeof client.close === "function") {
      await client.close().catch(() => {});
    }
  }
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  main().catch((err) => fail(err?.message || err, 1));
}
