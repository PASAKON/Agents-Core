---
name: relay-login
kind: protocol
owner: CTO
origin: mooniex-org
scope: >-
  How any org session gets a browser login done by the CEO from his phone
  through the MoonieX Console login relay (https://terminal.mooniex.com/relay):
  exposing a Chrome on the Mac, Contabo or winbox, telling the CEO which pill
  to tap, and recording a page pattern once so the next visit needs no one.
  Not for driving a browser yourself (that is BROWSER_OPERATOR_Protocol_Playbook) and not for
  deciding whether a login is needed.
description: PROTOCOL — Get a login done by the CEO from his phone via the Console login relay. Trigger on /relay-login, "login relay", "ให้ CEO login", "ขอ login", "session หมดอายุ", "cookie หมดอายุ", "ต้อง login ใหม่", "QR login", or whenever a task is blocked on a browser login on any machine. Use instead of asking the CEO to type a code into chat, and instead of taking the CEO's desk browser.
created_by: agent
author: CTO
audience: [cto, cxo, browser_operator, devops_engineer, developer, tester]
---

# relay-login — a login the CEO does from his phone

The relay streams a machine's own automation Chrome to the CEO's phone over
CDP and never moves a session. The CEO fills a **mirrored form** (the page's
fields and buttons drawn as phone controls) or taps the live screen. The phone page
has had no saved accounts (vault) and no Auto login since 27 Dec 2026. Your job is to put the right Chrome on the
right port, name the pill, and get out of the way. Console docs: `docs/relay.md`
(§1 targets, §7 form mirror + patterns).

Not for a CLI login (`claude auth login`, `gh auth login`, a device code):
the relay serves only a Chrome page, and steering a CLI's own browser-open
into a relay Chrome was refused by the auto-mode classifier as a bypass
(cto-3156a56c, 2026-09-27). Those go through `ALL_Protocol_RunInbox`
(`--expects-input`); on the Mac or winbox before its P2, its §Hosts route.

## HARD rule — click first; a relay only for a password, OTP or QR (CEO 2026-12-10, via COS)

The CEO is tired of relays that only needed a click. When a Browser Home whose profile keeps the password shows its
login page (XM Partner `winbox:9286`, LINE on winbox), the session clicks the site's Login / LINE Login button itself:
`python scripts/browser/relogin_click.py xm|line [--port N]` on that host (never types, reads or prints a credential).
1. Exit 0: signed in. Carry on; no request, no card.
2. Cannot run it from where you are: ONE Run card (`ask_run`, `--host contabo`, line runs the script over `ssh winbox`).
3. Exit 3, or a real password / OTP / QR / captcha screen: only then open a relay-login request (below).
LINE logins stay on winbox only.

## HARD rule — reuse the signed-in browser; never ask for a new login while one exists (CEO 2026-11-26)

CEO, 26 Nov 2026 (O-20261126-1955-9b90): "ใช้เป็นมาตรฐานสำหรับทุก การใช้งาน Relay ใช้งาน ใน Broser ที่มีการ Login
ค้างไว้อยู่แล้วห้าม ขอมาใหม่ แล้ว ทำคิว ไว้". Every role, every machine, every site.
1. Run `relay-inventory.mjs --site <site>` first. An account that is signed in anywhere is used THERE: take its
   lock (`tools/home_lock.py acquire home:<host>:<port>`), do the job, release. Busy → wait your turn for that
   lock; never open a second Chrome, profile or login for the same account.
2. A new login request is allowed only when the inventory shows the account's own canonical home **signed OUT**
   (verified on the site's own page, §1), and it is opened in that same home, never a new profile.
3. One account = one Browser Home. TikTok revokes sessions when one account signs in from several profiles
   ("Maximum of Signin"), so a second login costs the first one.
**Why hard:** the CEO's time (each login is his tap, 2FA or QR) and the accounts themselves (TikTok drops the
existing session).

## Rule — open the request, never ask to open it (CEO 2026-10-02)

A login the session needs → open the relay request **now** (§1/§2), then one chat line: machine:port,
account label, why. Never ask in chat whether you may, never wait for "ส่งมา" — he opens it or
dismisses it on the phone. Every new request also emails him as a reminder.

## 0. Who does what

- **Rule (CEO 2026-10-01, IRON-RULES §60 — every session, new ones too):** a login
  goes through a relay **request**, and the CEO logs in by hand on his phone (the recorded
  Auto login and the vault were removed: CEO 2026-12-27, Q-20261226-2202-5edc). On the Console host
  that holds the Chrome (Console checkout, `node scripts/relay-request.mjs …`):
  `open --port <n> [--home <id>] --account "<label>" --why "<clause>" --by <sid>` prints
  `rq-…`; `wait <rq-id> --timeout <s>` exits 0 only when the CEO pressed Done. The
  relay menu shows only Chromes with an open request, so a Chrome without one is
  invisible to him. Docs: `docs/relay.md` §10 (requests).
  Each box runs its own Console: a winbox Chrome's request opens on winbox's Console over ssh
  (`cd /d C:\Users\passg\MoonieXHQ\Projects\MoonieX\Console && node scripts\relay-request.mjs open --port <n> …`).
  `--via winbox` from Contabo's Console fails ("no tunnel to winbox:<port> (RELAY_CDP_VIA)").
- **Worker (any role) blocked on a login:** do §1 on the machine you run on,
  open the request above, then put ONE line in your report or in a letter to your CTO —
  `relay-login: <machine>:<port> — <tab title> · account: <which> · why: <one clause>` —
  and carry on with whatever does not need the login. You never contact the
  CEO yourself and never wait at a prompt for him. Work that must follow the
  login waits in a detached shell loop, never a model: two workers polling a
  login tab spent ~165k tokens on a login that came the next day, and
  `scripts/infisical/watch_login.sh` (poll every 20 s up to 12 h, run the
  follow-up script, wake the CTO's pane with one line) replaced them (297fa49c).
  On winbox a Claude Code background shell is not detached: the harness stops
  it when memory runs low while the session is idle (cto-2c6b9f03 2026-10-01,
  57ec0d4e 2026-10-26). Start the wait with `Start-Process` writing to a file,
  and ask the CEO to say เสร็จ in chat, because nothing will wake the session.
- **CTO:** forward that line to the CEO in chat (or answer the SomPong order),
  read the relay's result, and tell the worker via its mailbox when the
  session is live. If the mirror showed the page badly, you write the pattern (§4).
- **CEO:** taps the pill on https://terminal.mooniex.com/relay and logs in.

## 1. Expose the Chrome (one per account, a dedicated profile)

**First, find a login that already exists (CEO 2026-10-14, Q-20261013-1917-0fa2; IRON §60 step 1).** Before you
create, launch or ask for anything, run `node scripts/relay-inventory.mjs --site <site>`. It covers every box the
relay reaches. Each row gives host:port, the home, signed in | signed OUT | unknown, when the site's own page last
showed it, and who holds it (a lock, the phone relay, an open request).
- Idle and signed in on another box: the job moves there, not the login. ChatGPT images:
  `tools/chatgpt_images.py --cdp-url http://127.0.0.1:<port>`, run on that host. Wrap the run in
  `with home_lock("home:<host>:<port>", purpose=…)`, or use `tools/home_lock.py acquire` / `release`. A lock lasts
  1800 s unless it is renewed, and only its owner releases it.
- Another box cannot start the job on that host yet (#238). Run it there yourself if you can; otherwise tell the CEO
  where the login is.
- UNREACHABLE means that box was not checked. It does not mean "not logged in".
- `relay-request.mjs open` refuses with exit 3 while an idle signed-in Chrome exists. Forcing past it takes
  `--force "<reason>"`, and the reason is stored and shown.
- Evidence comes only from titles and host+path. A cookie never counts. TikTok Studio's title proves nothing.

Only when no idle signed-in Chrome exists does the rest of this section apply.

**Preferred since 2026-09-25: a Browser Home** — a headless Chrome the Console
on that box launches and owns, with every out-of-page prompt disabled, so the
relay sees 100% of what the site shows (Console docs/relay.md §8):

```bash
node scripts/relay-home.mjs create <id> --label "<account>" --url <login url>   # once
node scripts/relay-home.mjs launch <id>      # prints http://127.0.0.1:92xx — your CDP URL
```

It appears on the CEO's phone as "<machine> · <label>", and a stopped home is
an "เปิด" button there. A launch restores the profile's previous tabs — after
OAuth attempts the infisical home came back with three extra "Sign in - Google
Accounts" tabs, four pills (cto-885ae930 letter, 2026-09-26) — so close every
page but the login tab (`curl http://127.0.0.1:<port>/json/close/<id>`) and
count what is left, titles and ids only (§3). The hand-launched table below is
the exception (a site that refuses headless).

| machine | port | how |
|---|---|---|
| Contabo | 9222–9299 on 127.0.0.1 | `chrome --headless=new --remote-debugging-port=92xx --user-data-dir=<profile> --window-size=390,844 --user-agent="<a normal Chrome UA>"` — Google refuses the HeadlessChrome UA (E_BLOCKED, measured 2026-09-24) |
| Mac | 9222–9299 on 127.0.0.1 | `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --remote-debugging-port=92xx --user-data-dir=<profile>`; each running Chrome costs a ~1.4 GB code-sign clone — quit it after the login |
| winbox | 9222–9299 on 127.0.0.1 | winbox runs a relay-only Console (task `MooniexConsole`, peer `winbox-4a7c2e91`) since 2026-09-25 — the ssh tunnel is gone. Preferred: a Browser Home — `cd C:\Users\passg\MoonieXHQ\Projects\MoonieX\Console && node scripts\relay-home.mjs launch <id>` (or the phone's เปิด button). A HEADED Chrome still needs the desktop scheduled-task recipe in memory `reference_winbox_desktop_chrome_relaunch` |

Never `--remote-debugging-address=0.0.0.0`, never the CEO's everyday profile,
never touch another CTO's automation Chrome without a letter first (IRON §33).
Ports already taken: Mac 9223 ChatGPT (8c06958c), Mac 9224 BL TikTok
(3d312dd6), Mac 9230 Facebook Dorsine Gobb / ILAG Page (95cbbb28, profile ~/.fb-automation/chrome-profile), winbox 9224 ChatGPT (8c06958c), winbox 9225 Google home, Contabo
9250 fake login test page, 9251 layout render rig.

**Keep the profile: it holds the CEO's login.** He wants to log in as seldom
as possible (CEO 2026-09-28: "ไม่อยาก login บ่อยไป ยกเว้นแต่ มันจำเป็นมากๆ"), so
reuse the account's existing profile or Browser Home and check whether it is
still signed in before you ask. Never delete a profile or its Cookies / Login
Data / Local Storage / IndexedDB / Session Storage without asking him first;
only its `Cache`, `Code Cache`, `GPUCache` are free (rule owner:
`ALL_Rules_DiskHygiene`).

**HARD — One canonical Browser Home per account; NEVER create a throwaway Chrome profile (`Work/<task>/tmp/chrome-profile` or an ad-hoc port) to ask for a login, and always locate the most recent login first (CEO 2026-11-22, IRON-RULES §60 amendment):** **Why hard:** signing into the same account across multiple Chrome profiles triggers platform rate-limit blocks (*"Maximum number of attempts reached / Maximum of Signin"*) and revokes live sessions on other jobs.
1. **Locate the latest login across all boxes before opening a request:** Run `node scripts/relay-inventory.mjs --site <site>` AND `node scripts/relay-request.mjs list --all` to see which Browser Home on which host (`contabo`, `mac`, `winbox`) last completed a `done` login for that account.
2. **Verify the session in the canonical Browser Home directly:** Because `relay-inventory.mjs` reads only the current tab title/path (and marks a home `unknown` when parked on another domain like `developers.tiktok.com`, or `signed OUT` when parked on its initial `/login/qrcode` tab), open or navigate a tab in that canonical Browser Home to a non-login authenticated page first and check if the session is still active.
3. **If active and idle (`no lock in tools/home_lock.py`, no active phone relay), continue in that exact Browser Home session:** Acquire `tools/home_lock.py acquire home:<host>:<port>`, run your task against that Browser Home (or export its `storageState` / cookies if Playwright `recordVideo` is needed), and release the lock when done. Never spawn a new profile (`Work/<task>/tmp/chrome-profile`) or another Browser Home for the same account — logging in to the same TikTok account across multiple profiles (`9282`, `9292`, `9260`) triggers TikTok's *"Maximum number of attempts reached / Maximum of Signin"* block and revokes existing sessions.
4. **Never keep `/login` or `/login/qrcode` as a signed-in Browser Home's `startUrl`:** Launching onto `/login/qrcode` hits the login endpoint on every boot and makes `relay-inventory.mjs` report `signed OUT`. Park on the site's home/studio URL instead. If any site shows a sign-in rate-limit error, close the open relay request immediately and stop asking for logins until the cooldown clears.

## 2. Tell the CEO which pill

Open the login page in that Chrome first, then write in chat (or a
`[CEO via SomPong]` reply) the exact pill text: `<machine>:<port> — <tab title>`,
e.g. `winbox:9225 — Sign in - Google Accounts`, plus which account. A page that
does not look like a login sits under "Chrome อื่นที่กำลังทำงานอัตโนมัติ" and needs
two taps — say so. The relay then reports success/failure itself with an Error
ID (`RLY-…`, `data/relay-errors.jsonl` on the Console host) — read that, never
ask the CEO what he saw. Exception: a site that hands the login to Google,
GitHub, Microsoft, Apple, Facebook, Auth0 or Okta ("Continue with Google") —
a Console without d127273 (on Contabo's live main since 2026-09-25; the Mac and
winbox Consoles have it only once pulled) reports สำเร็จ on the provider's own
page (three times on contabo:9281). Tell the CEO the phone stays on that page;
the site's own dashboard is the success (§5).

## 3. Traps that are not the relay's fault

- **Chrome's own bubbles and OS windows are outside the page.** A permission
  bubble ("facebook.com wants to show notifications"), a save-password bubble,
  a sign-in intercept, a macOS Keychain prompt, Windows Hello or a passkey
  sheet: the screencast never shows them and a tap never reaches them. Prevent
  most of them at launch —
  `--disable-notifications --use-mock-keychain --no-first-run --no-default-browser-check`
  (`--use-mock-keychain` stops the macOS Keychain dialog the first Facebook
  login on mac:9230 raised) — the relay pre-denies web notifications for the
  login origin on its own. Google's passkey step is patterned (Continue
  disabled, "Try another way" preferred); steer flows to password/SMS. If a
  page freezes, the CEO's Reload button cancels the pending prompt; on a Mac
  the phone's **จอเครื่อง** button shows an OS-level capture of the Chrome
  window (Screen Recording granted to the Console once on that Mac).
- **"Sign in to Chrome" intercept.** After a Google login Chrome may open
  `chrome://signin-dice-web-intercept.top-chrome` as the FIRST page target: it
  adds a pill, and `relay-inspect` takes the first page unless given `--page
  <id>`. Pick the real tab by title (winbox:9225, GH MoonieX-Console#9).
- **HARD — on a login or token page, a driver prints tab titles and ids,
  never URLs or raw `/json/list`,** and closes a token-bearing tab by id right
  after use. Meta's Access Token Debugger carries the token in its own URL
  (`?access_token=…`); a worker's error that listed every tab URL printed a
  live user token into its transcript (task-5a0ed790).
  **Why hard:** a credential in a transcript cannot be unshown.
- **QR logins** (TikTok, LINE): the relay switches to QR mode itself; TikTok
  then needs an in-app confirm tap and the QR lives 1–2 min — start the Chrome
  only when the CEO is holding the phone. After the scan TikTok may ask for
  more on the SAME path (`/login/qrcode`): "send a code by email", then 6
  digits. Since Console 6ce00f9 the post-scan wait takes input (taps open the
  phone keyboard, the mirror and type box run), and a text input or an SPA
  route change switches it to the form view. Before 6ce00f9 the page froze
  there (rq-2bebfe9f, rq-ea4f57fd). If a later step still freezes, read host +
  path + title, not the screen, and file it against Console with the request id.
- **"กดไม่ติด"**: read the tab's host+path first (`node scripts/relay-inspect.mjs
  --port N` on the Console host), then think about coordinates.

## 4. Record a page pattern once (layer 2) — you, the requesting session

If the mirror shows the page badly (wrong primary button, clutter, a div
button without a label, a native prompt), write a pattern so the next visit is
right without anyone:

```bash
# on the Console host that holds the Chrome: each box runs its own (Contabo, winbox, the Mac)
node scripts/relay-inspect.mjs --port 9275        # prints the mirror + a skeleton
```

Fill `rules` (label regexes → `prefer` / `hide` / `disabled` + `hint` / `labelTh`,
pattern-level `note` / `nativePrompt`), drop the file as
`data/relay-patterns/<id>.json` next to `console.db` — live within 3 s, no
restart. Good ones go into the repo as seeds (`src/relay/patterns/`, PR to
MoonieX-Console). A pattern only decorates what the page has; it can never add
a control, so a wrong one degrades to the plain mirror. Labels and hints only —
never a value, cookie or QR payload.

## 5. After the login

- **Done is checked only where a cookie rule exists** (Console 6ce00f9,
  `src/relay/sites.js`: TikTok `sessionid` @ `.tiktok.com`, Google `SID` @
  `.google.com`). On those sites the CEO's เสร็จแล้ว closes the request only
  when the cookie is there (matched by name and domain, never the value).
  Otherwise his phone shows "ยังไม่เสร็จ" and the request stays open. `wait`
  prints what backed the close: `<id> done (by operator:CEO; cookie sessionid
  @ .tiktok.com) — continue`. `not verified (no site rule)` means a site with
  no rule; confirm it yourself before going on. Do not use a "logged-in URL"
  as the signal for TikTok: a logged-OUT Chrome stays on
  `www.tiktok.com/tiktokstudio`, title "TikTok Studio", with no redirect
  (probed 2026-10-13 for 15 s, task-531ef8d0). Before 6ce00f9 a Done closed
  the request with no check, and rq-2bebfe9f read "done" with no session.
- Confirm from your side (the site's API/page), not from the relay's banner.
- Quit a Mac Chrome you started — the process, never its profile (§1). Leave
  winbox/Contabo ones only if the task keeps using them; say which port you left up.
- Report in your Skill learning what the mirror got wrong — that is where the
  next seed pattern comes from.

## Field notes
- 2026-11-26 [MISSING] §1 winbox — a home launched over ssh (`node scripts\relay-home.mjs launch line-oa-win`) printed exit 0 and pid 54320 and was gone within minutes; port 9285 refused. Likely cause (unproven): the ssh session job ends the child Chrome. Try launching through the winbox Console / phone เปิด; promote to §1 on a second run · evidence: RUN-20261126-1855-4e89, relay request rq-abdc280d · status: pending
- 2026-09-25 [MISSING] rollout test: two live sessions (Mac cto-95cbbb28, Contabo cto-e1e3d3ef) got the letter cold and both answered in the §0 one-line format within 2 min (one real request — Facebook Dorsine Gobb on mac:9230 — one "not blocked"); the format needs no further explanation in the letter · evidence: GH MoonieX-Console#9 comment 2026-09-25 05:1x → §0 (confirms the line as written; no edit needed) · status: promoted
- 2026-09-25 [MISSING] after a Google login Chrome's own "Sign in to Chrome" intercept (`chrome://signin-dice-web-intercept.top-chrome`) shows up as the first page target, so `relay-inspect` and the pill list can pick it before the real tab; skip `chrome://` / `*.top-chrome` targets · evidence: winbox:9225 04:4x, GH MoonieX-Console#9 → §3 "Sign in to Chrome" intercept (relay-inspect still takes the first page target, Console 567c6f9) · status: promoted
- 2026-09-25 [MISSING] the mirror's first real-site login (Google on winbox:9225) is still unverified; the fake form on Contabo:9250 passed the CEO's test and winbox:9224 ChatGPT came up signed in after his phone flow · evidence: MoonieX-Console 62ea287, GH MoonieX-Console#9 — rejected: a later note records a real-site login through the relay (Facebook on mac:9230, 2026-09-25, session verified by CTO 95cbbb28) · status: rejected
- 2026-09-25 [MISSING] §1 Mac — the first Facebook login through the relay (mac:9230) raised a native macOS Keychain dialog the relay cannot show; start Mac automation Chromes with `--use-mock-keychain` (plus --no-first-run --no-default-browser-check). After the login the tab sat on facebook.com/two_factor/remember_browser/ with the session already valid (c_user + xs present) · evidence: CTO d7dca03f letter 05:24, CTO 95cbbb28 verified Business Suite for asset 1319535331240503 opens → §3 first bullet (flags were already there; incident added) and §5 confirm-from-your-side · status: promoted
- 2026-09-26 [WRONG] §2 "the relay then reports success/failure itself" — for a site that hands the login to Google ("Continue with Google") the default result rule ("off the login URL, stable 5 s") reported สำเร็จ on Google's own sign-in page, three times on contabo:9281 (Infisical). Fixed in Console d127273 (IDP_HOSTS: Google/GitHub/Microsoft/Apple/Facebook/Auth0/Okta pages hold the window open, notice "เว็บส่งไป login กับผู้ให้บริการอื่น"); shipped on Contabo's live main, the Mac owner must pull before the next ff ship. Until every box has it, tell the CEO the phone will stay on Google's page and that the site's own dashboard is the real success · evidence: cto-885ae930, letter docs/ops/letters/2026-09-26-cto-885ae930-to-console-owner-relay-idp-fix.md → §2 exception (fix d127273, artefact) · status: promoted
- 2026-09-26 [MISSING] §1 Browser Home — `relay-home.mjs launch` restores the profile's previous tabs: after OAuth attempts the infisical home came back with three "Sign in - Google Accounts" tabs plus the login tab, four pills on the phone. After a relaunch, `curl http://127.0.0.1:<port>/json/close/<id>` every page but the start URL and confirm `/json/list` shows one · evidence: cto-885ae930 22:09 CEST (same letter, item 2) → §1 Browser Home · status: promoted
- 2026-09-26 [COSTLY] §0 worker blocked on a login — two model workers each polled a login tab for 20–25 min (about 165k tokens) for a login the CEO did not do that night, and everything after the login still needed a model. What replaced it: a detached watcher (`scripts/infisical/watch_login.sh`: `wait_login.mjs --once` every 20 s, up to 12 h) that runs the post-login script and wakes the CTO's tmux pane with one line; the post-login work itself became API calls through the page's own session (`bootstrap_setup_identity.mjs`), so no model waits and none sees a value. A login wait is a shell loop, never a model · evidence: cto-885ae930 workers ac0e7ca4/ac561017, commit 297fa49c → §0 worker line · status: promoted
- 2026-09-26 [MISSING] §0 credentials in tab URLs — Meta's Access Token Debugger puts the debugged token in its own tab URL (`?access_token=…`). A worker's scratch CDP driver raised an "AMBIGUOUS tabs" error that listed every tab URL and printed a live user token into the transcript. Rule for any driver that touches a login/token page: print tab titles and ids only, never URLs or raw /json/list; close token-bearing tabs by id right after use · evidence: task-5a0ed790 REPORT.md line 32 → §3 HARD bullet (irreversible credential exposure) · status: promoted
- 2026-09-27 [MISSING] §0 scope — a Claude Code CLI login (`claude auth login`, needed before Remote Control works) is not a browser login the relay can serve. Over ssh the CLI shows the manual-code URL and waits for the code on stdin, so an agent would hold the auth code; steering the CLI's own browser-open into a relay Chrome was refused by the auto-mode classifier as a bypass (cto-3156a56c), and an interactive scheduled task to open a login window on the desktop was refused as persistence (cto-83a61127). Until Run Inbox P2 lands on winbox (the CEO types the code on the phone), the only route is a person at the desk: desktop shortcut "WINDOWS CTO", /login in its window, accept folder trust · evidence: cto-3156a56c + cto-83a61127 2026-09-27, winbox `claude auth status` loggedIn:false → intro scope line (CLI logins → ALL_Protocol_RunInbox); the "person at the desk" route is NOT folded — it contradicts RunInbox §Hosts (CEO 2026-09-26, commands from the phone only) and is on the CEO list · status: promoted
- 2026-09-28 [WRONG] §4 — "on the Console host (Contabo for winbox/Contabo Chromes)" is out of date: winbox has run its own relay-only Console since 2026-09-25 · evidence: relay-login §1 winbox row, the Console row in hq.yaml (fold worker, session 14cc900f); second sighting 2026-10-26 (rq-7af43d32) → §0 and §4 · status: promoted
- 2026-09-30 [MISSING] §1 Browser Home — `node scripts/relay-home.mjs` is given without its repo: the script lives in MoonieX-Console (Mac `/Users/gob/MoonieXHQ/Projects/MoonieX/Console`, Contabo `/opt/MoonieXHQ/Projects/MoonieX/Console`), not Agents-Core. A browser_operator worker in an Agents-Core worktree looked for it there, concluded "scripts/relay-home.mjs does not exist", and drove the signed-out extension Chrome instead. Write the full path (run it in a subshell `(cd <Console> && node scripts/relay-home.mjs …)`) · evidence: task-195da9cc REPORT (Skill learning, 3rd line) · status: pending
- 2026-09-30 [MISSING] §0 CTO — the requesting CTO launched the champa Browser Home (mac:9280) 14 min AFTER delegating the browser_operator and never sent it the CDP URL, so the worker never knew a login Chrome existed. Launch the Browser Home before `delegate_task` and put `http://127.0.0.1:<port>` in the brief, or send it by mailbox the moment it is up · evidence: session 98e5101f (Sonnet 5.5 CTO) 06:13 delegate vs 06:27 launch, task-195da9cc · status: pending
- 2026-09-30 [WRONG] §2 "The relay then reports success/failure itself with an Error ID" — a drop at the Contabo peer proxy writes NO `RLY-…` row. What the CEO sees: every tap shows 4102 "เครื่องปลายทางตอบช้าหรือหลับอยู่"; what the Mac Console stdout log shows (`~/Library/Logs/mooniex-console-mac.stdout.log`): `session started` → `session ended` 0.4 s apart, over and over. Cause: `sendScanFrame()` sends an unbounded full-page PNG (1,117,791 B on champa.io) past the proxy's 1 MiB `PEER_WS_MAX_PAYLOAD`, and `proxy.js:165-166` maps every non-terminal close to 4102. Same 0.4 s pattern on flow.google.com mac:9223 2026-09-25. Until MoonieX-Console#12 lands, read the started/ended lines, not relay-errors.jsonl · evidence: session 98e5101f 06:33–06:40Z (7 sessions), GH MoonieX-Console#12 · status: pending
- 2026-09-30 [WRONG] §2/§3 — the phone text "เครื่องปลายทางตอบช้าหรือหลับอยู่" (close 4102) does not mean the peer is asleep or Tailscale is off: src/peer/proxy.js maps EVERY non-terminal upstream close to 4102. On mac:9280 the Mac accepted the session and closed it 0.4 s later because the first `scan:frame` (full-res PNG, 1,117,791 B on champa.io at 1280x757) exceeded the proxy's 1 MiB maxPayload (close 1009). Read the Mac's `[relay] session started/ended` lines before blaming the network; shrink the Browser Home window (800x700 = 579,571 B) as the workaround · evidence: session cto-8a3b20f6, GH MoonieX-Console#12, LungNote 42a1216f · status: pending
- 2026-09-30 [MISSING] §1 — a Browser Home is HEADLESS (`--headless=new`): there is no window on the desktop, so a CEO at the Mac who is told "Chrome is open" sees nothing; say so and point at the phone pill. Also the Chrome a worker drives through the claude-in-chrome extension has no CDP port and cannot be served by the relay: create a Browser Home (`node scripts/relay-home.mjs create <id> --label … --url …`, run from the Console repo) and have the worker drive it over CDP (worker's report: relay-home.mjs is absent from the agents worktree) · evidence: task-195da9cc (GH Agents-Core#187), relay-home champa pid 13942 · status: pending
- 2026-09-30 [MISSING] §deploy — the three Consoles that carry the relay do not update the same way. Mac: `git pull --ff-only` in `Projects/MoonieX/Console`, then `launchctl kickstart -k gui/501/com.mooniex.console-mac`. winbox: its `origin` is a local bundle (`C:\Users\passg\console.bundle`), not GitHub, so `git fetch origin` fails with "does not appear to be a git repository". Update it with `git bundle create` on the Mac, scp the bundle, fetch it and fast-forward, then `schtasks /run /tn MooniexConsole`. That task was found stopped (Last Result -1073741510 = Ctrl+C exit), so winbox relay was down until it was restarted. Contabo: the checkout carries unpushed commits, so never rsync over it with `console-deploy.sh sync` · evidence: Console 1e965b5 deploy, session cto-92788a12, winbox node pid 18992 after start · status: pending
- 2026-09-30 [MISSING] §patterns — the seed patterns (`google-passkey.json` and others) had English-only labels (`^continue$`, `try another way`), but the CEO's Google pages are Thai ("ดำเนินการต่อ", "ลองวิธีอื่น"). Nothing guarded the passkey page, so "ดำเนินการต่อ" opened a native WebAuthn prompt inside the headless Chrome that the phone could never see, and the relay froze. Also `\b` after a Thai letter never matches (it is an ASCII word boundary), so Thai entries in `mirror.js` PRIMARY_LABEL could never fire. Every label regex is bilingual now, and a Thai caption ends with `(?![a-z0-9_])`, not `\b` (docs/relay.md §7) · evidence: CEO report 2026-09-30 08:36Z, fix task-046fcae6 (6f672c8), merged 34c8eb1 · status: pending
- 2026-09-30 [MISSING] §3 — since 34c8eb1 the relay no longer decides login success. A session ends only on the phone's "เสร็จแล้ว", an operator close, `E_TARGET_GONE`, or `E_IDLE` (5 min with no client message). A passkey, native or first-password page shows a Confirm card once per origin+path, and Confirm rejects the held `credentials.get/create` with `NotAllowedError` (22–51 ms on real Chrome). No CDP mechanism can reject a WebAuthn call (4 variants hung past 8 s), so the in-page wrapper is the only lever · evidence: task-046fcae6 report, test/relay-webauthn-chrome.test.js · status: pending
- 2026-09-30 [MISSING] §deploy — second sighting: the winbox Console was down again at 23:1x TH. `MooniexConsole` showed Ready with Last Result -1073741510 (console window closed or Ctrl+C), and no node was listening on 8443. Boot time was 09-29, so this was not a reboot. The task has a logon trigger only, so nothing restarts it after the window closes. Before trusting winbox relay, check `netstat` for :8443 and run `schtasks /run /tn MooniexConsole` · evidence: deploy 34c8eb1, node 13820 after start · status: pending
- 2026-09-30 [COSTLY] §1 Browser Home on winbox — a Browser Home launched from an ssh session dies when that session ends (Windows session 0, no desktop); the CEO's phone tap on เปิด is what makes it stay. Do not try to launch `fb-dorsine` from ssh to save him the tap · evidence: CMO c7879552, Facebook page rename, 2026-09-30 (n=1) · status: pending
- 2026-10-01 [MISSING] §1 "check whether it is still signed in before you ask" — for a site that logs in through Google, the quick check is the tab host: the champa Browser Home (mac:9280) came back with its only page on the Google sign-in host, meaning the Google session had expired and champa was signed out. Read host + title (never the URL) from `/json/list`; an IdP host on the only tab = ask the CEO for a relay login · evidence: session 671f688f, CEO relogged champa + a new higgsfield home mac:9281 · status: pending
- 2026-10-01 [MISSING] §1 Browser Home — the stop verb is `quit`, not `stop` (`relay-home.mjs list | create | launch | url | quit`); `quitHome` removes only the pidfile, the profile and its login stay. Also: stop the Home that holds a paid account while a worker builds a spend script, so nothing can fire by accident · evidence: session 671f688f, Console src/relay/homes.js:201/235, task-03b721a0 · status: pending
- 2026-10-01 [MISSING] §deploy — third sighting: the winbox Console was down again at 03:5x TH, about 4 h after the 23:19 restart. Contabo logged `peer winbox-4a7c2e91: timeout`; `MooniexConsole` showed Ready with Last Result -1073741510 (STATUS_CONTROL_C_EXIT: the console window was closed or got Ctrl+C). `schtasks /run /tn MooniexConsole` brought it back and Contabo logged `0 sessions (up)`. Three sightings agree, so the task needs a hidden-window or service launch; until then, check `schtasks /query /tn MooniexConsole /v` before telling the CEO a winbox pill works · evidence: cto-92788a12, Console c5b62f3 deploy · status: pending
- 2026-10-01 [MISSING] §deploy — after a Console deploy, the CEO's phone kept /relay open from before it (the page is installed as a home-screen app via manifest.json, which does not reload on its own), so it ran the old relay.js and showed no login requests, although `GET /api/relay/targets` through the front door returned both. After every relay deploy, tell the CEO to close the app from the app switcher and reopen it, until the page reloads itself on a build-id change (asked of task-8cf9ba1a) · evidence: Console c5b62f3, rq-81ae5731 + rq-f4187f3e present in the front-door JSON · status: pending
- 2026-10-01 [MISSING] §recipes — the login-recipe replay passed its Google-SMS fixture (800/800) but broke live on the first try. The fixtures draw instantly; real Google redraws the passkey page after the passkey call is turned down and slides fields in after the URL changes, and the replay clicked on the first fresh mirror. The server also skips a click on a vanished node without saying so (`if (!at) continue`), and a replay that ends posts nothing, so the DB (uses=0, fails=0) cannot say which step died. Test pacing against slow-drawing fixtures, and have each run report back before trusting a replay · evidence: CEO live test hf-replay :9285 22:48Z, recipe 631fa706 stuck at step 5 pk/presend; fix task-394641e1 · status: pending
- 2026-10-01 [MISSING] §0/§2 — the worker line never says a Chrome is listed on the phone only while a login request is open (Console docs/relay.md §10: `node scripts/relay-request.mjs open --port N --account "…" --why "…" --by <sid>`; `--home <id>` for a Browser Home). Mac CTO 671f688f started mac:9224 and gave the pill text; the CEO saw nothing for about 15 min until rq-e6e84b4c was opened. Whether a stopped Browser Home with no request shows on the phone is untested · evidence: MoonieX-Console#18, session c4432bad 2026-10-01 16:2x TH · status: pending
- 2026-10-01 [MISSING] §recipes — the login-recipe replay passed its Google-SMS fixture (800/800) but broke live on the first try. The fixtures draw instantly; real Google redraws the passkey page after the passkey call is turned down and slides fields in after the URL changes, and the replay clicked on the first fresh mirror. The server also skips a click on a vanished node without saying so (`if (!at) continue`), and a replay that ends posts nothing, so the DB (uses=0, fails=0) cannot say which step died. Test pacing against slow-drawing fixtures, and have each run report back before trusting a replay · evidence: CEO live test hf-replay :9285 22:48Z, recipe 631fa706 stuck at step 5 pk/presend; fix task-394641e1, fixed in 0445d32 (settle + run-result + recorded ends), CEO passed the live retest 2026-10-01 · status: promoted
- 2026-10-01 [WRONG] intro "Not for a CLI login (… `gh auth login`, a device code)" — a gh device-code login went through the relay without any code appearing in chat. Steps that worked:
  1. The CEO signed in to github.com on Browser Home github-win (winbox:9282, rq-6ca3ec1f).
  2. The session ran `gh auth login -h github.com -p https -w` detached and read the user code from gh's own output.
  3. It filled the code on /login/device over CDP.
  4. The token went to the Windows keyring, and no model saw it.
  Traps:
  - A "Verify Session → Continue" page comes first.
  - The code goes into 8 one-character inputs `user-code-0..8`; index 4 is the dash.
  - On headless Chrome, "Authorize github" stays `disabled` until `Page.bringToFront` plus `Emulation.setFocusEmulationEnabled`, followed by a real `Input.dispatchMouseEvent` click. A JS `.click()` does nothing.
  This is n=1 and covers only a device-code flow, where the session never holds the token · evidence: session cto-2c6b9f03, `gh auth status` = PASAKON (keyring), push 656dbe0 to MoonieX-Option · status: pending
- 2026-10-01 [MISSING] §0 — second sighting for the request rule: a RUNNING Browser Home (github-win, winbox:9282) with no request sat folded under "อื่น ๆ", and the CEO reported "Relay ไม่ขึ้น". `relay-request.mjs open --home github-win --port 9282 …` (rq-6ca3ec1f) moved it to the top. That is already the §0 rule (IRON §60) · evidence: session cto-2c6b9f03 · status: promoted
- 2026-10-01 [COSTLY] §0 "waits in a detached shell loop" — on winbox, Claude Code itself can kill that loop:
  - `relay-request.mjs wait rq-6febdfb4 --timeout 21600` ran as a Claude Code background shell.
  - A second CTO session started on the box, and the harness killed the wait "because the system is running low on memory".
  - Nothing told the CEO the wait had stopped.
  On winbox, start the wait outside the Claude process, or ask the CEO to say Done in chat · evidence: session cto-2c6b9f03, task brwk3wnay; second run winbox CTO 57ec0d4e 2026-10-26: the `Start-Process` waiter for rq-cef978be survived, the Claude-side watcher (bek39qvvf) was stopped at 0.56 GB free → §0 rule · status: promoted
- 2026-10-01 [MISSING] §2 — since Console task-0601cec6 (merged 2026-10-01 03:49) the phone lists a Chrome only while it has an open **login request**; a Chrome up on its port with a TikTok login tab (mac:9224) was invisible to the CEO until `node scripts/relay-request.mjs open --port <port> --account "<which>" --why "<clause>" --by <session>` was run from that box's Console checkout (Console docs/relay.md §10). §2 should say: open the request right after the Chrome is up, then name the pill; `relay-request.mjs wait <rq-id>` is the zero-model wait · evidence: session 671f688f, rq-e6e84b4c, CMO c4432bad report "CEO does not see the pill" · status: pending
- 2026-10-01 [MISSING] §3 "Sign in to Chrome" intercept — on contabo:9284 (Tailscale via Google) `/json/close/<id>` answered "Target is closing" but the `signin-dice-web-intercept.top-chrome` page stayed listed; it cannot be closed over CDP, so pick the real tab by host instead. `/json/close` also needs the FULL target id, the 8-char prefix silently does nothing · evidence: session e6754203, Browser Home `tailscale` · status: pending
- 2026-10-03 [MISSING] §intro CLI logins — second sighting, new shape: a Colab CLI sign-in rewritten to use a localhost redirect (InstalledAppFlow.run_local_server, the sign-in tab opened in a relay Browser Home over CDP, so no agent would see the code or the token) was still refused by the auto-mode classifier as Auto-Mode Bypass. Every CLI OAuth through the relay is out, whatever the redirect, until the CEO adds a permission rule for it · evidence: session addb58de, Browser Home `colab` mac:9286 (quit, profile kept), task-c99d48d6 · status: pending
- 2026-10-04 [MISSING] §0/§3 — the relay form mirror could not take a signup OTP (CEO: "ระบบ OTP ในหน้า relay ไม่รองรับ"), so he typed the 6-digit code into chat for an agent to enter; the agent's CDP attach to that tab to read the form was refused by the auto-mode classifier ([Security Weaken]), so the code was not used. The recipe rule "pause at 2FA/SMS, resume after the CEO confirms" has no working path for an OTP field until the mirror renders it. Do not retry the attach another way; offer the CEO: type it on the phone once fixed, sign up on his own phone and send screenshots, or add a permission rule himself · evidence: GH MoonieX-Console#21, rq-6c31c0a5 (Browser Home seaaii, contabo:9286), session cmo-3c1fc6bc 2026-10-04 · status: pending
- 2026-10-05 [MISSING] §OTP step — the relay form mirror could not take a verification code (Console #21). The cause was found with no access to the CEO's tab: local fixture pages run on a throwaway headless Chrome through the real relay. A row of 4–8 `maxlength=1` boxes showed as N one-character phone fields, so a pasted code landed only its first digit; an `opacity:0` / <2px code input over drawn slots was dropped from the mirror. Fixed in Console 104ae19 (PR #22): one "รหัส OTP" field, one digit per box. A recipe can now pause at an OTP step and the CEO types the code in the mirror, never in chat. Any other OTP widget that still fails: add its layout to `test/relay-otp-chrome.test.js` first · evidence: task-2f1a8586, RUN-20261004-1712-4953 · status: pending
- 2026-10-05 [MISSING] §0 scope — a native Windows app sign-in (Xbox app / WAM dialog, needed to install Minecraft Bedrock, a GDK game not in winget) on winbox is outside the relay, which only screencasts Chrome pages. Routes: Windows SSO when the logged-in Windows Microsoft account owns the product, or a person at the desk · evidence: session cto-f39cb080, winbox account check 2026-10-05 · status: pending
- 2026-10-06 [MISSING] §0 — a Contabo worker owned by a Mac CTO cannot letter it through `lib.mailbox` (host-local); SendMessage to the ListAgents Remote Control name (`MAC CTO #f39cb080 (...)`) delivered the relay-login line · evidence: task-ab26b241, msg 0707ce9e · status: pending
- 2026-10-13 [MISSING] §5 After the login — the relay can close a request "done (by operator:CEO)" while the Chrome holds no session: tiktok-bl:9282 had no `sessionid`/`sid_tt` cookie (names only, never values) and TikTok Studio redirected to /login. Confirm from your side before reading anything as logged in: list the cookie names over CDP and open the target page once · evidence: rq-2bebfe9f, Contabo home tiktok-bl, 2026-10-13 → §5 rule "Done is checked only where a cookie rule exists" (artefact: Console 6ce00f9, task-531ef8d0) · status: promoted
- 2026-10-13 [MISSING] §3 QR logins — a TikTok QR scan was followed by TikTok asking for an email code (6 digits) and the mirror froze at that step; the second request rq-ea4f57fd failed the same way (CEO, via COO). A relay bug, with the CTO; do not file a third request until the CTO says it is fixed · evidence: rq-ea4f57fd, rq-2bebfe9f → §3 QR logins (artefact: Console 6ce00f9, post-scan wait takes input, task-531ef8d0) · status: promoted
- 2026-10-13 [MISSING] mirror changes — the decisive pre-merge check for a `MIRROR_SCRIPT` change is to run the base and branch scripts on the LIVE Browser Home tab over CDP (`Runtime.evaluate` → `sanitizeMirror`) and print only kind, label length, a first word that holds no `@`/`*`, and geometry. TikTok's "Verify it's really you" went from 0 elements to Email 448x79 + Password 448x56. It touches nothing but `data-relay-i` attributes, and no relay session is opened. A label pass must use `innerText` of a rendered element, never the `textContent` fallback that `txt()` keeps for the selector pass · evidence: task-cbfbc6a9, merge d0aa72d, session cto-bbc13eb7 scratchpad live-mirror.mjs · status: pending
- 2026-10-13 [MISSING] §3 "กดไม่ติด" — on Contabo `node scripts/relay-inspect.mjs` dies with "ReferenceError: WebSocket is not defined" under the box's default Node 20: run `node --experimental-websocket scripts/relay-inspect.mjs …` (or /opt/node-v22). Since Console 82350ac every run click logs one line, `[relay] click step: hit=self|covered via=mouse|page` (journalctl -u mooniex-console): read it before thinking about coordinates — no line = the run never reached a click step; via=page = Chrome's press produced no click on the element and the page click was used; hit=covered = something lay over it. The red outline TikTok draws on its dialog after a tap is its own :focus-visible ring, not an error. Live result: the CEO's Email tap at 19:53:20 CEST logged `hit=self via=page` (Chrome's own press again reached no click), the page click opened the code step, and rq-eec4d7ae closed done on a sessionid cookie · evidence: session cto-9819de5e, Console #24 round 3 (400bcaf / 82350ac) · status: pending
- 2026-10-13 [MISSING] §1 keep the profile — a Browser Home that was signed in goes stale with no signal: the Clerk `__session` cookie is still present while every account page redirects to `/auth/sign-in` (Higgsfield mac:9281, signed in 10-01, signed out by 10-13). Check sign-in by loading an account URL and reading where it lands, never by cookie names; `relay-request.mjs open --home <id>` + `wait <id>` in a background shell then wakes the session when the CEO taps เสร็จแล้ว (rq-46287e64, exit 0) · evidence: session cto-671f688f 19:00–19:10 ICT · status: pending
- 2026-10-14 [MISSING] §5 / wait — `relay-request.mjs wait <id>` exits 0 only when the CEO finished (`done`), 2 on timeout; run in the background with a trailing `echo "wait-exit=$?"` the harness reports "completed (exit code 0)" even on a timeout, so read the `wait-exit=` line (or the "done by operator" line) before acting; then confirm the cookie by NAME from your side. A request waiting on TikTok's "Verify it's really you" stayed open ~10 h across two mirror fixes (Console d0aa72d, 82350ac) before the CEO's tap landed, so give `--timeout` up to 7000 and re-arm instead of re-filing · evidence: rq-eec4d7ae, CMO c4432bad 13–14 Oct (done 19:53 CEST by operator:CEO) · status: pending
- 2026-10-14 [MISSING] §0 / Console docs/relay.md §10 — once the Console role gate is on (the marker file `data/relay-role-gate.on` next to relay-requests.json; the env no longer switches it; built on agent/developer-task-fabda3b9 e56e500 + 8521bb0, off until the CEO's OK), `relay-request.mjs open|close --by` must be the caller's own id: `"$CXO_ROLE-$CXO_SESSION_ID"`, and for a CTO session from cto-claude.sh (no CXO_SESSION_ID) `"cto-$CTO_SESSION_ID"`. Any other id is refused (exit 4), a worker cannot open or close at all, and a Project Head opens only an account its C-level put on the project's list (`relay-request.mjs allow --project P --site S --account A --home H`), naming the Chrome with `--home` only (`--port`/`--via` refused), and closes only its own requests. Rewrite §0's `--by <sid>` before the marker file is created, or every session is locked out · evidence: task-fabda3b9 report, Console e56e500, 8521bb0 (CTO id, found at PH review) · status: pending
- 2026-10-26 [WRONG] §4 (second sighting of the 2026-09-28 note): on Contabo's Console, `relay-request.mjs open --via winbox --port 9224` answers "no tunnel to winbox:9224 (RELAY_CDP_VIA)", and its role gate printed "off". A winbox Chrome's request opens on winbox's own Console over ssh and lists as open there (rq-7af43d32). Contabo logged peer winbox-4a7c2e91 as up, with some timeouts · evidence: rq-7af43d32, CMO d55bf0c1 → §0, §4 · status: promoted
- 2026-10-26 [MISSING] §0 — a request opened while its Chrome is dead never reaches the phone: rq-528ce3e8 was opened on winbox while :9224 had no listener. Check the port answers before opening the request · evidence: PH 3511068d letter 10:39Z · status: pending
- 2026-10-26 [MISSING] §1 — before a Cloudflare request, read the tab's title, host and a `__cf_chl`-in-query flag, never the URL. The :9224 check had cleared on its own by 10:41Z (chatgpt.com/c, no token) · evidence: rq-7af43d32 closed as dismissed · status: pending
- 2026-10-26 [MISSING] §1 "First, find a login that already exists": winbox's Console checkout (`C:/Users/passg/MoonieXHQ/Projects/MoonieX/Console`, at 0445d32) has no `scripts/relay-inventory.mjs` (only relay-home, relay-inspect, relay-lite-seed, relay-request, relay-ui-shot), so step 1 cannot run there. Until that Console is updated, the check on winbox is the account's own profile: here the IQ bot profile's engine error screenshot showed the IQ login page, so the session had expired, and the request went out with `--port 9231` (no Browser Home) · evidence: winbox CTO session 57ec0d4e, rq-cef978be · status: pending
- 2026-10-27 [MISSING] §0 / wait — the winbox waiter `Start-Process cmd.exe "/c node scripts\relay-request.mjs wait <id> --timeout 7000 > out 2>&1 & echo wait-exit=%errorlevel% >> out"` wrote `wait-exit=0` after a TIMEOUT: cmd expands `%errorlevel%` when it parses the whole line, before node runs, so the line always shows the old value. The 10-14 note's "read the wait-exit= line" does not hold for this form; the true signal was the stderr line "is still open after 7000 s". Use `cmd /v:on /c "… & echo wait-exit=!errorlevel!"` (tested: `node -e "process.exit(2)"` gives parse-time 0, delayed 2), or PowerShell `Start-Process -Wait -PassThru` and write `$p.ExitCode` · evidence: rq-cef978be.wait.txt (session 57ec0d4e scratchpad); `relay-request.mjs list` still showed rq-cef978be open on 10-27 12:12 · status: pending
- 2026-10-27 [MISSING] §1 — closing a Chrome's LAST page by id (`/json/close/<id>`) quits the whole Chrome. On winbox:9224 the frozen foreign tab F515201C was the only `type == "page"` target left (the rest were service workers and offscreen targets); RUN-20261027-0434-b3db closed it ("Target is closing"), chrome.exe with `--remote-debugging-port=9224` exited, the EP01 upload lost its browser, and the relaunch cost a second card (RUN-20261027-0449-54b5: pc-lease take, `schtasks /Run /TN MooniexRelayChrome9224`, give-back). Before any close by id, count the page targets; if it is the last one, open a blank tab first (`curl -X PUT "http://127.0.0.1:<port>/json/new?about:blank"`) · evidence: RUN-20261027-0434-b3db output, PH#3511068d letter 2026-10-27T04:44Z · status: pending
- 2026-10-27 [MISSING] §1 Browser Home — the `fal` home (contabo:9290) cannot serve a quick headless read of the fal dashboard. `relay-home.mjs launch fal` restored 15 leftover pages (fal dashboard, Vercel Security Checkpoint, Higgsfield, Google account). A new page to fal.ai/dashboard/billing stayed on "Vercel Security Checkpoint" after 6 s, and a second run with a 50 s wait hung in Playwright `connect_over_cdp` + title() over the 15 pages until `timeout 150` killed it. Close the restored pages first (titles and ids only), or read the balance another way. Until the guard's fal key sits on the funded account, a fal spend card declares `--spend-balance-after` and says where the number came from · evidence: CMO cmo-fresh 13:10-13:18 TH, card RUN-20261027-0619-ef69 (balance from the credit ledger + job ledgers, not the dashboard) · status: pending
