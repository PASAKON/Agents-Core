# BLACK LIQUIDITY — Golden Card (อ่านหน้านี้ก่อนตัดต่อทุกครั้ง · ≤ 100 บรรทัด)

**Source of truth:** `config/channels/black_liquidity/BRAND_LOCK.json` · *(หมายเหตุ: รอภาคผนวกจากห้อง BL Mac `1ec08f78` — ปลุกเมื่อ 2026-12-25T20:23Z)*

## 1. Visual & Engine Lock
- **Theme:** `#07080A` ink · `#E0202F` red · `#FF2D40` emissive neon · `#F4F6F7` white · `#F4DF14` keyword yellow
- **Motion:** `expo.out` · text arrives by left→right `clip-path` wipe (ห้าม fade) · rules `scaleX/Y` · stagger `110–160ms`
- **Engine:** `HyperFrames 0.8.40` (`.claude/skills/CMO_Procedure_BlackLiquidity_Cut/template/`) — ต้องห่อคำไทยด้วย `<span class="nb">` กัน Chrome ตัดกลางคำ (`ส|เปรด`, EP61)
- **Real Footage:** 100% full-screen 9:16 **ไม่มี shadow/gradient ทับฟุตเทจจริง** (`ed2ccab1`) · ห้ามใช้ `videos/v01–v06` ที่มีกรอบมือถืออบติดพิกเซล (ดึงจาก `ALL Assets/MT4/MT5 APP.` แทน, EP81) · ห้ามซ้ำ footage ในตอนเดียว
- **Brand Bug & Legal:** โลโก้โปร่งใสไร้กรอบ `right: 125px; top: 310px; height: 60px` · **Disclaimer ล็อก `y=1430`** (เหนือแถบ TikTok caption — แก้ทับ scrub bar ใน `Q-20261219-1937-bfcf`)
- **Cover:** ใช้ปกคลาสสิก `EP72–75` เท่านั้น (ห้ามทดลองเปลี่ยนสัดส่วนฟอนต์เอง, EP76 `Q-20261217-2121-eac1`)
- **Safe Area:** `x=120..840`, `y=252..1500` (`.blk.wide` ใช้ได้เฉพาะเหนือ `y=900`)

## 2. Audio, Voice & Privacy Lock
- **TTS:** `fal-ai/gemini-3.8-flash-tts` (`gemini-3.1-flash-tts` ถูกยกเลิก HTTP 422 ตั้งแต่ 18 ธ.ค.) · **ห้ามยิง chunk เดียว > 45s / 750 chars** (กันเสียงท้ายดรอป `-13 dB`, EP77–78)
- **Voice Register:** `กู / มึง` เฉพาะเสียงพูด/ซับตาม `SCRIPT.tsv` — **ห้ามใช้ในแคปชัน/คอมเมนต์/โพสต์สาธารณะ!**
- **Caption Timing:** ต้องอิง per-piece ASR (ห้าม pause-fit อัตโนมัติที่คลาด `3.5s`, EP81)
- **Privacy 1fps Gate:** ส่องทุกคลิป `MT5`/หน้าจอมือถือที่ 1fps ก่อนเรนเดอร์ (ลบ ticket, เลขบัญชี, หน้าโฮม, โฆษณาโบรก, notifications, keycap magnifier)
- **Pre-cut Footage:** แปลง raw 60/120fps → `1080×1920@30fps` ด้วย `ffmpeg` ก่อนส่งเข้า renderer (`ffprobe` กัน 0-byte/moov missing, EP59/60/81)
- **Hashtags (TikTok):** สูงสุด `4` AI `#tags` (เว้น #5 ให้ CEO), `#tag` #1 = `#BLACKLIQUIDITY`, เว้นวรรคทุก tag (ห้ามติดกัน)

## 3. Checks Before Gate 2
1. `python3 tools/video_env_doctor.py --channel black_liquidity --json` (`ok: true`)
2. `python3 tools/video_preflight.py --spec <episode_spec.json>` (ต้อง exit 0)
3. `python3 tools/bl_checker.py --video <final.mp4> --beats <beats.json> ...` (`pass: true`) — ตรวจ `credit` ด้วยตาเพิ่มเพราะ `credit_missing` เช็กแค่รูปทรง
4. `callout_boxes_qc.jpg` + `privacy_1fps.jpg` + `tiktok_ui_4x2.jpg` เปิดตรวจด้วย `read_file` ก่อนส่ง `/run`
- รายละเอียดประวัติ/ตัวอย่างเต็มอยู่ใน `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/SKILL.md` (อ่านเฉพาะหัวข้อที่ต้องใช้)
