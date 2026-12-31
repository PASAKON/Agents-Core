#!/usr/bin/env node
// Patches Paseo 0.22.4 idle-runtime-cleanup/index.js ONLY (#186 Part A).
// Verifies the pinned stock SHA-256 before writing; refuses any unexpected file
// (for example after a Paseo upgrade). Idempotent when already patched.
//
// Usage:
//   node scripts/paseo/apply-idle-patch.mjs <target-index.js> [--versions <versions.conf>] [--check] [--print-patched-sha]
import { createHash } from "node:crypto";
import { readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));

function sha256(buf) {
    return createHash("sha256").update(buf).digest("hex");
}

function readConf(path) {
    const out = {};
    for (const line of readFileSync(path, "utf8").split(/\r?\n/)) {
        const trimmed = line.trim();
        if (!trimmed || trimmed.startsWith("#"))
            continue;
        const idx = trimmed.indexOf("=");
        if (idx > 0)
            out[trimmed.slice(0, idx).trim()] = trimmed.slice(idx + 1).trim();
    }
    return out;
}

const REPLACEMENTS = [
    [
        `import { withTimeout } from "../../../utils/promise-timeout.js";\nconst IDLE_PERIOD_MS = 60 * 60000;`,
        `import { readFileSync } from "node:fs";\n` +
        `import { homedir } from "node:os";\n` +
        `import { dirname, join } from "node:path";\n` +
        `import { withTimeout } from "../../../utils/promise-timeout.js";\n` +
        `const IDLE_PERIOD_MS = 60 * 60000;\n` +
        `const MIN_IDLE_MINUTES = 5;\n` +
        `const MAX_IDLE_MINUTES = 1440;\n` +
        `function lifecyclePolicyPath() {\n` +
        `    return (process.env.ORG_ROOM_LIFECYCLE_FILE ||\n` +
        `        join(process.env.ORG_PASEO_HOME || join(homedir(), ".local", "share", "mooniex-paseo", "home"), "room-lifecycle.json"));\n` +
        `}\n` +
        `function clampMinutes(value) {\n` +
        `    if (typeof value !== "number" || !Number.isFinite(value))\n` +
        `        return null;\n` +
        `    return Math.min(MAX_IDLE_MINUTES, Math.max(MIN_IDLE_MINUTES, Math.round(value)));\n` +
        `}\n` +
        `function readCosFallback(policyPath) {\n` +
        `    const out = new Set();\n` +
        `    try {\n` +
        `        const cooPath = process.env.ORG_COO_FILE || join(dirname(policyPath), "org-coo.json");\n` +
        `        const parsed = JSON.parse(readFileSync(cooPath, "utf8"));\n` +
        `        if (parsed && typeof parsed.agent === "string" && parsed.agent.trim())\n` +
        `            out.add(parsed.agent.trim());\n` +
        `    }\n` +
        `    catch { }\n` +
        `    return out;\n` +
        `}\n` +
        `function parseLifecyclePolicy(raw, policyPath) {\n` +
        `    if (!raw || typeof raw !== "object" || raw.version !== 1)\n` +
        `        return null;\n` +
        `    const defaultMin = clampMinutes(raw.default_minutes) ?? 60;\n` +
        `    const roomsMs = new Map();\n` +
        `    if (raw.rooms !== undefined) {\n` +
        `        if (!raw.rooms || typeof raw.rooms !== "object" || Array.isArray(raw.rooms))\n` +
        `            return null;\n` +
        `        for (const [id, entry] of Object.entries(raw.rooms)) {\n` +
        `            if (!id || !entry || typeof entry !== "object")\n` +
        `                continue;\n` +
        `            const m = clampMinutes(entry.minutes);\n` +
        `            if (m !== null)\n` +
        `                roomsMs.set(id, m * 60000);\n` +
        `        }\n` +
        `    }\n` +
        `    const never = readCosFallback(policyPath);\n` +
        `    if (raw.never !== undefined) {\n` +
        `        if (!Array.isArray(raw.never))\n` +
        `            return null;\n` +
        `        for (const id of raw.never) {\n` +
        `            if (typeof id === "string" && id.trim())\n` +
        `                never.add(id.trim());\n` +
        `        }\n` +
        `    }\n` +
        `    return { defaultMs: defaultMin * 60000, roomsMs, never };\n` +
        `}`,
    ],
    [
        `    const isProtected = options.isProtected ?? (() => false);\n    const now = options.now ?? Date.now;`,
        `    const isProtected = options.isProtected ?? (() => false);\n` +
        `    const now = options.now ?? Date.now;\n` +
        `    let lastGoodPolicy = null;\n` +
        `    let lastPolicyLogKey = "";\n` +
        `    function loadLifecyclePolicy() {\n` +
        `        const policyPath = lifecyclePolicyPath();\n` +
        `        let reason = "invalid_policy";\n` +
        `        try {\n` +
        `            const parsed = JSON.parse(readFileSync(policyPath, "utf8"));\n` +
        `            const validated = parseLifecyclePolicy(parsed, policyPath);\n` +
        `            if (validated) {\n` +
        `                lastGoodPolicy = validated;\n` +
        `                const defaultMinutes = validated.defaultMs / 60000;\n` +
        `                const sig = \`ok:\${policyPath}:\${validated.roomsMs.size}:\${validated.never.size}:\${defaultMinutes}\`;\n` +
        `                if (sig !== lastPolicyLogKey) {\n` +
        `                    lastPolicyLogKey = sig;\n` +
        `                    options.logger.info({ policyPath, rooms: validated.roomsMs.size, never: validated.never.size, defaultMinutes }, "Loaded room lifecycle policy");\n` +
        `                }\n` +
        `                return validated;\n` +
        `            }\n` +
        `        }\n` +
        `        catch (err) {\n` +
        `            reason = (err && typeof err === "object" && "code" in err && err.code) ? String(err.code) : (err instanceof Error ? err.name : "read_error");\n` +
        `        }\n` +
        `        const fallback = lastGoodPolicy ?? { defaultMs: IDLE_PERIOD_MS, roomsMs: new Map(), never: readCosFallback(policyPath) };\n` +
        `        const mode = lastGoodPolicy ? "last_good" : "stock_60m";\n` +
        `        const sig = \`err:\${policyPath}:\${reason}:\${mode}:\${fallback.never.size}\`;\n` +
        `        if (sig !== lastPolicyLogKey) {\n` +
        `            lastPolicyLogKey = sig;\n` +
        `            options.logger.warn({ policyPath, reason, fallback: mode, cosFallbackCount: fallback.never.size }, "Room lifecycle policy unavailable; using fallback");\n` +
        `        }\n` +
        `        return fallback;\n` +
        `    }`,
    ],
    [
        `    function baselineAllows(family) {\n        return family.every((runtime) => runtime.isEligible() && !isProtected(runtime.agentId));\n    }`,
        `    function baselineAllows(family, policy) {\n        return family.every((runtime) => runtime.isEligible() && !isProtected(runtime.agentId) && !policy.never.has(runtime.agentId));\n    }`,
    ],
    [
        `        const runtimes = options.runtimes();\n        const blocks = new Map();`,
        `        const runtimes = options.runtimes();\n        const policy = loadLifecyclePolicy();\n        const blocks = new Map();`,
    ],
    [
        `                const { veto, failure } = baselineAllows(family)`,
        `                const { veto, failure } = baselineAllows(family, policy)`,
    ],
    [
        `                if (timestamp - idleSince < IDLE_PERIOD_MS)\n                    continue;`,
        `                const idleMs = policy.roomsMs.get(runtime.agentId) ?? policy.defaultMs;\n                if (timestamp - idleSince < idleMs)\n                    continue;`,
    ],
    [
        `                        baselineAllows(family));`,
        `                        baselineAllows(family, policy));`,
    ],
];

