# FbResearch2026 — Read-Only Facebook Page Harvest (`O-20261230-2300-5ebb`)

## Status
- Script staged at `docs/plans/fb-research-2026/harvest_fb.py` (100% read-only Playwright CDP DOM JS harvester, zero clicks, zero screenshots, polite 2–4s random scroll jitter, mutes media, own tab opened/closed in `finally`, hard-stops exit `3` on login/checkpoint/CAPTCHA, token redaction).
- Pushed on branch `ph/fb-2026-harvest-script` for CMO audit and SHA-256 pinning before `/run` card execution on Winbox.

## Target URLs (6 verified, 4 FB page-search fallback)
| # | Group | Page | URL / Resolution |
|---|---|---|---|
| 1 | A | เจ้าชายเทรดเดอร์: ปั้นพอร์ตเปลี่ยนชีวิต | FB page search |
| 2 | A | Uhas.com เพื่อนแท้นักเทรด | FB page search |
| 3 | A | Soukki Khamsouk Keosoulinh | `https://www.facebook.com/soukki42896395` |
| 4 | A | Trading Edge เทรดตามวาฬ | FB page search |
| 5 | A | Kem Life | FB page search |
| 6 | A | เทรดกับแว่น | `https://www.facebook.com/profile.php?id=100090451050594` |
| 7 | B | ลงทุนแมน | `https://www.facebook.com/longtunman` |
| 8 | B | Money Buffalo | `https://www.facebook.com/moneybuffalo` |
| 9 | B | Skooldio | `https://www.facebook.com/skooldio` |
| 10 | B | BrandThink | `https://www.facebook.com/brandthink.me` |

## Run command (on Winbox)
```powershell
C:\Users\passg\mooniex\org\.venv\Scripts\python.exe C:\Users\passg\mooniex\org\docs\plans\fb-research-2026\harvest_fb.py --cdp-url http://127.0.0.1:9281 --out-dir C:\Users\passg\mooniex\org\Work\fb-research-2026 --target-posts 15 --max-scrolls 18
```

Exit codes: `0` ok, `3` stopped on login/checkpoint/CAPTCHA.

## Pre-run checklist
1. Confirm `http://127.0.0.1:9281/json/version` responds and is logged into Facebook (`docs/plans/mimi-page-STATUS.md` notes Winbox `:9281` is `fb-dorsine`).
2. Confirm `pc-lease.sh status` / no foreground conflict (script is headless CDP DOM JS only).
3. After completion, notify `project_head-6b2eca7b` so I can read `Work/fb-research-2026/posts_raw.jsonl`, compute Top 3 patterns per page, write `TOP_PATTERNS_SUMMARY.md`, and deliver the final report.
