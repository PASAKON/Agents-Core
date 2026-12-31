"""Design synthetic voices on ElevenLabs from a text description, stopping at its own credit cap
(--max-credits): a declared spend tool for Run Inbox script cards (config/spend-tools.txt).

One audition = one POST /v1/text-to-voice/design = three preview clips. ElevenLabs charges the preview
text once per call, 1 character = 1 credit, and that is the price checked against the cap before the
call. No reference audio is ever sent, so this tool cannot clone a person.

Key handling, the ledger, the .sent lock and the work-folder check are those of tools/elevenlabs_tts.py.

Job JSON: {"model_id": "eleven_ttv_v3", "auditions": [{"id", "voice_description", "text", "seed"?}, ...]}
Output per audition: <id>_p1.mp3 .. <id>_p3.mp3 and <id>.json, which holds each preview's
generated_voice_id (needed later to keep the chosen voice).

Usage:
  python3 tools/elevenlabs_voice_design.py --job /opt/MoonieXHQ/Work/<job>/spec.json \
    --job-sha256 <64-hex> --out-dir /opt/MoonieXHQ/Work/<job>/audio --max-credits 3000 [--dry-run]

Exit: 0 every audition saved or skipped · 1 a call failed or an orphan .sent lock was found ·
      2 bad job, sha256 mismatch, ledger or arguments · 3 stopped before the cap · 4 no key
"""
from __future__ import annotations

import argparse
import base64
import binascii
import fcntl
import hashlib
import http.client
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import elevenlabs_tts as el  # noqa: E402

API_URL = "https://api.elevenlabs.io/v1/text-to-voice/design?output_format=mp3_44100_128"
ALLOWED_MODELS = frozenset({"eleven_ttv_v3", "eleven_ttv_v4"})
MAX_AUDITIONS = 12
MAX_PREVIEWS = 5
TEXT_LEN = (100, 1000)
DESC_LEN = (20, 1000)
MAX_SEED = 2147483647


def load_job(job_path: Path, expected_sha256: str) -> dict:
    """Check the raw bytes against the sha256 before parsing, then validate every field we send."""
    if not el.SHA256_RE.fullmatch(expected_sha256):
        raise el.JobError("--job-sha256 must be 64 lowercase hex characters")
    try:
        raw = job_path.read_bytes()
    except OSError as exc:
        raise el.JobError(f"cannot read job file ({exc.__class__.__name__})") from None
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_sha256:
        raise el.JobError(f"job sha256 mismatch: got {actual}, expected {expected_sha256}")
    try:
        spec = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise el.JobError(f"invalid job JSON ({exc.__class__.__name__})") from None
    if not isinstance(spec, dict):
        raise el.JobError("job JSON must be an object")
    model = spec.get("model_id")
    if not isinstance(model, str) or model not in ALLOWED_MODELS:
        raise el.JobError(f"model_id must be one of {sorted(ALLOWED_MODELS)}")
    rows = spec.get("auditions")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_AUDITIONS:
        raise el.JobError(f"auditions must be a list of 1 to {MAX_AUDITIONS} items")
    seen: set[str] = set()
    out = []
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise el.JobError(f"audition {n} must be an object")
        aid = row.get("id")
        if not isinstance(aid, str) or not el.CHUNK_ID_RE.fullmatch(aid) or aid in seen:
            raise el.JobError(f"audition {n}: id must be unique and match {el.CHUNK_ID_RE.pattern}")
        seen.add(aid)
        for field, (lo, hi) in (("text", TEXT_LEN), ("voice_description", DESC_LEN)):
            val = row.get(field)
            if not isinstance(val, str) or not lo <= len(val) <= hi or not val.strip():
                raise el.JobError(f"audition {aid}: {field} must be {lo} to {hi} characters")
        seed = row.get("seed")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= MAX_SEED):
            raise el.JobError(f"audition {aid}: seed must be an integer from 0 to {MAX_SEED}")
        out.append({"id": aid, "text": row["text"], "voice_description": row["voice_description"],
                    "seed": seed, "credits": len(row["text"])})
    return {"model": model, "auditions": out}