export function applyPatchText(stockText) {
    let out = stockText;
    for (const [needle, repl] of REPLACEMENTS) {
        const first = out.indexOf(needle);
        if (first === -1)
            throw new Error(`anchor not found: ${needle.slice(0, 60)}`);
        if (out.indexOf(needle, first + needle.length) !== -1)
            throw new Error(`anchor matched multiple times: ${needle.slice(0, 60)}`);
        out = out.slice(0, first) + repl + out.slice(first + needle.length);
    }
    return out;
}

function main(argv) {
    let target = "";
    let versionsPath = join(HERE, "versions.conf");
    let checkOnly = false;
    let printPatchedSha = false;
    for (let i = 0; i < argv.length; i++) {
        const arg = argv[i];
        if (arg === "--versions") {
            versionsPath = argv[++i];
        }
        else if (arg === "--check") {
            checkOnly = true;
        }
        else if (arg === "--print-patched-sha") {
            printPatchedSha = true;
        }
        else if (!target) {
            target = arg;
        }
        else {
            throw new Error(`unexpected arg: ${arg}`);
        }
    }
    if (!target) {
        console.error("usage: node scripts/paseo/apply-idle-patch.mjs <index.js> [--versions <versions.conf>] [--check] [--print-patched-sha]");
        return 2;
    }
    const conf = readConf(versionsPath);
    const wantStock = conf.IDLE_CLEANUP_SHA256_STOCK;
    const wantPatched = conf.IDLE_CLEANUP_SHA256_PATCHED;
    if (!wantStock) {
        console.error("REFUSED: IDLE_CLEANUP_SHA256_STOCK missing from versions.conf");
        return 1;
    }
    const targetPath = resolve(target);
    const rawBuf = readFileSync(targetPath);
    const currentHash = sha256(rawBuf);
    if (printPatchedSha) {
        if (currentHash !== wantStock) {
            console.error(`REFUSED: target sha256 ${currentHash} != pinned stock ${wantStock}`);
            return 1;
        }
        const patched = applyPatchText(rawBuf.toString("utf8"));
        console.log(sha256(Buffer.from(patched, "utf8")));
        return 0;
    }
    if (wantPatched && currentHash === wantPatched) {
        console.log(`idle-runtime-cleanup: already patched (${currentHash})`);
        return 0;
    }
    if (currentHash !== wantStock) {
        console.error(`REFUSED: idle-runtime-cleanup/index.js sha256 mismatch (got ${currentHash}, expected stock ${wantStock}); Paseo may have upgraded — refusing to patch`);
        return 1;
    }
    const patchedText = applyPatchText(rawBuf.toString("utf8"));
    const patchedBuf = Buffer.from(patchedText, "utf8");
    const patchedHash = sha256(patchedBuf);
    if (wantPatched && patchedHash !== wantPatched) {
        console.error(`REFUSED: patched sha256 ${patchedHash} != pinned ${wantPatched}`);
        return 1;
    }
    if (checkOnly) {
        console.log(`idle-runtime-cleanup: stock sha256 OK, would patch to ${patchedHash}`);
        return 0;
    }
    const tmpPath = join(dirname(targetPath), `.index.js.tmp.${process.pid}`);
    writeFileSync(tmpPath, patchedBuf);
    renameSync(tmpPath, targetPath);
    console.log(`idle-runtime-cleanup: patched (${currentHash} -> ${patchedHash})`);
    return 0;
}

if (resolve(process.argv[1] || "") === fileURLToPath(import.meta.url)) {
    process.exit(main(process.argv.slice(2)));
}
