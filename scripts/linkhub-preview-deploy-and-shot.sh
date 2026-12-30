#!/usr/bin/env bash
# Deploy merged Link Hub v2.3 preview straight from origin/main (via git archive, never mutating
# the ClaudeFlow live checkout), verify 3 live HTTPS routes (here-strings, zero SIGPIPE),
# capture 390x844 @2x screenshots (FXTM card, half-swiped, Bitunix card), and verify live
# Bitunix button popup + click counter 0 -> 1.
set -euo pipefail

REPO_DIR="${CF_REPO_DIR:-/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow}"
OUT_DIR="${OUT_DIR:-/opt/MoonieXHQ/Work/openlink-audit/v23-preview}"
PREVIEW_DIR="$REPO_DIR/data/linkhub-preview"
PY_BIN="${PY_BIN:-/opt/MoonieXHQ/Agents/Core/.venv/bin/python}"
BASE_URL="${BASE_URL:-https://webhook.mooniex.com}"

mkdir -p "$OUT_DIR"
chmod 700 "$OUT_DIR"

TMP_SRC="$(mktemp -d)"
trap 'rm -rf "$TMP_SRC"' EXIT

echo "[1/4] Extracting build-linkhub-preview.js + templates from ClaudeFlow origin/main"
git -C "$REPO_DIR" fetch -q origin main
CF_SHA="$(git -C "$REPO_DIR" rev-parse origin/main)"
echo "origin_main=$CF_SHA"
git -C "$REPO_DIR" archive origin/main scripts/build-linkhub-preview.js src/webhook/linkhub-templates | tar -x -C "$TMP_SRC"

echo "[2/4] Building preview bundle into $PREVIEW_DIR"
BUILD_JSON="$OUT_DIR/build-summary.json"
umask 077
node "$TMP_SRC/scripts/build-linkhub-preview.js" \
  --template-dir "$TMP_SRC/src/webhook/linkhub-templates" \
  --out "$PREVIEW_DIR" \
  --base-url "$BASE_URL" >"$BUILD_JSON"
chmod 600 "$BUILD_JSON"
python3 - "$BUILD_JSON" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print(json.dumps({
    "ok": d.get("ok"),
    "assetVersion": d.get("assetVersion"),
    "bannerCount": len(d.get("customBanners") or []),
    "hasBitunixBanner": "mpk_sponsor_bitunix_24x10.webp" in (d.get("customBanners") or []),
    "missingCore": d.get("missingCore"),
    "pages": d.get("pages"),
}, ensure_ascii=False))
if not d.get("ok") or d.get("missingCore"):
    raise SystemExit(1)
if "mpk_sponsor_bitunix_24x10.webp" not in (d.get("customBanners") or []):
    raise SystemExit(1)
PY

TOKEN="$(tr -d '[:space:]' <"$PREVIEW_DIR/token.txt")"
if [[ ! "$TOKEN" =~ ^[0-9a-f]{32}$ ]]; then
  echo "ERROR: invalid preview token format" >&2
  exit 1
fi

echo "[3/4] Checking 3 live routes over HTTPS"
check_route() {
  local route="$1"
  local needle="$2"
  local url="$BASE_URL/linkhub-preview/$TOKEN/$route"
  local body
  body="$(curl -fsS --max-time 20 "$url")"
  grep -qF "$needle" <<<"$body"
  echo "route_ok=$route"
}
check_route "mpk" "เทรด CFD ทองคำและดัชนีโลก ครบจบคู่ Bitunix Card"
check_route "bl" "BLACK LIQUIDITY"
check_route "sponsor-report" "Slot #2B"

echo "[4/4] Capturing 390x844 @2x screenshots and verifying Bitunix click/counter on live page"
"$PY_BIN" - "$BASE_URL/linkhub-preview/$TOKEN/mpk?clean=1" "$OUT_DIR" <<'PY'
import json
from pathlib import Path
import sys
from playwright.sync_api import sync_playwright