def post_design(key: str, payload: dict) -> tuple[list[dict], int]:
    """One call, no redirects. Returns the decoded previews and the cost the server reported (0 = none)."""
    req = urllib.request.Request(
        API_URL, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"}, method="POST")
    req.add_unredirected_header("xi-api-key", key)
    try:
        with el._http_open(req, timeout=180) as resp:
            cost = str(resp.headers.get("character-cost") or "").strip()
            data = resp.read(el.MAX_AUDIO + 1)
    except urllib.error.HTTPError as exc:
        body = exc.read(el.MAX_ERROR).decode("utf-8", errors="replace").replace(key, "<redacted>")
        raise el.ElevenError(exc.code, body[:300]) from None
    if len(data) > el.MAX_AUDIO:
        raise el.ElevenError(0, f"answer larger than {el.MAX_AUDIO} bytes")
    try:
        previews = json.loads(data)["previews"]
        if not isinstance(previews, list) or not 1 <= len(previews) <= MAX_PREVIEWS:
            raise ValueError
        out = []
        for p in previews:
            audio = base64.b64decode(p["audio_base_64"], validate=True)
            vid = p["generated_voice_id"]
            if not audio or not isinstance(vid, str) or not el.VOICE_ID_RE.fullmatch(vid):
                raise ValueError
            out.append({"audio": audio, "voice_id": vid, "secs": p.get("duration_secs")})
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise el.ElevenError(0, "answer holds no usable previews") from None
    return out, int(cost) if cost.isascii() and cost.isdigit() else 0


def save(out_dir: Path, aid: str, model: str, previews: list[dict]) -> list[str]:
    """Clips first, <id>.json last: the json is the proof that the audition is complete."""
    rows = []
    for n, p in enumerate(previews, 1):
        path = out_dir / f"{aid}_p{n}.mp3"
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(p["audio"])
        tmp.replace(path)
        rows.append({"file": path.name, "generated_voice_id": p["voice_id"], "duration_secs": p["secs"],
                     "md5": hashlib.md5(p["audio"]).hexdigest()})
    meta = out_dir / f"{aid}.json"
    tmp = meta.with_name(meta.name + ".part")
    tmp.write_text(json.dumps({"id": aid, "model": model, "previews": rows}, indent=1), encoding="utf-8")
    tmp.replace(meta)
    return [r["file"] for r in rows]


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("--job", required=True, help="Absolute path to the job JSON under /opt/MoonieXHQ/Work/")
    ap.add_argument("--job-sha256", required=True, help="Expected SHA-256 of the raw job bytes")
    ap.add_argument("--out-dir", required=True, help="Output directory under /opt/MoonieXHQ/Work/")
    ap.add_argument("--max-credits", required=True, type=el.cap_number,
                    help="Stop before spending more than this many credits")
    ap.add_argument("--dry-run", action="store_true", help="Price the job; call nothing, write nothing")
    return ap


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    ap = _build_parser()
    args = ap.parse_args(raw_argv)
    if sum(v.split("=", 1)[0] == "--max-credits" for v in raw_argv) != 1:
        ap.error("--max-credits must occur exactly once")
    cap, fmt = args.max_credits, el._format_cap
    try:
        job_path = el.under_work(args.job, "--job")
        out_dir = el.under_work(args.out_dir, "--out-dir")
        job = load_job(job_path, args.job_sha256)
    except el.JobError as exc:
        print(f"bad job: {exc}", file=sys.stderr)
        return el.EXIT_BAD
    model, rows = job["model"], job["auditions"]
    led = el.ledger_path(job_path)

    if args.dry_run and not led.exists():
        lf, spent = None, 0.0
    else:
        lf = open(led, "r" if args.dry_run else "a+", encoding="utf-8")
        try:
            if not args.dry_run:
                fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            spent = el.ledger_spent(lf)
        except BlockingIOError:
            print("another run of this job holds its ledger", file=sys.stderr)
            lf.close()
            return el.EXIT_BAD
        except el.JobError as exc:
            print(f"bad ledger: {exc}", file=sys.stderr)
            lf.close()
            return el.EXIT_BAD
    print(f"{model}: {len(rows)} auditions, {sum(r['credits'] for r in rows)} credits; "
          f"ledger {fmt(spent)}; cap {fmt(cap)}", flush=True)

    if args.dry_run:
        if lf:
            lf.close()
        for r in rows:
            if (out_dir / f"{r['id']}.json").is_file():
                print(f"skip {r['id']}: already saved")
                continue
            if spent + r["credits"] > cap:
                print(f"spend cap reached: {fmt(spent)} of {fmt(cap)} credits")
                return el.EXIT_CAP
            spent += r["credits"]
            print(f"dry run: {r['id']} {r['credits']} credits, total {fmt(spent)}")
        print(f"DRY_RUN_OK: total {fmt(spent)} of {fmt(cap)} credits")
        return el.EXIT_OK

    key = el.fetch_key()
    if not key:
        lf.close()
        return el.EXIT_KEY
    saved = skipped = fails = server_errors = 0
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for r in rows:
            aid, price = r["id"], r["credits"]
            if (out_dir / f"{aid}.json").is_file():
                skipped += 1
                print(f"skip {aid}: already saved", flush=True)
                continue
            lock = out_dir / f"{aid}.sent"
            if lock.exists():
                fails += 1
                print(f"FAIL {aid}: orphan {lock.name}, the call may have been billed; refusing to send it twice", flush=True)
                return el.EXIT_FAIL
            if spent + price > cap:
                print(f"spend cap reached: {fmt(spent)} of {fmt(cap)} credits", flush=True)
                return el.EXIT_CAP
            try:
                hold = el._open_spend_reservation(price, episode_id=job_path.stem)
            except Exception as exc:  # noqa: BLE001 -- any refusal of the gate means no call
                print(f"spend gate refused {aid}: {exc}", flush=True)
                return el.EXIT_CAP
            spent += price
            el.write_row(lf, {"what": "attempt", "id": aid, "model": model, "credits": price})
            try:
                el._create_sent_lock(lock)
            except FileExistsError:
                if hold is not None:
                    hold.release()
                fails += 1
                print(f"FAIL {aid}: {lock.name} already exists; refusing to send it twice", flush=True)
                return el.EXIT_FAIL
            payload = {"model_id": model, "voice_description": r["voice_description"], "text": r["text"]}
            if r["seed"] is not None:
                payload["seed"] = r["seed"]
            try:
                previews, reported = post_design(key, payload)
            except (el.ElevenError, OSError, ValueError, http.client.HTTPException) as exc:
                code = getattr(exc, "code", None)
                if hold is not None:
                    hold.settle(price)
                el.write_row(lf, {"what": "result", "id": aid, "ok": False, "code": code or exc.__class__.__name__})
                print(f"FAIL {aid}: {str(exc).replace(key, '<redacted>')[:300]}", flush=True)
                fails += 1
                if code in (401, 403):
                    print("key or account refused; stopping the job", flush=True)
                    return el.EXIT_FAIL
                server_errors = server_errors + 1 if (code or 0) >= 500 else 0
                if server_errors >= el.MAX_SERVER_ERRORS:
                    print(f"{server_errors} server errors in a row; stopping the job", flush=True)
                    return el.EXIT_FAIL
                continue
            extra = max(0, reported - price)
            spent += extra
            if hold is not None:
                hold.settle(price + extra)
            # The cost is on disk before the clips, so a full disk cannot hide a charge.
            el.write_row(lf, {"what": "result", "id": aid, "ok": True, "previews": len(previews),
                              "character_cost": reported, **({"extra_credits": extra} if extra else {})})
            files = save(out_dir, aid, model, previews)
            saved += 1
            server_errors = 0
            print(f"saved {aid}: {', '.join(files)}, {price + extra} credits", flush=True)
    finally:
        print(f"done: {saved} saved, {skipped} skipped, {fails} failed; "
              f"spent {fmt(spent)} of {fmt(cap)} credits; ledger {led}", flush=True)
        lf.close()
    return el.EXIT_FAIL if fails else el.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
