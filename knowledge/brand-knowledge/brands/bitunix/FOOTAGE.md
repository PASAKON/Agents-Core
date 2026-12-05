# Bitunix footage catalog

## Best shots per message

ยังไม่มีช็อตที่ผ่านการตรวจด้วยตา ห้ามใช้เอกสารนี้เป็นรายการ footage ที่ตรวจแล้ว

| Brief message | Quick pick |
| --- | --- |
| Proof of Reserves 100% | Pending source access and visual review |
| Negative Balance Protection | Pending source access and visual review |
| CFD platform | Pending source access and visual review |
| Better Liquidity Better Trading | Pending source access and visual review |
| LINE @bitunixth | Pending source access and visual review |
| Other | Pending source access and visual review |

## Status

BLOCKED: task-3e1e9487, 2026-12-05. No Drive listing succeeded; zero files downloaded or inspected. File counts, metadata, checksums, shot boundaries, on-screen text and usability remain unknown. This is an incomplete handoff, not a finished catalog.

## Requested source scope (not yet verified against Drive)

| Supplied path | Folder ID |
| --- | --- |
| ALL DRAFT/MYPASAKON | 10L6KFHfi-rOnTqh9F1PRJDTGYh603Ajg |
| ALL DRAFT/MYPASAKON/BITUNIX [1] | 1xQZaxGKmqeFufVUt7-rCdaW1fSDLlfC4 |
| ALL DRAFT/MYPASAKON/BITUNIX [2] | 1crEcdmZo75oC1c6tYWWZAnM9gTmURSCO |
| ALL DRAFT/MYPASAKON/BITUNIX [3] | 1o9QaAXNyq40BLgdB1Wdk4KgxU-grDwFH |
| ALL DRAFT/MYPASAKON/BITUNIX [4] | 1bFLMvkFVpzseXXIgCv5G5inzriPC1pY1 |

Client asset folder under MYPASAKON: discovery pending. Paths above express the supplied scope; actual ancestry and names have not been confirmed.

## Blockers

The existing `ilag_rest.ls()` helper failed before its first Drive request: `PermissionError: [Errno 13] Permission denied: '/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow/.env'`. The worker cannot access the helper's OAuth source. No sign-in, credential copying or permission bypass was attempted.

Resume requires an authorized read-only Drive access route available to the Contabo worker. Then list the scope recursively, discover the client asset folder, download one file at a time outside git under 2 GB total staging, verify local MD5 against Drive, detect scenes with sequential `nice -n 19 ffmpeg` calls, inspect frame sheets visually, and record every shot/image before deleting its checksum-verified local source. Push after file 1 and files 6, 11, 16, etc.

## Skill learning

- Contabo having Python and ffmpeg does not prove its sandbox can access Drive OAuth: the first listing failed at the credential file permission check.
- `drive_get.py` checks size only; resumed work must independently compare MD5 before deleting downloaded source files.