url = sys.argv[1]
out_dir = Path(sys.argv[2])

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    page = ctx.new_page()
    page.goto(url, wait_until="networkidle", timeout=30000)

    page.locator("#sponsor-track").scroll_into_view_if_needed()
    page.wait_for_timeout(400)
    imgs_ok = page.evaluate("""() => {
      const fxtm = document.querySelector('[data-sponsor-id="fxtm"] img.custom-banner');
      const bitunix = document.querySelector('[data-sponsor-id="bitunix"] img.custom-banner');
      return {
        fxtm: Boolean(fxtm && fxtm.complete && fxtm.naturalWidth > 0),
        bitunix: Boolean(bitunix && bitunix.complete && bitunix.naturalWidth > 0),
      };
    }""")
    assert imgs_ok["fxtm"] and imgs_ok["bitunix"], f"banner image failed to load: {imgs_ok}"

    # 1. FXTM card (initial position, peeking Bitunix edge)
    page.evaluate("""() => { const t = document.getElementById('sponsor-track'); t.scrollLeft = 0; }""")
    page.wait_for_timeout(250)
    page.screenshot(path=str(out_dir / "mpk_v23_fxtm_card.png"), full_page=False)

    # 2. Half-swiped state (disable scroll-snap momentarily so it stays mid-swipe)
    half_left = page.evaluate("""() => {
      const t = document.getElementById('sponsor-track');
      t.style.scrollSnapType = 'none';
      const mid = Math.round((t.scrollWidth - t.clientWidth) / 2);
      t.scrollLeft = mid;
      return { mid, actual: Math.round(t.scrollLeft), max: Math.round(t.scrollWidth - t.clientWidth) };
    }""")
    page.wait_for_timeout(250)
    page.screenshot(path=str(out_dir / "mpk_v23_half_swiped.png"), full_page=False)

    # 3. Bitunix card (restore scroll-snap, snap cleanly to card 2)
    dot2_active = page.evaluate("""() => {
      const t = document.getElementById('sponsor-track');
      t.style.scrollSnapType = '';
      t.scrollLeft = t.scrollWidth;
      t.dispatchEvent(new Event('scroll'));
      const dots = document.querySelectorAll('#sponsor-dots .car-dot');
      return dots.length >= 2 && dots[1].getAttribute('aria-selected') === 'true';
    }""")
    page.wait_for_timeout(350)
    page.screenshot(path=str(out_dir / "mpk_v23_bitunix_card.png"), full_page=False)

    # 4. Live button check: opens https://bitunix.com/th-th and increments click counter 0 -> 1
    before = page.locator("#sponsor-count-bitunix").inner_text().strip()
    popup_url = ""
    page.evaluate("""() => {
      window.__openedUrls = [];
      const orig = window.open.bind(window);
      window.open = (u, target, features) => {
        window.__openedUrls.push(String(u || ''));
        return orig(u, target, features);
      };
    }""")
    btn = page.locator('button[data-sponsor-click="bitunix"]')
    try:
        with page.expect_popup(timeout=8000) as pop_info:
            btn.click()
        pop = pop_info.value
        popup_url = pop.url
        if not popup_url or popup_url == "about:blank":
            try:
                pop.wait_for_url("**bitunix.com**", timeout=5000)
                popup_url = pop.url
            except Exception:
                pass
        pop.close()
    except Exception:
        pass
    opened_urls = page.evaluate("() => window.__openedUrls || []")
    after = page.locator("#sponsor-count-bitunix").inner_text().strip()
    browser.close()

result = {
    "ok": bool(
        imgs_ok["fxtm"]
        and imgs_ok["bitunix"]
        and half_left["max"] > 0
        and before == "0"
        and after == "1"
        and ("https://bitunix.com/th-th" in opened_urls or popup_url.startswith("https://bitunix.com/th-th"))
    ),
    "imgs_ok": imgs_ok,
    "half_left": half_left,
    "dot2_active": bool(dot2_active),
    "counter_before": before,
    "counter_after": after,
    "opened_urls": opened_urls,
    "popup_url": popup_url,
    "shots": [
        str(out_dir / "mpk_v23_fxtm_card.png"),
        str(out_dir / "mpk_v23_half_swiped.png"),
        str(out_dir / "mpk_v23_bitunix_card.png"),
    ],
}
(out_dir / "verify.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(result, ensure_ascii=False, indent=2))
if not result["ok"]:
    raise SystemExit(1)
PY
echo "[done] v2.3 preview deployed, verified, and captured to $OUT_DIR"
