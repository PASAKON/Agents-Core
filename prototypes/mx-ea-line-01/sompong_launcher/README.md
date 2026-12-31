# SomPong Fallback Single Flat Per-User Launcher

Strictly separate from the 2-tab staging specs in `../stage_b_pilot/`.

Why this exists: SomPong (`@590jexxd`) has **no EA webhook handler**. This fallback attaches **one single flat compact per-user Rich Menu (`2500x843`)** with **1 `uri` action** opening a real public HTTPS demo URL directly in LINE's mobile browser.

- **No alias** (`richmenuswitch` / `/richmenu/alias` forbidden).
- **No `message` or `postback` actions.**
- **No channel default override** (`per_user_only`; rollback restores exact prior per-user menu ID or deletes only the tester's override if none existed).
- **Fails closed on placeholder/insecure URLs** (`http://`, `.invalid`, `example.*`, `localhost`, raw IPs, `{{...}}`).
- **Real Thai typography in PNG** via `Pillow` + host Thai font (`Thonburi`/`SukhumvitSet` on macOS, `LeelawUI`/`Tahoma` on Windows, `Noto Sans Thai`/`TLWG` on Linux). Fails closed loudly if no Thai font exists — never emits a blank/unlabeled image.
- **Strictly offline until scoped GO from CTO / COS operator.**

## Generate Validated JSON & Labeled PNG

```bash
python3 prototypes/mx-ea-line-01/sompong_launcher/launcher.py \
  --demo-url "https://<actual-public-https-demo-host>/demo" \
  --out-json prototypes/mx-ea-line-01/sompong_launcher/out/richmenu.json \
  --out-png prototypes/mx-ea-line-01/sompong_launcher/out/launcher_2500x843.png
```
