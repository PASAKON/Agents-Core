---
name: CMO_Procedure_ClientScript_Handoff
kind: procedure
description: 'PROCEDURE — Write and revise client/broker scripts as Google Docs, and deliver finished clips via /run client-copy-card (1 EP = 1 quiet card). Trigger on /CMO_Procedure_ClientScript_Handoff, "ส่งงานลูกค้า", "สคริปต์ลูกค้า", "ส่งให้โบรกตรวจ", "อันนี้จากลูกค้า".'
owner: CMO
audience: [cmo, content_strategist, script_writer, developer]
created_by: agent
author: {role: project_head, date: "2026-11-25"}
improved_by:
  - {role: cmo, date: "2026-12-26", what: "CEO order O-20261226-1936-a1a1 & Q-20261226-1225-c8c1 (PR #1179/#1180): RETIRED LINE G. and Telegram forwarding permanently; finished client video+cover handoff now uses pipe client-copy-card (tools/client_copy_card.py, --template client_copy --quiet, strict 1 EP = 1 card, pure payload validator blocking conversational greetings)"}
aka: []
---

# Client / Broker Sponsored Script & Finished Clip Handoff

Input: Client/broker campaign brief (PDF/images/text), client revision notes, or CEO-approved finished client video+cover | Output: `N` shared Google Docs (`anyoneWithLink` = `reader`) inside canonical `ALL DRAFT/<CHANNEL>/<CLIENT> [1..N] | <Topic>/` Drive folders + **`N` separate pure copy-ready blocks (chat on Script rounds; `/run` `client-copy-card` for every finished client video+cover - LINE `G.` and Telegram forwarding retired permanently)** | Tools: `tools/mpk_script_doc.py`, `tools/client_copy_card.py` (pipe `client-copy-card`), `scripts/gdrive-bridge/ilag_sync.py`.

## When to invoke / when NOT to

- **Invoke** whenever writing a batch of sponsored video scripts for a client/broker (`Bitunix`, `Exness`, `AXI`, `Eightcap`, `EBC`, etc.) OR whenever the CEO relays revision feedback from the client (`"อันนี้จากลูกค้า"`, `"ลูกค้าขอเพิ่ม..."`, `"ส่งให้โบรกตรวจ"`).
- **Do NOT invoke** for internal non-sponsored episodes (`CMO_Standard_BlackLiquidity_Script`, `CMO_Workflow_KhaoHomEpisode`) or post-render TikTok video queuing (`CMO_Procedure_MoonieXPoster_Queue`).

## Steps

1. **Audit Brief Compliance & Channel Voice DNA**
   - Extract all mandatory talking points, CTA lines, slogans, and **strictly forbidden words** from the client brief (e.g., if a CFD brief forbids crypto terms like `"แพลตฟอร์มคริปโต"` / `"กระดานเทรดคริปโต"`, enforce a hard regex check with `0` hits).
   - Research current viral news/posts matching the channel's real style (e.g., `@mypasakon` 10-year trader storytelling: `[Hook 0-6s]` -> `[Context / Viral Insight]` -> `[Value / Real Trader Math]` -> `[Bridge & Live Product Review Tie-in]` -> `[CTA + Mandatory Brand Closing + CFD Risk Disclaimer]`).
   - Run `CMO_Standard_HumanVoice_TH` checks (zero em-dashes `—`, zero `« »`, short spoken breath lines).
   - Apply `CMO_Rules_TikTok_Hashtags`: **maximum 5 `#tags`**, Slot `#1` = `#MYPASAKON` (or channel brand), Slots `#2`–`#4` = 3 viral search-matched topic keywords, Slot `#5` = `#<ClientBrand>`.
   - *Stop if* any forbidden client word, banned AI punctuation, or `>5` hashtags remain.

2. **Create Shared Google Docs & Request Drive Folder Approval (`CXO_Rules_GDrive_Filing`)**
   - On Round 1 (before folder names are approved under `CXO_Rules_GDrive_Filing` Rule 3): create the `N` Google Docs (`application/vnd.google-apps.document`) temporarily in `UNKNOWN` (`1PIha6ByPigaVZQG89qZI9uCGW_Lw6ePA`, Rule 5) and enable `{"role": "reader", "type": "anyone"}` permission so share links (`https://docs.google.com/document/d/<doc_id>/edit?usp=sharing`) work immediately.
   - Raise a CardRun v2 Question Card (`tools/ask_run.py ask --project "<CHANNEL>" --lane "cmo" ...`) proposing the `N` canonical folder paths:
     `ALL DRAFT/<CHANNEL>/<CLIENT> [1..N] | <Topic>/` (`Script`, `Audio/`, `AI Drafts/`, `Finals/`, `_MANIFEST.json`).
   - Once approved: create the `N` folders + 3 subfolders (`Audio/`, `AI Drafts/`, `Finals/`), move each Google Doc from `UNKNOWN` into its folder and rename it `Script` (**preserving the exact same `doc_id` and share URL**), upload MD5-verified `_MANIFEST.json`, and update `CXO_Knowledge_GDrive_FolderMap` (tree + ID table) in the same turn.
   - Set the client's view-only link on each of the `N` folders yourself: `ALL DRAFT` gives none since 2026-12-31 (CEO `Q-20261231-1028-77e9`: clients review, view only). `POST https://www.googleapis.com/drive/v3/files/<folder_id>/permissions` with `{"type":"anyone","role":"reader","allowFileDiscovery":false}`; never `writer`, never on the channel folder or `ALL DRAFT`. Before a `client_copy` card goes out, open every link in it without a Google login (`curl -sL -o /dev/null -w '%{http_code} %{url_effective}' <link>`): `200` on `drive.google.com` or `docs.google.com` is good; `401` or `accounts.google.com` means the client cannot see it.

