# TikTok Photo Carousel Posting (`tools/tiktok_post.py post-photo`)

Operational guide for posting photo carousels (e.g. MYPASAKON 9-slide PNGs) to a TikTok
creator's Inbox as a Draft with a Description via TikTok's Content Posting API v2
(`POST /v2/post/publish/content/init/` with `media_type="PHOTO"`, `post_mode="MEDIA_UPLOAD"`,
and `source="PULL_FROM_URL"`).

## Prerequisites

1. **OAuth token for the account** in `state/tiktok/tokens-<account>.json` (`0600`), obtained via
   `auth-url` + `exchange` and kept fresh via `refresh`.
2. **Public HTTPS serving of staged media**: nginx serves
   `/opt/MoonieXHQ/Agents/Core/state/tiktok-media/` at
   `https://terminal.mooniex.com/tiktok-media/`.
3. **Verified URL prefix in TikTok Developer Portal**: TikTok's `PULL_FROM_URL` refuses
   unverified prefixes with `url_ownership_unverified` (CLI exit `3`). Verify
   `https://terminal.mooniex.com/tiktok-media/` under the app's Content Posting API
   URL properties before posting.

## Usage

Run through `org-python.sh` so Infisical injects `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET`:

```bash
bash scripts/hub/org-python.sh tools/tiktok_post.py post-photo \
  --account mypasakon \
  --draft \
  --images /opt/MoonieXHQ/Work/content-intake/2026-12-05-mypasakon-qml-carousel/*.png \
  --title "QML Setup" \
  --description-file /opt/MoonieXHQ/Work/content-intake/2026-12-05-mypasakon-qml-carousel/description.txt \
  --cover-index 0 \
  --base-url https://terminal.mooniex.com/tiktok-media
```

### Flags

| Flag | Default | Meaning |
|---|---|---|
| `--account` | `black_liquidity` | Account slug (`state/tiktok/tokens-<account>.json`). Use `mypasakon` for MYPASAKON. |
| `--draft` | off | Sets `post_mode: "MEDIA_UPLOAD"` (TikTok Inbox Draft). Omit for `DIRECT_POST` (`privacy_level: SELF_ONLY`). |
| `--images` | *(required)* | 1 to 35 image paths (`.png`, `.jpg`, `.jpeg`, `.webp`), ordered slide 1..N. |
| `--title` | `""` | Photo post `post_info.title`. |
| `--description-file` | *(none)* | UTF-8 text file loaded into `post_info.description` (preserves Thai text, newlines, hashtags). |
| `--description` | *(none)* | Inline description string (mutually exclusive with `--description-file`). |
| `--cover-index` | `0` | 0-based `source_info.photo_cover_index` (must be `0 <= index < len(images)`). |
| `--base-url` | `https://terminal.mooniex.com/tiktok-media` | Verified HTTPS prefix serving `state/tiktok-media/`. |
| `--keep` | off | Keep the staged `state/tiktok-media/<token>/` directory after completion (debugging only). |
| `--poll-interval` | `3.0` | Seconds between `status/fetch` polls. |
| `--poll-timeout` | `300.0` | Maximum seconds to wait for a final publish status. |

## How Staging & Cleanup Work

1. All inputs (account, image paths, extensions, non-zero sizes, 35-image cap, `cover-index`,
   `https://` base URL, description file, and stored token) are validated **before** touching
   disk or calling TikTok.
2. Images are copied (never symlinked) into
   `state/tiktok-media/<secrets.token_urlsafe(24)>/01.png .. NN.png` with directory mode
   `0755` and file mode `0644`.
3. `POST /v2/post/publish/content/init/` submits the staged URLs; `POST /v2/post/publish/status/fetch/`
   polls until `SEND_TO_USER_INBOX` (draft), `PUBLISH_COMPLETE`, or `FAILED`.
4. The `finally` block always deletes `state/tiktok-media/<token>/` (success or failure)
   unless `--keep` is passed. `state/tiktok-media/` is gitignored.

## Output & Exit Codes

- **stdout**: single JSON line on completion:
  ```json
  {"publish_id": "p_pub_url~v2.1234567890", "status": "SEND_TO_USER_INBOX", "n_images": 9}
  ```
- **Exit `0`**: reached `SEND_TO_USER_INBOX` (with `--draft`) or `PUBLISH_COMPLETE`.
- **Exit `1`**: validation error, API/network failure, timeout, or `FAILED` status.
- **Exit `3`**: TikTok returned `url_ownership_unverified` (or equivalent prefix verification
  error). The CLI does **not** retry; verify the `--base-url` prefix in the TikTok Developer
  Portal first, then run the command again.
- **Security**: tokens, keys, and secrets are redacted from all error output and never printed.
