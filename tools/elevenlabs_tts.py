"""Text to speech on ElevenLabs that stops at its own credit cap (--max-credits):
a declared spend tool for Run Inbox script cards (Console docs/run.md §Spend label,
config/spend-tools.txt).

Prices each chunk at 1 character = 1 ElevenLabs credit before calling the API, across an
explicit model allowlist. Every attempt is fsynced to <job_stem>.ledger.jsonl and guarded
by an exclusive <out_dir>/<id>.sent lock created with O_CREAT | O_EXCL BEFORE the HTTP POST,
so an interrupted request is never double-billed. Standard library only: a script card runs
this file with bare system python3 and starts zero external child processes.

The ElevenLabs key comes from ELEVENLABS_API_KEY_RW in the environment, or, on a Run card,
from Infisical (Agents-Core prod, / then /cmo-media) as this host's machine identity. It is
never printed, sent only to api.elevenlabs.io via an unredirected header, and redirects are
refused.

Usage:
  python3 tools/elevenlabs_tts.py --job /opt/MoonieXHQ/Work/<job>/tts_chunks.json \
    --job-sha256 <64-hex> [--out-dir /opt/MoonieXHQ/Work/<job>/audio] \
    --max-credits 1200 [--dry-run]

Exit: 0 every chunk saved or skipped · 1 a call failed or .sent orphan found ·
      2 bad job, sha256 mismatch, ledger or arguments · 3 stopped before the cap · 4 no key
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = Path("/opt/MoonieXHQ/Work")

ALLOWED_MODELS = frozenset({
    "eleven_v4_turbo",
    "eleven_v4",
    "eleven_v3",
    "eleven_multilingual_v2",
    "eleven_turbo_v2_5",
    "eleven_flash_v2_5",
})
API_BASE = "https://api.elevenlabs.io/v1/text-to-speech/"
KEY_NAME = "ELEVENLABS_API_KEY_RW"
KEY_PROJECT, KEY_ENV = "Agents-Core", "prod"
KEY_PATHS = ("/", "/cmo-media")
# Printable ASCII only: http.client echoes CR/LF headers into error text before redaction.
KEY_RE = re.compile(r"^[!-~]{8,1024}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VOICE_ID_RE = re.compile(r"^[A-Za-z0-9]{10,48}$")
CHUNK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
CAP_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
ALLOWED_VOICE_SETTINGS = frozenset({
    "stability",
    "similarity_boost",
    "style",
    "use_speaker_boost",
    "speed",
})
MAX_CHUNKS = 60
MAX_CHARS_HARD = 5000
MAX_AUDIO = 64 << 20
MAX_ERROR = 1 << 16
MAX_SERVER_ERRORS = 2

EXIT_OK, EXIT_FAIL, EXIT_BAD, EXIT_CAP, EXIT_KEY = 0, 1, 2, 3, 4


def _open_spend_reservation(amount: float, episode_id: str | None = None):
    try:
        import importlib
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        mod = importlib.import_module("lib.spend_gate")
    except ImportError:
        return None
    res = mod.PipeSpendReservation(provider="elevenlabs", unit="credits", amount=amount, episode_id=episode_id)
    res.reserve()
    return res


class JobError(ValueError):
    """Invalid job file, sha256 mismatch, path, ledger, or CLI arguments; nothing spent."""


class ElevenError(Exception):
    def __init__(self, code: int, text: str) -> None:
        super().__init__(f"HTTP {code}: {text}")
        self.code = code


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect so the API key can never leave api.elevenlabs.io."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_http_open = urllib.request.build_opener(_NoRedirects).open


def under_work(p: object, what: str) -> Path:
    """Resolve `p` via realpath and require it to be absolute and strictly under WORK."""
    if not isinstance(p, str) or not os.path.isabs(p):
        raise JobError(f"{what} must be an absolute path")
    real = Path(os.path.realpath(p))
    work_real = Path(os.path.realpath(WORK))
    if work_real not in real.parents:
        raise JobError(f"{what} must be under {WORK}")
    return real


def _validate_voice_settings(raw: object) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise JobError("voice_settings must be an object")
    extra = set(raw) - ALLOWED_VOICE_SETTINGS
    if extra:
        raise JobError(f"unsupported voice_settings keys: {sorted(extra)}")
    out: dict = {}
    for k, v in raw.items():
        if k == "use_speaker_boost":
            if not isinstance(v, bool):
                raise JobError("voice_settings.use_speaker_boost must be boolean")
            out[k] = v
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise JobError(f"voice_settings.{k} must be a number")
            fv = float(v)
            if k in ("stability", "similarity_boost", "style") and not 0.0 <= fv <= 1.0:
                raise JobError(f"voice_settings.{k} must be in [0, 1]")
            if k == "speed" and not 0.5 <= fv <= 2.0:
                raise JobError("voice_settings.speed must be in [0.5, 2.0]")
            out[k] = fv
    return out


def load_and_verify_job(job_path: Path, expected_sha256: str, out_dir_arg: str | None) -> dict:
    """Verify raw job bytes against expected_sha256 BEFORE parsing JSON, then validate spec."""
    if not SHA256_RE.fullmatch(expected_sha256):
        raise JobError("--job-sha256 must be 64 lowercase hex characters")
    try:
        raw = job_path.read_bytes()
    except OSError as exc:
        raise JobError(f"cannot read job file ({exc.__class__.__name__})") from None
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != expected_sha256:
        raise JobError(f"job sha256 mismatch: got {actual_sha}, expected {expected_sha256}")
    try:
        spec = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise JobError(f"invalid job JSON ({exc.__class__.__name__})") from None
    if not isinstance(spec, dict):
        raise JobError("job JSON must be an object")

    model = spec.get("model")
    if not isinstance(model, str) or model not in ALLOWED_MODELS:
        raise JobError(f"model must be one of {sorted(ALLOWED_MODELS)}")
    voice_id = spec.get("voice_id")
    if not isinstance(voice_id, str) or not VOICE_ID_RE.fullmatch(voice_id):
        raise JobError(f"voice_id must match {VOICE_ID_RE.pattern}")
    voice_settings = _validate_voice_settings(spec.get("voice_settings"))

    raw_out = out_dir_arg if out_dir_arg is not None else spec.get("out_dir")
    if raw_out is None:
        raise JobError("--out-dir is required when job JSON has no out_dir")
    out_dir = under_work(raw_out, "--out-dir")

    limit = spec.get("max_chars_per_chunk", MAX_CHARS_HARD)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CHARS_HARD:
        raise JobError(f"max_chars_per_chunk must be an integer from 1 to {MAX_CHARS_HARD}")

    raw_chunks = spec.get("chunks")
    if not isinstance(raw_chunks, list) or not 1 <= len(raw_chunks) <= MAX_CHUNKS:
        raise JobError(f"chunks must be a list of 1 to {MAX_CHUNKS} items")

    seen: set[str] = set()
    chunks: list[dict] = []
    for idx, c in enumerate(raw_chunks, 1):
        if not isinstance(c, dict):
            raise JobError(f"chunk {idx} must be an object")
        cid = c.get("id")
        if not isinstance(cid, str) or not CHUNK_ID_RE.fullmatch(cid) or cid in seen:
            raise JobError(f"chunk {idx}: id must be unique and match {CHUNK_ID_RE.pattern}")
        seen.add(cid)
        text = c.get("text")
        if not isinstance(text, str) or not text.strip():
            raise JobError(f"chunk {cid}: text must be a non-empty string")
        # Always price the actual UTF-8 text length, never a caller-supplied char_count.
        chars = len(text)
        if chars > limit:
            raise JobError(f"chunk {cid}: {chars} chars exceeds limit {limit}")
        chunks.append({"id": cid, "text": text, "chars": chars})

    return {
        "model": model,
        "voice_id": voice_id,
        "voice_settings": voice_settings,
        "out_dir": out_dir,
        "chunks": chunks,
        "sha256": actual_sha,
    }


def ledger_path(job_path: Path) -> Path:
    return job_path.with_name(job_path.name.removesuffix(".json") + ".ledger.jsonl")


def ledger_spent(lf) -> float:
    """Sum credits from prior attempt + extra_credits rows; unreadable row fails closed."""
    lf.seek(0)
    total = 0.0
    for lineno, line in enumerate(lf, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError
            what = row.get("what")
            if what == "attempt":
                val = float(row["credits"])
                if not val >= 0:
                    raise ValueError
                total += val
            elif what == "result" and "extra_credits" in row:
                extra = float(row["extra_credits"])
                if not extra >= 0:
                    raise ValueError
                total += extra
        except (ValueError, KeyError, TypeError):
            raise JobError(f"ledger row {lineno} is unreadable; fix by hand before spending") from None
    return total


def write_row(lf, row: dict) -> None:
    lf.seek(0, os.SEEK_END)
    entry = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **row}
    lf.write(json.dumps(entry, ensure_ascii=False) + "\n")
    lf.flush()
    os.fsync(lf.fileno())


def fetch_key() -> str | None:
    key = os.environ.get(KEY_NAME, "").strip()
    if not key:
        try:
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from tools import infisical_setup as inf
            org = inf.Org(inf.self_host())
            proj_id = inf._project(org, KEY_PROJECT)["id"]
            for path in KEY_PATHS:
                try:
                    secret = inf._get_secret(org, proj_id, KEY_ENV, KEY_NAME, path)
                except (Exception, SystemExit):
                    secret = None
                value = (secret or {}).get("secretValue")
                if isinstance(value, str) and value.strip():
                    key = value.strip()
                    break
        except (Exception, SystemExit) as exc:
            print(f"no key: Infisical lookup failed ({exc.__class__.__name__})", file=sys.stderr)
            return None
    if not key:
        print(f"no key: {KEY_NAME} is empty", file=sys.stderr)
        return None
    if not KEY_RE.fullmatch(key):
        print("no key: stored key is not one line of printable ASCII", file=sys.stderr)
        return None
    return key


def post_tts(voice_id: str, key: str, payload: dict) -> tuple[bytes, int]:
    """POST to ElevenLabs TTS with unredirected xi-api-key header and no redirects."""
    url = API_BASE + voice_id
    if not url.startswith(API_BASE) or not VOICE_ID_RE.fullmatch(voice_id):
        raise ElevenError(0, "refusing invalid TTS endpoint")
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "audio/mpeg"},
        method="POST",
    )
    req.add_unredirected_header("xi-api-key", key)
    try:
        with _http_open(req, timeout=120) as resp:
            want = str(resp.headers.get("Content-Length") or "").strip()
            cost_hdr = str(resp.headers.get("character-cost") or "0").strip()
            data = resp.read(MAX_AUDIO + 1)
    except urllib.error.HTTPError as exc:
        body = exc.read(MAX_ERROR).decode("utf-8", errors="replace").replace(key, "<redacted>")
        raise ElevenError(exc.code, body[:300]) from None
    if len(data) > MAX_AUDIO:
        raise ElevenError(0, f"audio larger than {MAX_AUDIO} bytes")
    if not data or (want and want.isdigit() and int(want) != len(data)):
        raise ElevenError(0, f"audio arrived empty or truncated ({len(data)} of {want or '?'} bytes)")
    try:
        reported_cost = int(cost_hdr) if cost_hdr.isdigit() else 0
    except ValueError:
        reported_cost = 0
    return data, reported_cost


def _create_sent_lock(lock_path: Path) -> None:
    fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.write(fd, b"sent\n")
        os.fsync(fd)
    finally:
        os.close(fd)


def _format_cap(val: float) -> str:
    return str(int(val)) if val.is_integer() else f"{val:g}"


def cap_number(s: str) -> float:
    if not CAP_RE.fullmatch(s):
        raise argparse.ArgumentTypeError("expected plain number such as 1200")
    return float(s)


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        allow_abbrev=False,
    )
    ap.add_argument("--job", required=True, help="Absolute path to job JSON under /opt/MoonieXHQ/Work/")
    ap.add_argument("--job-sha256", required=True, help="Expected 64-hex SHA-256 of raw job JSON bytes")
    ap.add_argument("--out-dir", default=None, help="Output directory under /opt/MoonieXHQ/Work/")
    ap.add_argument("--max-credits", required=True, type=cap_number, help="Stop before spending more than this many credits")
    ap.add_argument("--dry-run", action="store_true", help="Price job only; call nothing and write nothing")
    return ap


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    ap = _build_parser()
    args = ap.parse_args(raw_argv)

    cap_occurrences = sum(v == "--max-credits" or v.startswith("--max-credits=") for v in raw_argv)
    if cap_occurrences != 1:
        ap.error("--max-credits must occur exactly once")
    other_max = [v for v in raw_argv if v.startswith("--max") and not (v == "--max-credits" or v.startswith("--max-credits="))]
    if other_max:
        ap.error(f"unexpected cap-like flag: {other_max[0]}")

    try:
        job_path = under_work(args.job, "--job")
        job = load_and_verify_job(job_path, args.job_sha256, args.out_dir)
    except JobError as exc:
        print(f"bad job: {exc}", file=sys.stderr)
        return EXIT_BAD

    model = job["model"]
    voice_id = job["voice_id"]
    voice_settings = job["voice_settings"]
    out_dir: Path = job["out_dir"]
    chunks: list[dict] = job["chunks"]
    led = ledger_path(job_path)

    if args.dry_run and not led.exists():
        lf = None
        spent = 0.0
    else:
        lf = open(led, "a+", encoding="utf-8")
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another run of this job holds its ledger", file=sys.stderr)
            lf.close()
            return EXIT_BAD
        try:
            spent = ledger_spent(lf)
        except JobError as exc:
            print(f"bad ledger: {exc}", file=sys.stderr)
            lf.close()
            return EXIT_BAD

    total_chars = sum(c["chars"] for c in chunks)
    print(
        f"{model}: {len(chunks)} chunks, {total_chars} chars (= credits); "
        f"ledger {_format_cap(spent)}; cap {_format_cap(args.max_credits)}",
        flush=True,
    )

    if args.dry_run:
        if lf:
            lf.close()
        projected = spent
        for c in chunks:
            out_mp3 = out_dir / f"{c['id']}.mp3"
            if out_mp3.is_file() and out_mp3.stat().st_size > 0:
                print(f"skip {c['id']}: {out_mp3.name} exists", flush=True)
                continue
            if projected + c["chars"] > args.max_credits + 1e-12:
                print(f"spend cap reached: spent {_format_cap(projected)} of {_format_cap(args.max_credits)} credits", flush=True)
                return EXIT_CAP
            projected += c["chars"]
            print(f"dry run: {c['id']} {c['chars']} credits, total {_format_cap(projected)}", flush=True)
        print(f"DRY_RUN_OK: total {_format_cap(projected)} of {_format_cap(args.max_credits)} credits", flush=True)
        return EXIT_OK

    key = fetch_key()
    if not key:
        lf.close()
        return EXIT_KEY

    redact = lambda s: s.replace(key, "<redacted>")
    saved = skipped = fails = server_errors = 0
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for c in chunks:
            cid = c["id"]
            chars = c["chars"]
            out_mp3 = out_dir / f"{cid}.mp3"
            sent_lock = out_dir / f"{cid}.sent"
            if out_mp3.is_file() and out_mp3.stat().st_size > 0:
                skipped += 1
                print(f"skip {cid}: {out_mp3.name} exists", flush=True)
                continue
            if sent_lock.exists():
                fails += 1
                print(f"FAIL {cid}: orphan {sent_lock.name} exists without non-empty {out_mp3.name}; refusing double-bill", flush=True)
                return EXIT_FAIL
            if spent + chars > args.max_credits + 1e-12:
                print(f"spend cap reached: spent {_format_cap(spent)} of {_format_cap(args.max_credits)} credits", flush=True)
                return EXIT_CAP

            try:
                spend_res = _open_spend_reservation(chars, episode_id=job_path.stem)
            except Exception as exc:
                print(f"spend gate refused {cid}: {exc}", flush=True)
                return EXIT_CAP
            spent += chars
            write_row(lf, {
                "what": "attempt",
                "id": cid,
                "model": model,
                "voice_id": voice_id,
                "credits": chars,
            })
            try:
                _create_sent_lock(sent_lock)
            except FileExistsError:
                if spend_res is not None:
                    spend_res.release()
                fails += 1
                print(f"FAIL {cid}: {sent_lock.name} already exists; refusing double-bill", flush=True)
                return EXIT_FAIL

            payload: dict = {"text": c["text"], "model_id": model}
            if voice_settings:
                payload["voice_settings"] = voice_settings
            try:
                audio_bytes, reported_cost = post_tts(voice_id, key, payload)
            except ElevenError as exc:
                if spend_res is not None:
                    spend_res.settle(chars)
                write_row(lf, {"what": "result", "id": cid, "ok": False, "code": exc.code})
                print(f"FAIL {cid}: {redact(str(exc))}", flush=True)
                fails += 1
                if exc.code in (401, 403):
                    print("key or account refused; stopping the job", flush=True)
                    return EXIT_FAIL
                server_errors = server_errors + 1 if exc.code >= 500 else 0
                if server_errors >= MAX_SERVER_ERRORS:
                    print(f"{server_errors} server errors in a row; stopping the job", flush=True)
                    return EXIT_FAIL
                continue
            except (OSError, ValueError, http.client.HTTPException) as exc:
                if spend_res is not None:
                    spend_res.settle(chars)
                write_row(lf, {"what": "result", "id": cid, "ok": False, "code": exc.__class__.__name__})
                print(f"FAIL {cid}: {exc.__class__.__name__}: {redact(str(exc))[:200]}", flush=True)
                fails += 1
                server_errors = 0
                continue

            tmp = out_mp3.with_name(out_mp3.name + ".part")
            tmp.write_bytes(audio_bytes)
            tmp.replace(out_mp3)

            extra = max(0, reported_cost - chars)
            if extra > 0:
                spent += extra
            if spend_res is not None:
                spend_res.settle(chars + extra)
            res_row: dict = {
                "what": "result",
                "id": cid,
                "ok": True,
                "bytes": len(audio_bytes),
                "md5": hashlib.md5(audio_bytes).hexdigest(),
                "character_cost": reported_cost,
            }
            if extra > 0:
                res_row["extra_credits"] = extra
            write_row(lf, res_row)
            saved += 1
            server_errors = 0
            print(
                f"saved {out_mp3.name}: {len(audio_bytes)} bytes, {chars + extra} credits, md5={res_row['md5']}",
                flush=True,
            )
    finally:
        print(
            f"done: {saved} saved, {skipped} skipped, {fails} failed; "
            f"spent {_format_cap(spent)} of {_format_cap(args.max_credits)} credits; ledger {led}",
            flush=True,
        )
        lf.close()
    return EXIT_FAIL if fails else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