3. **Apply Client Revisions In-Place (Round 2+)**
   - When the client sends revision feedback (e.g., adding a feature highlight, exact LINE CTA, or live-review shots):
     1. `PATCH` the HTML content of the **existing Google Docs in-place** (`https://www.googleapis.com/upload/drive/v3/files/<doc_id>?uploadType=media`) — **never create duplicate new Docs** unless asked, so old links never go stale.
     2. Export each Doc as `text/plain` via the Drive API to verify every client-requested phrase landed verbatim.
     3. Update `updated_at` and `notes` in `_MANIFEST.json` (verify MD5 read-back).

4. **Script-Round Pure Handoff Delivery (Initial Script Draft & Every Script Revision Round)**
   - Render **`N` separate pure code blocks in chat** (1 EP = 1 block, zero greetings/headers inside the block) using **ONLY** this exact 4-line format so the CEO copies straight to the client:
     ```text
     Topic: {Name}
     Tags: #{ChannelBrand} #{ViralTag1} #{ViralTag2} #{ViralTag3}

     Script: https://docs.google.com/document/d/{doc_id}/edit?usp=sharing
     ```
   - *(Note: `[SUPERSEDED 2026-12-26]` Telegram forwarding via `lib.telegram_out.send_to_ceo` and LINE `G.` forwarding via `winbox-line-send.sh` are retired per `O-20261226-1936-a1a1`.)*

5. **Finished Client Video & Cover Delivery via `/run` `client-copy-card` (REPLACES LINE `G.` & Telegram Permanently - CEO `O-20261226-1936-a1a1`, `Q-20261226-1225-c8c1`)**
   - Immediately after the CEO approves a finished client clip (`FXTM`, `Bitunix`, etc.) on its Stage 1 Review Card and both `Video` and `Cover` are MD5-verified on Drive Finals, raise **1 quiet `/run` `client_copy` card per EP** using the registered CMO pipe `client-copy-card` (`config/org-pipes.yaml`):
     ```bash
     bash scripts/hub/org-python.sh tools/client_copy_card.py \
       --client-name "FXTM (-tar-)" \
       --episode "FXTM [1]" \
       --title "Anthropic IPO & บทเรียนหุ้นกระแสแรง" \
       --video-drive-url "https://drive.google.com/file/d/<VIDEO_ID>/view" \
       --cover-drive-url "https://drive.google.com/file/d/<COVER_ID>/view" \
       --cover /path/to/local/cover.jpg
     ```
   - The card displays the Cover thumbnail, clickable Drive links, pure `copy_text`, strictly **1 Copy button (`คัดลอกข้อมูลส่งลูกค้า`)**, optional comment box, and **`ยืนยันส่งแล้ว`** (closes the card and queues a **`quiet`** receipt + any CEO comment to CMO with `0` wake tokens).
   - **Never bundle multiple EPs into one card** (`multi_ep_not_allowed`), and **never put conversational filler** (`คลิปเสร็จแล้วครับ`, `ส่งคลิปให้ตรวจครับ`, `แก้ไขเรียบร้อยครับ`, etc.) inside `--copy-text` (`conversational_filler_in_copy_text`) - the CEO writes his own greeting when pasting to the client.

## Rules

