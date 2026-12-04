# REPORT task-aad96acb

## Summary

Added the `post-photo` subcommand to `tools/tiktok_post.py` so MYPASAKON photo carousels (up to 35 images) can be staged under `state/tiktok-media/<token>/NN.png` and submitted to TikTok as Inbox Drafts (`post_mode: "MEDIA_UPLOAD"`) with a title and description via TikTok's Content Posting API v2 `POST /v2/post/publish/content/init/` (`PULL_FROM_URL`).

## Files Changed

- `tools/tiktok_post.py`:
  - Added `post-photo` subcommand (`--account`, `--draft`, `--images`, `--title`, `--description-file`, `--description`, `--cover-index`, `--base-url`, `--keep`, `--privacy-level`, `--poll-interval`, `--poll-timeout`, `--state-dir`, `--media-dir`).
  - Implemented `validate_image_paths`, `validate_base_url`, `stage_photo_images`, `build_photo_init_payload`, `_read_description`, `_is_url_ownership_error`, `TikTokUrlOwnershipError`, `post_photo`, and `cmd_post_photo`.
  - Staging copies validated images (never symlinks) into `state/tiktok-media/<secrets.token_urlsafe(24)>/01.png..NN.png` with `0755` dir / `0644` file permissions, enforces the 35-image cap and bad-path refusals before staging or HTTP calls, and removes the staged token directory in a `finally` block unless `--keep` is passed.
  - Uses exact TikTok Content Posting API Photo Post fields (`media_type: "PHOTO"`, `post_mode: "MEDIA_UPLOAD"`, `source_info: {source: "PULL_FROM_URL", photo_images, photo_cover_index}`, `post_info: {title, description}`), reuses existing token loading, `_redact`, error handling, and `poll_publish_status`.
  - Prints one JSON line (`publish_id`, `status`, `n_images`) to stdout; exits `3` without retrying when TikTok returns `url_ownership_unverified` (or similar prefix verification error) on either `content/init` or `status/fetch`.
- `.gitignore`:
  - Ignored `state/tiktok-media/` alongside `state/tiktok/`.
- `tests/test_tiktok_post_photo.py`:
  - Added mocked-HTTP unit tests covering staging/permissions/copy-not-symlink/cleanup/`--keep`, `content/init` request body shape and `status/fetch` polling + single-line JSON output, 35-image cap and bad-path/option refusals, `url_ownership_unverified` (and similar) exit `3` with no retry, and zero secret leakage.
- `docs/ops/tiktok-post-photo.md`:
  - Added concise ops guide covering prerequisites, usage, flags, staging/cleanup lifecycle, output contract, and exit codes.

## Validation Performed

- Static code review of `tools/tiktok_post.py`, `tests/test_tiktok_post_photo.py`, `.gitignore`, and `docs/ops/tiktok-post-photo.md`.
- **Not executed in this turn**: this AGY edit-only session is prohibited from running shell commands. Please run the required test command in the review/launcher step:
  `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_tiktok_post_photo.py tests/test_tiktok_post.py`

## Limitations

- Tests could not be executed directly by this edit-only agent; pytest verification is deferred to the review/launcher pipeline.
- Live posting requires nginx to serve `state/tiktok-media/` at `https://terminal.mooniex.com/tiktok-media/` and that prefix to be verified in the TikTok Developer Portal (otherwise `post-photo` exits `3` as designed).

## Blockers

- None.

## Skill learning

- (none)
