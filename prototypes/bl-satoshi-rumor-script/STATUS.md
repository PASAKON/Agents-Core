flow: bl · run: 2026-12-05-satoshi-rumor
node: drive · state: blocked:runner-access
done: [script, approve]
blocker: runner-access — required ClaudeFlow checkout is inaccessible from this worker.
spent: $0.00 initiated by this worker; provider balance delta unavailable (not measured).

## Approval and immutable script
- CEO Q-20261205-1811-bf05: "อนุมัติ ส่งทำเลย"; execution authorized by task-003c3d74.
- Source: commit 6fe5b727, prototypes/bl-satoshi-rumor-script/SCRIPT.txt.
- Restored verbatim and byte-compared against git show: 40 lines, 1,439 spoken non-space characters.
- SHA-256: 110026680f089e89ecf5e3e1fdf0327efbecf4dd7a6d102e43ae2a63bd2d3200.
- Forecast: approximately 126 seconds. Stop if delivered voice exceeds 132.3 seconds (126 × 1.05) or the applicable episode cap; shorter is allowed. Confirm the applicable cap before TTS gate clearance; no separate numeric cap is given in the task.
- Approved estimate: about $0.92. Stop and report when cumulative fal + OpenRouter balance delta exceeds $1.50. Record both starting balances before paid stages; the internal ledger is not a substitute.

## Production identifiers and delivery
- Row id: not created.
- Drive folder: not created.
- Voice / transcript / scene prompts / lipsync / B-roll / editor_handoff: not run.
- Final 1080x1920 MP4 and cover: not produced; Drive md5 checks pending.
- Real provider spend: unmeasured; no paid requests submitted by this worker.
- CMO cmo-e785343f: direct handoff not sent; no org messaging tool available. Launcher report is the handoff record.
- TikTok: not posted.

## Resume requirements
Provide an authorized runner with access to ClaudeFlow scripts/run-bl-script.js and scripts/resume-video.js, its configured services and provider balance reads. The documented production stages are Mac-owned; this worker is confined to its assigned Core worktree and task Work directory.
Start at Step 3: create MANUAL_RUN row, drive_setup, then byte-compare row.script with this approved file before any paid stage. Continue one stage at a time through tts, scene_prompts, transcript, lipsync, scenes and editor_handoff, checking each workflow gate. Do not regenerate the script. Do not authorize fallback Kling generation from this estimate.

## Editorial constraints
Facts source read: Agents/Wikis/research/2026-12-05-satoshi-wallet-50btc-rumor.md. The Satoshi label was removed; ownership link is unconfirmed. On-screen text must never say "Satoshi sold". No broker names, links or private data on screen. Preserve the approved narration verbatim. Finish under CMO_Procedure_BlackLiquidity_Cut, verify final and cover uploads by md5, then hand Drive links to cmo-e785343f for the review card. Do not publish to TikTok.
