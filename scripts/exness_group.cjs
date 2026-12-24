// Exness partner rebate groups: read a group's ports, or add ports to a group. Runs from the ClaudeFlow folder, which holds the
// sign-in. Prints one JSON line for tools/exness_group_bind.py; that tool decides, this file only carries it out.
//   list <group id> [...]          every port in these groups, and each group's type
//   add <group id> <port> [...]    POST the ports to the group
require(process.cwd() + "/node_modules/dotenv").config({ quiet: true });
const B = "https://my.exnessaffiliates.com/api/", [verb, ...args] = process.argv.slice(2);
const out = (o, code) => { process.stdout.write(JSON.stringify(o) + "\n"); process.exitCode = code; };
const call = (path, opt = {}) => fetch(B + path, { signal: AbortSignal.timeout(20000), ...opt });
(async () => {
  if (!["list", "add"].includes(verb) || !args.length || args.some((x) => !/^\d{3,14}$/.test(x))) return out({ ok: false, error: "bad arguments" }, 2);
  const json = { "Content-Type": "application/json" };
  const a = await call("auth/", { method: "POST", headers: json,
    body: JSON.stringify({ login: process.env.EXNESS_PARTNER_EMAIL, password: process.env.EXNESS_PARTNER_PASSWORD }) });
  if (!a.ok) return out({ ok: false, error: "sign-in http " + a.status }, 1);
  const headers = { ...json, Authorization: "JWT " + (await a.json()).token };
  if (verb === "add") {
    const r = await call("v2/autorebates/groups/" + args[0] + "/clients/", { method: "POST", headers, body: JSON.stringify({ client_account: args.slice(1) }) });
    return out({ ok: r.ok, http: r.status, error: r.ok ? undefined : "add http " + r.status }, r.ok ? 0 : 1);
  }
  const rows = async (path) => {
    const all = [];
    for (let off = 0; off < 5000; off += 100) {
      const r = await call(path + "?limit=100&offset=" + off, { headers });
      if (!r.ok) throw new Error("read http " + r.status);
      const j = await r.json(), page = Array.isArray(j) ? j : j.data || j.results;
      if (!Array.isArray(page)) throw new Error("unexpected answer");
      all.push(...page);
      if (page.length < 100) return all;
    }
    throw new Error("too many rows");
  };
  const types = Object.fromEntries((await rows("v2/autorebates/groups/")).map((g) => [String(g.group_id ?? g.id), String(g.group_type || "")]));
  const groups = {};
  for (const g of args) groups[g] = { type: types[g] || "", ports: (await rows("v2/autorebates/groups/" + g + "/clients/")).map((p) => ({ port: String(p.client_account || ""), uid: String(p.client_uid || "") })) };
  out({ ok: true, groups }, 0);
})().catch((e) => out({ ok: false, error: String(e.message || e.name).slice(0, 80) }, 1));
