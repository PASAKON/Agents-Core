# MYPASAKON — Golden Card (อ่านหน้านี้ก่อนตัดต่อทุกครั้ง · ≤ 100 บรรทัด)

**Source of truth:** `config/channels/mypasakon/BRAND_LOCK.json` (ห้ามเดาหรือเปลี่ยนสี/ฟอนต์/พิกัดเอง)

## 1. Visual & Engine Lock
- **Theme:** Warm Brown/Gold เท่านั้น (`#191410` bg · `#FFF9ED` ink · `#E4C68B` gold · `#FFDB56` emphasis) — **ห้ามใช้ธีม Neon Green `#7CFF00` เด็ดขาด (retired 2026-12-13)**
- **Engine เดียว:** `tools/mypasakon_engine.py` (`Pillow + raqm + OpenCV + ffmpeg`, 1080×1920 @ 30fps, zero hardcoded OS paths) — **ห้าม copy `render_*.py` / `gen.py` เก่ามาเขียนใหม่**
- **Fonts:** `Kanit` (5 weights) + `Sacramento` (ลายเซ็นซ้ายบน) + `Sarabun ExtraBold` (ปก) จาก `assets/fonts/mypasakon/` — **ห้าม fallback เป็น `NotoSansThai.ttf`**
- **HUD 3 จังหวะ:** ความสูงล็อก **`71px`** (`x=108, y=248` ซ้าย = ลายเซ็น + rule bar `82×4.5px` + `HEADER_DATE` · ขวา `right=108, top=248` = โลโก้ลูกค้าเท่านั้น เว้นว่างถ้าเป็น organic)
- **Full-bleed Real Footage:** เต็มจอ 9:16 ไร้กรอบ (ใช้ reflected blur เฉพาะจอที่สัดส่วนไม่เต็มจริง)
- **RedZone:** ทุก text/logo ต้องอยู่ใน `x=108..972`, `y>=240`, ช่วง `y=940..1710` ห้ามเลย `x=845`, และ **ห้ามวางซับ/หัวข้อ/disclaimer ใน `y=1455..1870`**
- **Disclaimer:** ล็อกที่ **`y=1430`** (เหนือแถบ TikTok caption/scrub bar — เลิกใช้ `bottom: 18px` ที่ชน UI จริงใน `Q-20261219-1937-bfcf`)

## 2. Audio, Presenter & Compliance Lock
- **Register:** `ผม / เพื่อนๆ / นะครับ` เท่านั้น (ห้าม `กู / มึง`)
- **Voice Track:** งานลูกค้า/สปอนเซอร์ = **Track 1 เสียงจริง CEO** เท่านั้น · งาน organic = `eleven_v4_turbo` หรือเสียงจริง · `TTS chunk <= 45s`
- **Presenter Continuity:** `1` preset (`preset_id`) เดียวตลอดตอน · `lipsync-3` (`fal-ai/sync-lipsync/v3`)
- **Loudness & SFX:** `-14.0 LUFS` (`-16.5..-11.5`), `TP <= -1.5 dBTP`, **ต้องมี SFX ≥ 1 จุดที่ผูก `peak_time_ms` + BGM `-24 dB` duck** (ห้ามส่งคลิปไม่มี SFX!)
- **Partner Link & Competitor Iron Rule:** ห้าม URL/ลิงก์/โค้ดพาร์ทเนอร์ทั้งในภาพ/เสียง/แคปชัน/คอมเมนต์ (พูด `"เดี๋ยวแอดมินส่งให้"` เท่านั้น) + สแกนคำต้องห้ามลูกค้า (`client_banned_words`)
- **Hashtags (TikTok):** สูงสุด **`4` AI `#tags`** (เว้น #5 ให้ CEO), `#tag` #1 = **`#MYPASAKON`** เว้นวรรคถูกต้อง (ห้ามติดกัน)
- **Flow Video Edit:** บังคับเปิดดู **`flow_sidebyside.jpg`** (ซ้าย=ต้นฉบับ / ขวา=หลังแก้) ด้วยตา — ห้ามตรวจคลิปใหม่เดี่ยวๆ

## 3. Pipeline 3 รอบบังคับ (ห้ามข้ามขั้น)
1. **Round 0 ($0):** ส่งตาราง Storyboard 1 หน้าให้ CEO แตะ OK ก่อนแตะฟุตเทจ/AI/เรนเดอร์
2. **Round 1 ($0):** `tools/video_preflight.py` (ต้อง exit 0) + `tools/mypasakon_engine.py --mode stills` → เปิด `stills_4x2.jpg` + `privacy_1fps.jpg` + `flow_sidebyside.jpg`
3. **Round 2:** `tools/mypasakon_engine.py` → `tools/mypasakon_checker.py` (`checker_report.json`, `ok: true`, `video_sha256`) → ส่ง Gate 2 (`tools/ask_run.py ask`)

## 4. Reference & Environment Check
- **ก่อนตัดตอนใหม่:** รัน `python3 tools/video_env_doctor.py --channel mypasakon --json` (ต้อง `ok: true`)
- **คลิปต้นแบบล่าสุด:** `FXTM [1] V17` (`drive_id: 1Rzd_cn6PQKEJ-SFty6629smZnVwMjwX9`, `md5: 02059145306d44a6120dd2076c72de99`) — และดู `BITUNIX [7] V14` / `Day 1–2` สำหรับงานสอน
- **ห้ามหยิบ `Edit Kit` เก่าที่มี `DEPRECATED_DO_NOT_COPY.txt`** (เช่น `BITUNIX [4] v13` ที่มี `HCIЯ` กลับด้าน)
- **Disk Hygiene:** Mac ต่ำกว่า `5 GB` = หยุดเรนเดอร์ทันที · Archive ขึ้น Drive ตรวจ MD5 read-back ก่อนลบ