0. **HARD - Readable Doc layout + revision colours for every MYPASAKON client script (CEO 2026-12-21, approved on BITUNIX [6]).** Build every Script Doc with `tools/mpk_script_doc.py render --md <script.md> --doc <doc_id> --brand <bitunix|fxtm>` (patches the EXISTING Doc in place, link never changes). Every size and colour has one meaning, nothing decorative:
   - **17pt regular black** = the spoken line, the only text Golf reads aloud. **10pt gray bold** = section label + time. **10pt gray italic** = visual note for the editor (starts `ภาพ:`), never read aloud. **20pt bold** = title only. Facts + editor notes go in a small gray appendix after the script.
   - **Yellow highlight** = only wording the client brief requires verbatim (extend `MANDATORY` in the tool per brand). No bold for decoration, no boxes, no second highlight colour.
   - **Revision rounds (client feedback):** never delete old text. Mark it `-- <old text> :: <short reason>` in the source md (renders dark-red highlight + one small gray comment). Mark each client recommendation `++ <new text>` (renders green). Re-render the same Doc.
   - **ElevenLabs / voice input = new text only:** run `tools/mpk_script_doc.py spoken --md <script.md>` which drops every `--` old line and keeps `++` and plain lines. Never paste old red lines into TTS.
   - **Why hard:** the CEO read the first draft as cluttered; a script is read on a phone while recording, so the spoken line must be the largest thing on the page, and the client must see at a glance what changed.

1. **HARD - Deliver every finished client video+cover through `tools/client_copy_card.py` (`--template client_copy --quiet`); NEVER send client links or clips through LINE `G.` (`winbox-line-send.sh`) or Telegram again (CEO order `O-20261226-1936-a1a1`, `Q-20261226-1225-c8c1`, 2026-12-26).**
   - `[SUPERSEDED 2026-12-26]` Previous Telegram (`lib.telegram_out.send_to_ceo`) and LINE `G.` forwarding workflow (2026-11-25) is permanently retired.
   - On script-only revision rounds (before video exists), still re-render the `N` separate pure `Topic / Tags / Script` blocks in chat on EVERY round so the CEO never scrolls back through old history.
   **Why hard:** eliminates fragile winbox LINE UI automation and Telegram clutter, gives 1-tap mobile Copy on `/run`, and saves wake tokens via `delivery=quiet`.

2. **HARD - Strict `1 EP = 1 card` and ZERO conversational greeting/filler inside the Copy payload (enforced by Code Gates 1 & 2 in `tools/client_copy_card.py` and Console `template.js`; CEO `Q-20261226-1225-c8c1`, 2026-12-26).**
   **Why hard:** CEO pastes pure EP/Title + Drive links straight into client chats (`-tar-`, `GiiG`) and writes his own greeting (`"ถ้ามีหลาย EP ส่งแยกกันนะ และข้อความว่าคลิปเสร็จแล้วครับหรือ อื่นๆ ที่ไม่เกี่ยวข้องกับการส่งให้ลูกค้า ไม่ต้องใส่ ฉันใส่เองได้"`).

3. **HARD - Follow `CMO_Rules_TikTok_Hashtags` (`<= 4` AI `#tags` on TikTok reserving Slot `#5` for the CEO; purposeful moderate tags on YouTube/Facebook; `#ChannelBrand` in Slot `#1`) and `CXO_Rules_GDrive_Filing` (`IRON-RULES §27.2` 5-entry folder layout + MD5 verification) on every script and clip.**
   **Why hard:** platform hashtag cap & org filing integrity.

## Verify

1. Script rounds: `export?mimeType=text/plain` on each `<doc_id>` returns `>200` chars, contains every required client CTA verbatim, and passes `0` forbidden-word hits.
2. Finished clip rounds: `bash scripts/hub/org-python.sh tools/client_copy_card.py ... --dry-run` passes both Code Gates (`1 EP = 1 card`, `0` conversational filler), and the live call returns a `/run` `Q-...` card with `delivery=quiet`.

## Failure modes seen

- **2026-11-24 -> 2026-11-25:** Updated all 4 Bitunix Google Docs in-place for Rev 2 (`คุณกิ๊ก` feedback) and listed only bare URLs `1..4` in chat without re-sending the 4 pure `Topic / Tags / Script` blocks; CEO showed his LINE chat screenshot (`GiiG`) proving he copies the full block each round. Fixed in Rule 1 & Step 4 above.
- **2026-12-26:** Winbox LINE `G.` automation repeatedly broke on Announcement popups and `FAIL window geometry` (`RUN-20261226-0851-55e0`, `RUN-20261226-0909-2f95`). CEO permanently retired LINE `G.` and Telegram forwarding in favor of `/run` `client_copy` cards (`O-20261226-1936-a1a1`, `Q-20261226-1225-c8c1`).

## Field notes
- 2026-12-26 [WRONG] §Steps-4,5/§Rules-1,2 - Retired LINE `G.` and Telegram forwarding permanently; added pipe `client-copy-card` (`tools/client_copy_card.py`, `--template client_copy --quiet`, 1 EP = 1 card, pure payload validator) per CEO `O-20261226-1936-a1a1` & `Q-20261226-1225-c8c1` (PR #1179/#1180) · evidence: `tools/client_copy_card.py`, `docs/plans/run-quiet-and-copy-cards-2026-12-26.md` -> §Steps-4,5, §Rules-1,2 · status: promoted
