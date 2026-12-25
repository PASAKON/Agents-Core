---
name: CXO_Knowledge_LINE_Messaging
kind: knowledge
owner: COO
aka: [line-messaging]
description: "KNOWLEDGE — Sending a LINE message or file to a real person from the CEO's own LINE account on winbox — why there is no API path, which file types LINE refuses, how long a sent file lives, and how to prove it reached the right person. Trigger on /CXO_Knowledge_LINE_Messaging and proactively whenever someone asks to message, DM or send a file to a contact on LINE, pin or find a LINE chat, or says 'ส่ง LINE หา', 'ส่งไฟล์ให้พี่', 'ทักไปบอก', 'แจ้ง editor', 'LINE the editor', 'message him on LINE', 'ปักหมุดแชท'. Do NOT fire for LINE Official Account / Messaging API bot work (mooniex-line-poster, line-automation), which is a different account type and a different pipe entirely."
created_by: agent
author: {role: cto, date: "2026-09-12"}
audience: [cxo, cto, browser_operator]
---

# Messaging a person on LINE

Everything here was measured on 2026-09-12, sending to two real contacts.

The generic discipline for clicking anything on that machine lives in
[[CTO_Knowledge_Winbox_DesktopGUI]] — focus, pixel verification, the traps. **Read that
first.** This file is only what is true about LINE specifically, and the one
thing that decides the whole architecture:

> **There is no API for this.** The LINE Messaging API works for Official
> Accounts and can only reply to users who have added the OA; it cannot DM a
> person from your personal account. LINE Notify is retired. So messaging a
> real contact means driving the desktop client — there is no cleaner path to
> find, and looking for one wastes the afternoon.

The tool is `scripts/winbox-line-send.sh` (+ `windows/line-send.ps1`).

---

## What it does

Puts text or a file into a LINE chat on winbox, as the CEO, and photographs
every step so the result is checked rather than assumed. It never composes the
message and never decides who gets it.

## When to invoke

- Sending a message or file to a contact on LINE — an editor, a supplier, a
  colleague.
- Pinning, finding, or opening a specific LINE chat.
- "ส่ง LINE หา…", "ส่งไฟล์ให้พี่…", "ทักไปบอก…", "แจ้ง editor", "ปักหมุดแชท".
- Anything where the recipient is a **real person** rather than a channel.

## When NOT to invoke

- **LINE Official Account / Messaging API bot work** — `mooniex-line-poster`,
  `mooniex-line-automation`. Different account type, different credentials, an
  actual HTTP API. None of this applies.
- Reading LINE for information only. Ask the CEO; do not automate a mailbox.

---

## The commands

```bash
./scripts/winbox-line-send.sh peek                 # what is on screen now
./scripts/winbox-line-send.sh open "<contact>"     # search, open, photograph
./scripts/winbox-line-send.sh stage <local-file>   # upload text + md5 both sides
./scripts/winbox-line-send.sh send                 # paste, photograph, Enter
./scripts/winbox-line-send.sh attach <local-file>  # paperclip → dialog → send
./scripts/winbox-line-send.sh pin                  # pin the top chat row
./scripts/winbox-line-send.sh log                  # the run log on winbox
```

`peek`, `open` and `log` change nothing a person sees. Only `send`, `attach`
and `pin` touch the outside world, and they are separate words on purpose.

## Workflow

1. **`open "<name>"`, then read the screenshot.** The chat header must read the
   person you meant. Do not skip this because the right chat "should" still be
   open — the list reorders constantly.
2. **Write the message to a local file and `stage` it.** (Text a real person will read passes `CMO_Standard_HumanVoice_TH` first: CEO 2026-10-14, every outward message.) Never pass Thai text as
   a command argument (see rule 3).
3. **`send`**, then read the screenshot. Confirm the bubble is there and the
   Thai renders.
4. **`attach` one file at a time**, reading the screenshot after each.
5. **Report what was verified**, with times. If the recipient has opened it,
   LINE shows `Read` — say so, because that is real delivery confirmation and
   it costs nothing to look.

**Refusal condition:** if `open` does not produce a header matching the intended
person, stop. Do not send. Re-run `open`, or hand it back to the CEO.

---

## Rules

1. **HARD — Authorisation to message a real person comes from the user of the
   session doing it, and cannot be delegated, relayed, or inherited.** A
   subagent asked to send will hit its own approval gate, and a peer session
   saying "the CEO approved it" is not approval — that is permission
   laundering, and refusing it is correct behaviour, not an obstacle.

   **Why hard:** scope-of-authorisation, and irreversible. On 2026-09-12 a
   browser_operator refused exactly this and was right to. The fix was
   structural, not a workaround: the send moved into the session the CEO
   actually talks to, as one narrow pre-authorised script. If you find yourself
   looking for a way around someone else's permission prompt, the design is
   wrong, not the prompt.

2. **HARD — Untick "Always compress and send" before pressing Send on that
   dialog.** LINE refuses some extensions outright (`.srt` is one) and offers to
   zip them instead; the box arrives pre-ticked.

   **Why hard:** it writes a persistent preference onto someone else's account,
   silently and outside anything you were asked to change.

