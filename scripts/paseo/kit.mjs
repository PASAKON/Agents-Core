#!/usr/bin/env node
// Shared logic for scripts/paseo/{mac.sh,contabo.sh,winbox.ps1}. Node built-ins only.
// The daemon password is generated here and only ever leaves through a child's stdin.
import { spawnSync } from "node:child_process";
import { randomInt } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const die = (msg) => {
  process.stderr.write(`paseo-kit: ${msg}\n`);
  process.exit(1);
};
const readJson = (f) => JSON.parse(fs.readFileSync(f, "utf8"));
const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

function writeJson(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  fs.writeFileSync(tmp, `${JSON.stringify(data, null, 2)}\n`, { mode: 0o600 });
  fs.renameSync(tmp, file);
}

function merge(base, over) {
  if (!isObject(base) || !isObject(over)) return over;
  const out = { ...base };
  for (const [k, v] of Object.entries(over)) out[k] = k in base ? merge(base[k], v) : v;
  return out;
}

// The template wins on the keys it names; the password hash and other settings survive a rerun.
function render(template, ip, port, out) {
  if (!/^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}$/.test(ip)) {
    die(`"${ip}" is not a Tailscale IPv4 address`);
  }
  const rendered = JSON.parse(fs.readFileSync(template, "utf8").replaceAll("__LISTEN__", `${ip}:${port}`));
  if (out === "-") return void process.stdout.write(`${JSON.stringify(rendered, null, 2)}\n`);
  writeJson(out, fs.existsSync(out) ? merge(readJson(out), rendered) : rendered);
}

function configProblems(config) {
  const problems = [];
  const daemon = config.daemon ?? {};
  const listen = String(daemon.listen ?? "");
  if (!/^100\.\d+\.\d+\.\d+:\d+$/.test(listen)) problems.push("daemon.listen is not one Tailscale IP:port");
  if (daemon.relay?.enabled !== false) problems.push("relay is not disabled");
  if (!/^\$2[aby]\$\d\d\$/.test(daemon.auth?.password ?? "")) problems.push("no password hash (login not required)");
  if (config.agents?.resumeOnStartup !== false) problems.push("agents.resumeOnStartup is not false");
  if (/api[_-]?key/i.test(JSON.stringify(config.agents?.providers ?? {}))) problems.push("a provider carries an API key");
  return problems;
}

function newPassword() {
  const abc = "abcdefghjkmnpqrstuvwxyz23456789";
  const group = () => Array.from({ length: 5 }, () => abc[randomInt(abc.length)]).join("");
  return Array.from({ length: 4 }, group).join("-");
}

async function loadHasher(app) {
  const root = path.join(app, "node_modules", "@getpaseo", "server");
  const pick = (x) => (typeof x === "string" ? x : pick(x.import ?? x.node ?? x.default));
  const entry = pick(readJson(path.join(root, "package.json")).exports["./auth"]);
  const mod = await import(pathToFileURL(path.join(root, entry)).href);
  return mod.hashDaemonPassword;
}

// sink: "keychain <name>" (macOS) or "command -- argv..." (value on stdin, output discarded).
function deliver(password, sink, rest) {
  const quiet = { stdio: ["pipe", "ignore", "ignore"] };
  if (sink === "keychain") {
    const name = rest[0];
    spawnSync("security", ["-i"], { ...quiet, input: `add-generic-password -U -a ${name} -s ${name} -w ${password}\n` });
    const back = spawnSync("security", ["find-generic-password", "-a", name, "-s", name, "-w"], {
      stdio: ["ignore", "pipe", "ignore"],
    });
    if (String(back.stdout ?? "").trim() !== password) die("the Keychain did not keep the password; config unchanged");
    return;
  }
  if (sink === "command" && rest[0] === "--" && rest.length > 1) {
    const run = spawnSync(rest[1], rest.slice(2), { ...quiet, input: `${password}\n` });
    if (run.status !== 0) die(`the password store command failed (exit ${run.status}); config unchanged`);
    return;
  }
  die("unknown password sink");
}

async function setPassword(configFile, app, sink, rest) {
  if (!fs.existsSync(configFile)) die("render the config first");
  const hash = await loadHasher(app);
  const password = newPassword();
  deliver(password, sink, rest); // store first: a hash nobody can type is useless
  const config = readJson(configFile);
  config.daemon = { ...config.daemon, auth: { ...config.daemon?.auth, password: hash(password) } };
  writeJson(configFile, config);
  process.stdout.write("password stored, hash written to config\n");
}

// Exactly what Paseo's own hasher writes (bcrypt, cost 12).
const BCRYPT = /^\$2[aby]\$12\$[./A-Za-z0-9]{53}$/;

function setHash(configFile, hash) {
  if (!BCRYPT.test(hash ?? "")) die("that is not a bcrypt cost-12 password hash");
  if (!fs.existsSync(configFile)) die("render the config first");
  const config = readJson(configFile);
  config.daemon = { ...config.daemon, auth: { ...config.daemon?.auth, password: hash } };
  writeJson(configFile, config);
  process.stdout.write("password hash written to config\n");
}

// Mac only: a password for another machine. It stays in this Keychain; only the hash is printed.
async function makePassword(app, name, replace) {
  const found = spawnSync("security", ["find-generic-password", "-a", name, "-s", name], { stdio: "ignore" });
  if (found.status === 0 && !replace) die(`Keychain already has ${name}; use --rotate-password to replace it`);
  const hash = await loadHasher(app);
  const password = newPassword();
  deliver(password, "keychain", [name]);
  process.stdout.write(`${hash(password)}\n`);
}

// ---- manifest: what this kit made, so uninstall removes only that ----

