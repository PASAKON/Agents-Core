"""News-score bake-off: the 2,034 pre-registered 2026 windows, same prompt as score_windows.py,
scored by 5 OpenRouter models. Resumable (out/<model>.jsonl). Reads OPENROUTER_API_KEY from env
(infisical run); never prints it. Hard caps: per model and $15 total."""
import json, os, sys, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, "/opt/MoonieXHQ/Work/ea-live/eas/news2026")  # MoonieX-ExpertAdvisor live checkout
import make_windows as mw, score_windows as sw
HERE = "/opt/MoonieXHQ/Work/ea-bakeoff"  # raw/ + out/ live outside the repo
MODELS = {  # id: cap USD (about 3x the price-list estimate)
    "deepseek/deepseek-v4.1-flash-1017": 1.2, "z-ai/glm-5.3": 2.0, "anthropic/claude-haiku-5.5": 2.5,
    "openai/gpt-5-mini": 4.0, "google/gemini-2.5-flash-lite": 1.5}
REASON = {"openai/gpt-5-mini": {"effort": "low"}}
TOTAL_CAP = float(sys.argv[sys.argv.index("--max-usd") + 1]) if "--max-usd" in sys.argv else 15.0
KEY = os.environ.get("OPENROUTER_API_KEY", "")
lock = threading.Lock(); spent = {m: 0.0 for m in MODELS}

def call(model, prompt):
    body = {"model": model, "temperature": 0, "max_tokens": 1500, "usage": {"include": True},
            "messages": [{"role": "system", "content": sw.SYSTEM}, {"role": "user", "content": prompt}]}
    if model in REASON: body["reasoning"] = REASON[model]
    req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", json.dumps(body).encode(),
                                 {"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)

def one(model, w, out):
    with lock:
        if spent[model] >= MODELS[model] or sum(spent.values()) >= TOTAL_CAP: return
    prompt = sw.build_prompt(w["titles"])
    for a in range(1, 4):
        try:
            d = call(model, prompt)
            txt = (d["choices"][0]["message"].get("content") or "")
            v = sw.parse_reply(txt); u = d.get("usage") or {}
            row = {"w": w["w"], "valid_from": w["valid_from"], "score": v, "reply": txt.strip()[:80], "attempt": a,
                   "in_tok": u.get("prompt_tokens", 0), "out_tok": u.get("completion_tokens", 0),
                   "cost_usd": float(u.get("cost") or 0)}
            with lock:
                spent[model] += row["cost_usd"]; out.write(json.dumps(row) + "\n"); out.flush()
            if v is not None: return
        except urllib.error.HTTPError as e:
            print(f"{model} {w['w']} http {e.code}", flush=True); time.sleep(3 * a)
        except Exception as e:  # noqa: BLE001
            print(f"{model} {w['w']} {type(e).__name__}", flush=True); time.sleep(3 * a)

def main():
    if not KEY: sys.exit("OPENROUTER_API_KEY missing")
    wins = mw.build(os.path.join(HERE, "raw"))
    if mw.sha(wins) != sw.EXPECT_WINDOWS_SHA: sys.exit("windows sha mismatch")
    for model in MODELS:
        p = os.path.join(HERE, "out", model.replace("/", "__") + ".jsonl")
        done = set()
        if os.path.exists(p):
            for l in open(p):
                r = json.loads(l); spent[model] += r["cost_usd"]
                if r["score"] is not None: done.add(r["w"])
        todo = [w for w in wins if w["w"] not in done]
        print(f"{model}: todo {len(todo)} spent {spent[model]:.3f}", flush=True)
        with open(p, "a") as out, ThreadPoolExecutor(8) as ex:
            list(ex.map(lambda w: one(model, w, out), todo))
        print(f"{model}: done, spent {spent[model]:.3f} USD", flush=True)
    print(f"TOTAL {sum(spent.values()):.3f} USD", flush=True)

def launch():
    """Card entry: re-run this file as --worker under the ClaudeFlow Infisical env, in the background."""
    import subprocess
    cap = sys.argv[sys.argv.index("--max-usd") + 1]
    # Which Infisical project holds OPENROUTER_API_KEY at its root (PLAN.md row 2: ClaudeFlow = Option).
    project = sys.argv[sys.argv.index("--project") + 1] if "--project" in sys.argv else "MoonieX-Option"
    core = "/opt/MoonieXHQ/Agents/Core"
    cmd = ["bash", core + "/scripts/hub/org-python.sh", core + "/tools/infisical_setup.py", "run", project,
           "prod", "--", core + "/.venv/bin/python", "-I", os.path.abspath(__file__), "--worker", "--max-usd", cap]
    subprocess.Popen(cmd, stdout=open(HERE + "/run.log", "w"), stderr=subprocess.STDOUT, start_new_session=True, cwd=HERE)
    time.sleep(25)
    print(open(HERE + "/run.log").read()[-600:])


if __name__ == "__main__":
    main() if "--worker" in sys.argv else launch()