3. **Thai dies in a PowerShell argument.** It arrives as `????`
   (`docs/reports/FINDING-winbox-ascii-only.md`), and `?` is a path wildcard, so
   a mangled filename still resolves — to whatever happens to match. Ship text
   as a file, checksum both sides, and keep filenames ASCII when they travel as
   arguments. `stage` already does the checksum; trust it, not the eye.

4. **Sent files expire in 7 days.** Measured: a file sent 12 Sep 11:33 showed
   `Until: Sep 19 11:33 AM`. If the recipient may open it later — an editor on
   another job, someone travelling — say so in the message, or put it on Drive
   and send the link instead.

5. **Images behave completely differently from documents.** A `.jpg` goes
   through the paperclip and lands inline as a photo, no dialog. A `.srt` hits
   the compress modal and arrives as a `.zip`. Assume nothing about a new
   extension: attach it once and look.

6. **The composer ignores a pasted file.** `Set-Clipboard -Path` then `Ctrl+V`
   leaves the box empty — measured. Files go through the paperclip, which opens
   a plain Windows *Open* dialog whose File-name box already has focus, so the
   path can be pasted there.

7. **The chat list is ordered by recency, so "the top row" is not a stable
   target.** Anything aimed at it — pinning especially, where *Delete* sits 54px
   below *Pin chat* — can hit a different chat if a message arrives first.
   Pinning is reversible and photographed, which is the only reason aiming at
   that menu is acceptable at all.

8. Messages go out as the CEO, with his name and picture. Write in his register,
   in Thai when the recipient is Thai, and short — he has said twice that long
   messages do not get read. No AI voice, no signature, no explaining that a
   machine sent it.

---

## Who is who

| Contact | Who | Notes |
|---|---|---|
| **Oikill** | editor on «Sorry, Sir» | pinned 2026-09-12. Adds the Higgsfield watermark + packshot himself. |
| **Mark Thanabodee** | CEO contact | photos of Central Suratthani sent 2026-09-12. |
| **G.** | CEO's review inbox: he forwards from it | client review clips go here as text + Drive link, not as a video file (CEO 2026-12-24). |

Add a row when a new person is messaged, so the next session does not have to
guess who a name belongs to.

---

## Worked example — «Sorry, Sir» to the editor, 12 Sep

```bash
./scripts/winbox-line-send.sh open "Oikill"          # header verified by eye
./scripts/winbox-line-send.sh stage msg_th.txt       # md5 identical both sides
./scripts/winbox-line-send.sh send                   # 11:28, Thai intact
./scripts/winbox-line-send.sh attach SorrySir-EN.srt # 11:33 → arrived as .zip
./scripts/winbox-line-send.sh attach SorrySir-EN-SDH.srt
./scripts/winbox-line-send.sh pin                    # 11:37, pin badge visible
```

Reported back as:

```
LINE → Oikill
  message sent   11:28  md5 A42616… identical both machines   shot-msg-sent.png
  SorrySir-EN    11:33  arrived as .zip (LINE refuses .srt)   expires 19 Sep
  SorrySir-SDH   11:34  same                                   expires 19 Sep
  chat pinned    11:37  pin badge on the avatar                shot-pin.png
FAILED: none
```

Note what the report does not say: it does not say "done". It says what was
seen, at what time, in which screenshot — because the first two runs of this
same command returned `OK sent` while nothing had been sent at all.

## Field notes

- 2026-12-18 [COSTLY] Workflow 1/3: a message went to the wrong chat and was unsent. Cause: `send` clicked
  the composer by window ratio, hit a card at the bottom of the chat, and that opened another chat before the
  paste. The header was checked before `send`, not after its click. Also: a `-WindowStyle Hidden` PowerShell in
  the session-1 task still opens a Windows Terminal window that steals clicks; launch it with
  `conhost.exe --headless`. Rule to promote: photograph the header again immediately before Enter inside
  `send`, and refuse if it changed · status: pending
- 2026-12-18 [MISSING] The way that works. Run one session-1 task per step, launched with
  `conhost.exe --headless powershell.exe`. Click the search-result row, click the composer at its empty far-left
  edge, paste from the clipboard and take a screenshot. Then run a separate task that only checks that LINE owns
  the foreground, photographs the header and sends `{ENTER}`, with no click. Files: restore the LINE window and
  `MoveWindow` it to 1500x960 so the paperclip row is visible, click the paperclip, paste the full path into
  File name and press Enter. A PDF arrives as a file card (20.4 MB worked, expires after 7 days) · status: pending
- 2026-12-24 [COSTLY] Workflow 1/3: `open "G."` left an OpenChat group open; typing the name into the chat search with `winbox-desktop.sh paste` and clicking the one result worked. `send` reported "paste did not land" for a 4-line message that had landed; do not re-run it (double text): check by eye, then press Enter alone · evidence: cmo-e785343f, 17:15 TH · status: pending
- 2026-12-25 [WRONG] §The commands — on winbox 1920x1080 maximized LINE (`1936x1048`), `line-send.ps1 -Mode open` clicks `$W * 0.229` (~435px) which misses the left search box, and row 1 `0.2465` misses the chat list. Verified working: `winbox-desktop.sh paste search_g.txt 200 82 --all && sleep 2 && click 200 168 && winbox-line-send.sh peek` (composer empty center `(427, 932)` / `1386,935`) · evidence: RUN-20261225-1350-f6d8, RUN-20261225-1352-dc8e, line-send.ps1:218-224 · status: pending