const manifestPath = (p) => path.resolve(p);

function manifestAdd(file, entries) {
  const m = readJson(file);
  m.created = [...new Set([...m.created, ...entries.map(manifestPath)])];
  writeJson(file, m);
}

function inside(child, parent) {
  const rel = path.relative(parent, child);
  return rel !== "" && !rel.startsWith("..") && !path.isAbsolute(rel);
}

// Deletes only manifest entries that sit under the base directory or are named with --allow.
function removeFiles(file, args) {
  const keepHome = args.includes("--keep-home");
  const allowed = args.filter((a, i) => args[i - 1] === "--allow").map(manifestPath);
  const m = readJson(file);
  const base = manifestPath(m.base);
  if (manifestPath(path.dirname(file)) !== base) die("manifest does not sit in its own base directory");
  const foreign = m.created.filter((p) => !inside(p, base) && !allowed.includes(p) && p !== base);
  if (foreign.length) die(`manifest names paths this kit never writes, nothing removed: ${foreign.join(", ")}`);
  for (const p of m.created) {
    // Keychain markers stay with the kept password, so a later full uninstall still finds it.
    const kept = p === path.join(base, "home") || (path.dirname(p) === base && path.basename(p).startsWith("keychain-entry"));
    if (p === base || (keepHome && kept)) continue;
    fs.rmSync(p, { recursive: true, force: true });
    process.stdout.write(`removed ${p}\n`);
  }
  if (keepHome) return;
  fs.rmSync(file, { force: true });
  const left = fs.readdirSync(base);
  if (left.length === 0 && m.created.includes(base)) {
    fs.rmdirSync(base);
    process.stdout.write(`removed ${base}\n`);
  } else if (left.length) {
    process.stdout.write(`left in place (not made by this kit): ${left.join(", ")} in ${base}\n`);
  }
}

// ---- Codex adds [projects."<dir>"] trust_level entries to its own config.toml ----

const TRUST_HEADER = /^\[projects\.(?:"((?:[^"\\]|\\.)*)"|'([^']*)')\]\s*$/;
const headerPath = (line) => {
  const m = TRUST_HEADER.exec(line.trim());
  if (!m) return null;
  return m[1] !== undefined ? m[1].replace(/\\(.)/g, "$1") : m[2];
};
const comparable = (p) => (process.platform === "win32" ? p.toLowerCase() : p);

function trustedProjects(toml) {
  if (!fs.existsSync(toml)) return [];
  return fs.readFileSync(toml, "utf8").split(/\r?\n/).map(headerPath).filter((p) => p !== null);
}

function codexSnapshot(file, toml) {
  const m = readJson(file);
  m.codexProjectsBefore ??= trustedProjects(toml); // first install wins on reruns
  writeJson(file, m);
}

// Removes an entry only if it is new since install AND the folder was opened in Paseo.
function codexClean(file, toml, home) {
  const before = readJson(file).codexProjectsBefore;
  const projects = path.join(home, "projects", "projects.json");
  if (!before || !fs.existsSync(toml) || !fs.existsSync(projects)) return;
  const old = new Set(before.map(comparable));
  const opened = new Set(readJson(projects).map((p) => comparable(p.rootPath)));
  const lines = fs.readFileSync(toml, "utf8").split("\n");
  const out = [];
  const removed = [];
  for (let i = 0; i < lines.length; i += 1) {
    const dir = headerPath(lines[i]);
    if (dir === null || old.has(comparable(dir)) || !opened.has(comparable(dir))) {
      out.push(lines[i]);
      continue;
    }
    let end = i + 1;
    while (end < lines.length && !lines[end].trim().startsWith("[")) end += 1;
    const body = lines.slice(i + 1, end).filter((l) => l.trim() !== "");
    if (body.every((l) => /^\s*trust_level\s*=/.test(l))) {
      removed.push(dir);
      i = end - 1;
    } else {
      out.push(lines[i]);
    }
  }
  if (!removed.length) return;
  fs.copyFileSync(toml, `${toml}.paseo-kit.bak`);
  fs.writeFileSync(toml, out.join("\n"));
  for (const dir of removed) process.stdout.write(`removed Codex trust entry for ${dir}\n`);
  process.stdout.write(`previous file kept at ${toml}.paseo-kit.bak\n`);
}

const [command, ...a] = process.argv.slice(2);
switch (command) {
  case "render":
    render(a[0], a[1], a[2], a[3]);
    break;
  case "check-config": {
    if (!fs.existsSync(a[0])) die("no config.json");
    const problems = configProblems(readJson(a[0]));
    if (problems.length) die(`unsafe config, refusing: ${problems.join("; ")}`);
    break;
  }
  case "has-password":
    process.exit(fs.existsSync(a[0]) && readJson(a[0]).daemon?.auth?.password ? 0 : 1);
    break;
  case "set-password":
    await setPassword(a[0], a[1], a[2], a.slice(3));
    break;
  case "set-hash":
    setHash(a[0], a[1]);
    break;
  case "make-password":
    await makePassword(a[0], a[1], a[2] === "--replace");
    break;
  case "manifest-init":
    if (!fs.existsSync(a[0])) writeJson(a[0], { kit: "scripts/paseo", host: a[1], base: manifestPath(a[2]), created: [] });
    break;
  case "manifest-add":
    manifestAdd(a[0], a.slice(1));
    break;
  case "remove-files":
    removeFiles(manifestPath(a[0]), a.slice(1));
    break;
  case "codex-snapshot":
    codexSnapshot(a[0], a[1]);
    break;
  case "codex-clean":
    codexClean(a[0], a[1], a[2]);
    break;
  default:
    die(`unknown command ${command}`);
}
