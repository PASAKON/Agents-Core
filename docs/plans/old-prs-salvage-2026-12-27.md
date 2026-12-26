# ผลเทียบ PR เก่า 6 ใบกับ `origin/main` (2026-12-27)

เทียบทีละไฟล์กับ `origin/main` ที่ commit `e9fd8aa2` โดยใช้ `git diff --name-status <pr-head> e9fd8aa2 -- <files>` และ `git grep` ยืนยันเนื้อหาจริง (ไม่แก้/ไม่ merge/ไม่ปิด PR ใดๆ ในรอบนี้)

## สรุปภาพรวม (รวม 182 รายการไฟล์)

| PR | Branch / Head SHA | สถานะ | จำนวนไฟล์ | เหมือนกัน | main ใหม่กว่า | ยังไม่มี | คำแนะนำระดับ PR |
|---|---|---|---:|---:|---:|---:|---|
| #896 | `kit/mac/1ec08f78-bl-ep69-v5-evidence` (`0f1db275`) | OPEN | 6 | 2 | 2 | 2 | **เก็บเฉพาะ 2 ไฟล์**: `tools/bl_evidence_v5.py` + `tests/test_bl_evidence_v5.py` (ถูกอ้างใน `SKILL.md:1134` ว่ายังขาดบน main) |
| #879 | `kit/mac/1ec08f78-bl-6i` (`882e16d5`) | OPEN | 1 | 0 | 1 | 0 | **ทิ้งทั้งใบ** (main ใช้รุ่น 12-13 ธ.ค. จาก `44ff30ff` แล้ว; ถ้ายังใช้ M10 ให้แยกตรวจ `BLHeadFrameRenderer` / `rumor_truth_flip_m10_js`) |
| #811 | `kit/mac/wip-20261127` (`fa2138ea`) | DRAFT | 53 | 8 | 30 | 15 | **แยกเก็บเฉพาะของที่ใช้จริง** (6 ไฟล์ที่ยังไม่มีและถูกอ้างบน main + พิจารณา `delete_chat_and_files` แยก PR ใหม่ ไม่เอา conflict marker) ที่เหลือทิ้ง |
| #810 | `kit/mac/rescue-bc97ab8f` (`bc97ab8f`) | DRAFT | 16 | 0 | 6 | 10 | **ทิ้งทั้งใบ** (เป็น subset เก่ากว่า #811 ทั้งหมด: 7 ไฟล์เก่ากว่า #811, 9 ไฟล์เหมือน #811) |
| #259 | `ph-13db8720/blackliquidity-ab` (`130351e2`) | DRAFT | 71 | 0 | 1 | 70 | **เก็บเฉพาะประวัติ A/B 2 ไฟล์** (`AB_POSTS.md`, `STATUS.md` ที่มีผลอ่าน 16 ต.ค. ซึ่งยังไม่มีบน main) ถ้ายังต้องการเก็บ; prototype 68 ไฟล์ทิ้ง |
| #203 | `film5-cb63de3a` (`bd2722be`) | OPEN | 35 | 23 | 12 | 0 | **ทิ้งทั้งใบ** (ทั้ง 35 ไฟล์อยู่บน main แล้วทั้งหมด หรือถูกแทนที่ด้วย Human Voice cleanup ใน `9aa9ad31`) |

### ของที่แนะนำให้ cherry-pick / แยก PR ใหม่เข้า `main`
1. **จาก #896 (สำคัญสุด):** `tools/bl_evidence_v5.py`, `tests/test_bl_evidence_v5.py` — `CMO_Procedure_BlackLiquidity_Cut/SKILL.md:1134` บน `origin/main` ระบุตรงๆ ว่าไฟล์นี้ยังขาดบน main (`2026-12-23 [MISSING] §5a.3 M12`).
2. **จาก #811 (ตรวจก่อนนำเข้า):** `tools/footage_catalog.py`, `prototypes/bl-broll-catalog/FOOTAGE_INDEX.jsonl`, `.claude/skills/CMO_Procedure_BlackLiquidity_RealEventFootage/SKILL.md`, `.claude/skills/CMO_Rules_YouTube_MultiLangAB/SKILL.md`, `.claude/skills/CMO_Standard_GhostChannel_DNA/SKILL.md`, `tools/bl_real_event_refs.py` — สกิลและสคริปต์อื่นบน `origin/main` ยังอ้างชื่อไฟล์/สกิลเหล่านี้อยู่จริง.
3. **จาก #811 (ตัวเลือกเสริม แยก PR สะอาด):** ฟังก์ชัน `delete_chat_and_files` ใน `tools/chatgpt_images.py` และ `new_tab`/`bring_to_front` ใน `tools/chatgpt_images_bg.py` (ห้ามนำ `tests/test_chatgpt_images.py` เข้าตรงๆ เพราะมี conflict marker `>>>>>>> Stashed changes`).
4. **จาก #259 (ตัวเลือกเสริม):** อัปเดตผล Pair-1 (16 ต.ค.) ใน `prototypes/bl-tiktok-ops/AB_POSTS.md` และโน้ต EP62/A-B/M9 ใน `prototypes/bl-tiktok-ops/STATUS.md` หากต้องการเก็บบันทึกย้อนหลัง.

---

## ตารางเทียบรายไฟล์

### PR #896 — `kit/mac/1ec08f78-bl-ep69-v5-evidence` (`0f1db275`, 2026-12-13, 6 ไฟล์)

| PR | ไฟล์ | อยู่ใน main แล้วหรือยัง | ควรเก็บหรือทิ้ง | เหตุผลสั้นๆ (ตรวจจาก git จริง) |
|---|---|---|---|---|
| #896 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/SKILL.md` | main ใหม่กว่า | ทิ้ง | เนื้อหา M12 (2026-12-13) อยู่บน main แล้ว และ main อัปเดตต่อถึง `0dfe1c57` (2026-12-23) |
| #896 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/references/modular-3zone-palette.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` (ซิงก์เข้า main ใน `44ff30ff` 2026-12-15) |
| #896 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_modular_palette.py` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` (ซิงก์เข้า main ใน `44ff30ff` 2026-12-15) |
| #896 | `.claude/skills/CMO_Workflow_BlackLiquidity/SKILL.md` | main ใหม่กว่า | ทิ้ง | มี pointer M12 (2026-12-13) บน main แล้ว และ main อัปเดตต่อถึง `fe9cee2e` (2026-12-23) |
| #896 | `tests/test_bl_evidence_v5.py` | ยังไม่มี | เก็บ | เทสต์คู่ของ `tools/bl_evidence_v5.py` (80 บรรทัด) ยังไม่เข้า main |
| #896 | `tools/bl_evidence_v5.py` | ยังไม่มี | เก็บ | pre-render validator 393 บรรทัด ถูกระบุว่ายังขาดบน main ที่ `CMO_Procedure_BlackLiquidity_Cut/SKILL.md:1134` |

### PR #879 — `kit/mac/1ec08f78-bl-6i` (`882e16d5`, 2026-12-06, 1 ไฟล์)

| PR | ไฟล์ | อยู่ใน main แล้วหรือยัง | ควรเก็บหรือทิ้ง | เหตุผลสั้นๆ (ตรวจจาก git จริง) |
|---|---|---|---|---|
| #879 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_modular_palette.py` | main ใหม่กว่า | ทิ้ง | main ซิงก์รุ่น 2026-12-13 (`44ff30ff`, 514 บรรทัด) แทนรุ่น 910 บรรทัด; OpenCV ink helpers ถูกแทนด้วย DOM rects ใน `bl_evidence_v5.py` (เหลือ `BLHeadFrameRenderer` และ `rumor_truth_flip_m10_js` ที่ไม่มีบน main หาก CMO ยังใช้ M10 ให้แยกเช็ก) |

### PR #811 — `kit/mac/wip-20261127` (`fa2138ea`, 2026-11-27, 53 ไฟล์, DRAFT)

| PR | ไฟล์ | อยู่ใน main แล้วหรือยัง | ควรเก็บหรือทิ้ง | เหตุผลสั้นๆ (ตรวจจาก git จริง) |
|---|---|---|---|---|
| #811 | `.agents/skills/takeover/SKILL.md` | main ใหม่กว่า | ทิ้ง | WIP snapshot 2026-11-27; main เดินหน้าต่อถึง 2026-12-27 |
| #811 | `.claude/skills/ALL_Protocol_RunInbox/SKILL.md` | main ใหม่กว่า | ทิ้ง | WIP snapshot 2026-11-27; main เดินหน้าต่อถึง 2026-12-27 |
| #811 | `.claude/skills/BROWSER_OPERATOR_Knowledge_XmPartners/SKILL.md` | main ใหม่กว่า | ทิ้ง | WIP snapshot 2026-11-27; main เดินหน้าต่อถึง 2026-12-27 |
| #811 | `.claude/skills/CMO_Gate_Flow_Omni1.1_Continuity/SKILL.md` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main อัปเดตต่อภายหลัง |
| #811 | `.claude/skills/CMO_Knowledge_Cinematography_ShortMovie/SKILL.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #811 | `.claude/skills/CMO_Knowledge_Film_Production/SKILL.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #811 | `.claude/skills/CMO_Knowledge_Flow_Omni1.1/SKILL.md` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main อัปเดตต่อภายหลัง |
| #811 | `.claude/skills/CMO_Knowledge_Seedance2.5_Higgsfield/SKILL.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/SKILL.md` | main ใหม่กว่า | ทิ้ง | main มีรุ่น M12/EP81 (`0dfe1c57`, 2026-12-23) ใหม่กว่ามาก |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/reference/v6-ep1-58s-pure-wordsynced-reference.jpg` | ยังไม่มี | ทิ้ง | ภาพ ref ตอนเก่า v6 ep1; main ก้าวไปถึง ep10 / M12 แล้ว |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/reference/v6-ep1-65s-basket-product-reff-reference.jpg` | ยังไม่มี | ทิ้ง | ภาพ ref ตอนเก่า v6 ep1; main ก้าวไปถึง ep10 / M12 แล้ว |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/reference/v6_1-ep7-mt5chart-singlefocus-reference.jpg` | ยังไม่มี | ทิ้ง | ภาพ ref ตอนเก่า v6.1 ep7; main ก้าวไปถึง ep10 / M12 แล้ว |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/build_v5_batch.py` | ยังไม่มี | ทิ้ง | สคริปต์ตอนเก่า v5; main ใช้รุ่น v6.1-v6.3 ep10 และ M12 |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/build_v6_1_ep7_chart_hierarchy.py` | ยังไม่มี | ทิ้ง | สคริปต์ตอนเก่า v6.1 ep7; main ใช้รุ่น ep10 และ M12 |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/build_v6_1_ep8_ep9.py` | ยังไม่มี | ทิ้ง | สคริปต์ตอนเก่า v6.1 ep8-9; main ใช้รุ่น ep10 และ M12 |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/build_v6_ep1_basket_product.py` | ยังไม่มี | ทิ้ง | สคริปต์ตอนเก่า v6 ep1; main ใช้รุ่น ep10 และ M12 |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/build_v6_ep1_word_synced.py` | ยังไม่มี | ทิ้ง | สคริปต์ตอนเก่า v6 ep1; main ใช้รุ่น ep10 และ M12 |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_JevEditor/SKILL.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #811 | `.claude/skills/CMO_Procedure_BlackLiquidity_RealEventFootage/SKILL.md` | ยังไม่มี | เก็บ | 214 บรรทัด (ใหม่กว่า #810); `CMO_Procedure_MoonieXPoster_Queue/SKILL.md:43` บน main ยังอ้างถึงสกิลนี้ |
| #811 | `.claude/skills/CMO_Procedure_Colab_DirectRender/SKILL.md` | main ใหม่กว่า | ทิ้ง | ใน PR เพิ่มแค่ลิงก์ไปยัง `CMO_Rules_YouTube_MultiLangAB`; main อัปเดตต่อภายหลัง (ถ้าเก็บสกิลนั้นค่อยเชื่อมกลับ) |
| #811 | `.claude/skills/CMO_Procedure_RealFootageCapture/SKILL.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #811 | `.claude/skills/CMO_Rules_YouTube_MultiLangAB/SKILL.md` | ยังไม่มี | เก็บ | 127 บรรทัด (ใหม่กว่า #810); ถูกอ้างถึงใน 3 สกิลบน main (`MoonieXPoster_Queue:44`, `TikTok_CTAMotion:24`, `TikTok_Hashtags:21`) |
| #811 | `.claude/skills/CMO_Standard_BlackLiquidity_Script/SKILL.md` | main ใหม่กว่า | ทิ้ง | กฎ 5-second analogy (2026-11-24) เข้า main แล้วที่บรรทัด 150 |
| #811 | `.claude/skills/CMO_Standard_EditorSFX/SKILL.md` | main ใหม่กว่า | ทิ้ง | มีไฟล์บน main แล้วและอัปเดตใหม่กว่า snapshot 2026-11-27 |
| #811 | `.claude/skills/CMO_Standard_GhostChannel_DNA/SKILL.md` | ยังไม่มี | เก็บ | 254 บรรทัด (ใหม่กว่า #810); ถูกอ้างถึงใน `EditorSFX:4,30` และ `MYPASAKON_NeonDNA:24` บน main |
| #811 | `.claude/skills/CMO_Standard_MYPASAKON_NeonDNA/SKILL.md` | main ใหม่กว่า | ทิ้ง | แก้แค่ 1 บรรทัดเทียบ base; main อัปเดตต่อภายหลัง |
| #811 | `.claude/skills/CMO_Standard_Story_ThaiMoralDrama/SKILL.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #811 | `.claude/skills/CMO_Workflow_BlackLiquidity/SKILL.md` | main ใหม่กว่า | ทิ้ง | main อัปเดตต่อถึง `fe9cee2e` (2026-12-23) |
| #811 | `.claude/skills/CMO_Workflow_LakornSerial/SKILL.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #811 | `.claude/skills/CMO_Workflow_ShortFilm/SKILL.md` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main อัปเดตต่อภายหลัง |
| #811 | `.claude/skills/CTO_ILAG_LakornTheme/SKILL.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #811 | `.claude/skills/CXO_Knowledge_GDrive_FolderMap/SKILL.md` | main ใหม่กว่า | ทิ้ง | main มีรุ่นใหม่กว่าหลัง 2026-11-27 |
| #811 | `.claude/skills/VIDEO_EDITOR_Protocol_Playbook/SKILL.md` | main ใหม่กว่า | ทิ้ง | WIP snapshot 2026-11-27; main เดินหน้าต่อแล้ว |
| #811 | `.claude/skills/relay-login/SKILL.md` | main ใหม่กว่า | ทิ้ง | ใน PR เป็นการลบ 15 บรรทัดเทียบ base; main ใหม่กว่า |
| #811 | `AGENTS.md` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main อัปเดตต่อถึง 2026-12-26 |
| #811 | `claude-home/settings.json` | main ใหม่กว่า | ทิ้ง | WIP config ของเครื่อง Mac เมื่อ 2026-11-27; main ใหม่กว่า |
| #811 | `docs/ops/credit-ledger.jsonl` | main ใหม่กว่า | ทิ้ง | append-only log เก่า 2026-11-27; main มีรายการถึง 2026-12-23 |
| #811 | `docs/org/SKILL-INDEX.md` | main ใหม่กว่า | ทิ้ง | ไฟล์ generated; main อัปเดตล่าสุด `0ae60e1f` (2026-12-26) |
| #811 | `prototypes/bl-broll-catalog/FOOTAGE_INDEX.jsonl` | ยังไม่มี | เก็บ | index คู่ของ `tools/footage_catalog.py` (758 บรรทัด) ถูกอ้างถึงใน `build_v6_1_ep10_dark_forex.py:5` (ตรวจ path/ข้อมูลก่อนนำเข้า) |
| #811 | `scripts/build_bl_v4_lungtep_style.py` | ยังไม่มี | ทิ้ง | สคริปต์รุ่น v4 เก่า 1,068 บรรทัด; main ก้าวไปถึง v6.3 ep10 / M12 แล้ว |
| #811 | `scripts/champa/champa_fire.py` | main ใหม่กว่า | ทิ้ง | WIP refactor 1,551 บรรทัดเมื่อ 2026-11-27; main อัปเดตต่อภายหลัง |
| #811 | `scripts/hook-inbox.py` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main อัปเดตต่อภายหลัง |
| #811 | `state/banchi/flow_shoot.log` | main ใหม่กว่า | ทิ้ง | ไฟล์ runtime log ไม่ควรนำกลับเข้าจาก WIP snapshot |
| #811 | `tests/test_agy_card_run.py` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main ใหม่กว่า (+45 บรรทัด) |
| #811 | `tests/test_chatgpt_images.py` | main ใหม่กว่า | ทิ้ง | มี git stash conflict marker (`>>>>>>> Stashed changes`) ห้าม merge ตรงๆ |
| #811 | `tools/agy_card_run.py` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main ใหม่กว่า (+230 บรรทัด) |
| #811 | `tools/agy_takeover.py` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main ใหม่กว่า |
| #811 | `tools/ask_run.py` | main ใหม่กว่า | ทิ้ง | ใน PR เป็นการลบ 73 บรรทัดเทียบ base (ถอยหลัง) |
| #811 | `tools/bl_real_event_refs.py` | ยังไม่มี | เก็บ | เครื่องมือคู่ของสกิล `CMO_Procedure_BlackLiquidity_RealEventFootage` (189 บรรทัด); เก็บพร้อมสกิล |
| #811 | `tools/chatgpt_images.py` | main ใหม่กว่า | เก็บ (เฉพาะฟังก์ชัน) | มีเมธอด `delete_chat_and_files` ที่ยังไม่มีบน `origin/main` — ถ้ายังใช้ให้แยก cherry-pick เฉพาะเมธอดนี้พร้อมเทสต์สะอาด |
| #811 | `tools/chatgpt_images_bg.py` | main ใหม่กว่า | เก็บ (เฉพาะฟังก์ชัน) | มีเมธอด `new_tab` / `bring_to_front` สำหรับ background tabs ที่ยังไม่มีบน `origin/main` |
| #811 | `tools/footage_catalog.py` | ยังไม่มี | เก็บ | 459 บรรทัด; ถูกอ้างถึงบน main ใน `build_v6_1_ep10_dark_forex.py:5` และ `CMO_Procedure_MYPASAKON_Cut/SKILL.md:28,135` |
| #811 | `tools/mail_wake.py` | main ใหม่กว่า | ทิ้ง | ไม่ได้แก้เทียบ base `6e8c179d`; main ใหม่กว่า |

### PR #810 — `kit/mac/rescue-bc97ab8f` (`bc97ab8f`, 2026-11-19, 16 ไฟล์, DRAFT)

ทั้ง 16 ไฟล์อยู่ใน #811 ทั้งหมด (7 ไฟล์เก่ากว่า #811 และ 9 ไฟล์เหมือนกันกับ #811 แบบ byte-for-byte) — จึงแนะนำให้ **ทิ้งทั้งใบ** และใช้ #811 เป็นแหล่งเดียวสำหรับของที่ยังไม่มี

| PR | ไฟล์ | อยู่ใน main แล้วหรือยัง | ควรเก็บหรือทิ้ง | เหตุผลสั้นๆ (ตรวจจาก git จริง) |
|---|---|---|---|---|
| #810 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/SKILL.md` | main ใหม่กว่า | ทิ้ง | เก่ากว่าทั้ง #811 และ `origin/main` (`0dfe1c57`) |
| #810 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/reference/v6-ep1-58s-pure-wordsynced-reference.jpg` | ยังไม่มี | ทิ้ง | ซ้ำกับ #811; ภาพ ref ตอนเก่า v6 ep1 |
| #810 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/reference/v6-ep1-65s-basket-product-reff-reference.jpg` | ยังไม่มี | ทิ้ง | ซ้ำกับ #811; ภาพ ref ตอนเก่า v6 ep1 |
| #810 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/build_v5_batch.py` | ยังไม่มี | ทิ้ง | ซ้ำกับ #811; สคริปต์ตอนเก่า v5 |
| #810 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/build_v6_ep1_basket_product.py` | ยังไม่มี | ทิ้ง | ซ้ำกับ #811; สคริปต์ตอนเก่า v6 ep1 |
| #810 | `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/build_v6_ep1_word_synced.py` | ยังไม่มี | ทิ้ง | ซ้ำกับ #811; สคริปต์ตอนเก่า v6 ep1 |
| #810 | `.claude/skills/CMO_Procedure_BlackLiquidity_RealEventFootage/SKILL.md` | ยังไม่มี | ทิ้ง | รุ่นเก่า 118 บรรทัด; เก็บรุ่นใหม่กว่า (214 บรรทัด) จาก #811 แทน |
| #810 | `.claude/skills/CMO_Procedure_RealFootageCapture/SKILL.md` | main ใหม่กว่า | ทิ้ง | เก่ากว่าทั้ง #811 และ `origin/main` |
| #810 | `.claude/skills/CMO_Rules_YouTube_MultiLangAB/SKILL.md` | ยังไม่มี | ทิ้ง | รุ่นเก่า 110 บรรทัด; เก็บรุ่นใหม่กว่า (127 บรรทัด) จาก #811 แทน |
| #810 | `.claude/skills/CMO_Standard_EditorSFX/SKILL.md` | main ใหม่กว่า | ทิ้ง | เก่ากว่าทั้ง #811 และ `origin/main` |
| #810 | `.claude/skills/CMO_Standard_GhostChannel_DNA/SKILL.md` | ยังไม่มี | ทิ้ง | รุ่นเก่า 158 บรรทัด; เก็บรุ่นใหม่กว่า (254 บรรทัด) จาก #811 แทน |
| #810 | `.claude/skills/CMO_Workflow_BlackLiquidity/SKILL.md` | main ใหม่กว่า | ทิ้ง | main อัปเดตต่อถึง `fe9cee2e` (2026-12-23) |
| #810 | `.claude/skills/CXO_Knowledge_GDrive_FolderMap/SKILL.md` | main ใหม่กว่า | ทิ้ง | เก่ากว่าทั้ง #811 และ `origin/main` |
| #810 | `docs/org/SKILL-INDEX.md` | main ใหม่กว่า | ทิ้ง | ไฟล์ generated เก่า; main อัปเดตล่าสุด `0ae60e1f` (2026-12-26) |
| #810 | `scripts/build_bl_v4_lungtep_style.py` | ยังไม่มี | ทิ้ง | ซ้ำกับ #811; สคริปต์รุ่น v4 เก่า |
| #810 | `tools/bl_real_event_refs.py` | ยังไม่มี | ทิ้ง | ซ้ำกับ #811; เก็บจาก #811 แทน |

### PR #259 — `ph-13db8720/blackliquidity-ab` (`130351e2`, 2026-10-14..16, 71 ไฟล์, DRAFT)

| PR | ไฟล์ | อยู่ใน main แล้วหรือยัง | ควรเก็บหรือทิ้ง | เหตุผลสั้นๆ (ตรวจจาก git จริง) |
|---|---|---|---|---|
| #259 | `.claude/skills/CMO_Workflow_BlackLiquidity/SKILL.md` | main ใหม่กว่า | ทิ้ง | main เดินหน้าต่อถึง `fe9cee2e` (2026-12-23) และมีโน้ต `BROLL_CATALOG_DIR` รุ่นใหม่กว่า (2026-12-06) |
| #259 | `prototypes/bl-ep62-coded10/CH/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. ถูกแทนด้วยระบบ BL ปัจจุบันแล้ว |
| #259 | `prototypes/bl-ep62-coded10/CH/NOTES.md` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/CH/index.html` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/CR/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/CR/NOTES.md` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/CR/src/Clip.tsx` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/CR/src/Root.tsx` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/CR/src/fonts.ts` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/CR/src/index.ts` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/SPEC.md` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/rclip.sh` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-coded10/render10.sh` | ยังไม่มี | ทิ้ง | prototype ทดลอง 10 วิ เมื่อ 16 ต.ค. |
| #259 | `prototypes/bl-ep62-free10/H0/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 เมื่อ 15-16 ต.ค. (ไม่ผ่าน CEO eye review ตามโน้ตใน PR เอง) |
| #259 | `prototypes/bl-ep62-free10/H0/NOTES.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/H0/index.html` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/H1/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/H1/NOTES.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/H1/index.html` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/H2/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/H2/COMMUNITY-SKILLS.txt` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/H2/NOTES.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/H2/index.html` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R0/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R0/NOTES.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R0/src/Clip.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R0/src/Root.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R0/src/components/Overlays.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R0/src/fonts.ts` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R0/src/helpers.ts` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R0/src/index.ts` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R1/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R1/src/Clip.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R1/src/Root.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R1/src/components/Overlays.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R1/src/fonts.ts` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R1/src/index.ts` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R1/src/theme.ts` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/COMMUNITY-SKILLS.txt` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/NOTES.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/src/Clip.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/src/Root.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/src/components/HudChrome.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/src/components/MediaElements.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/src/components/Scenes.tsx` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/src/fonts.ts` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/R2/src/index.ts` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/pool-BRIEF.md` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/rclip.sh` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/render10.sh` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-free10/sheet6.sh` | ยังไม่มี | ทิ้ง | prototype R0..H2 ไม่ผ่าน review |
| #259 | `prototypes/bl-ep62-hook-ab/SPEC.md` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/render.sh` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/sheet.sh` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v1/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v1/FIX1.md` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v1/NOTES.md` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v1/index.html` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/BRIEF.md` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/FIX1.md` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/NOTES.md` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/package.json` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/src/Hook.tsx` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/src/Root.tsx` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/src/components/Overlays.tsx` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/src/fonts.ts` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/src/index.ts` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-ep62-hook-ab/v2/tsconfig.json` | ยังไม่มี | ทิ้ง | prototype motion A/B เก่า 15 ต.ค. |
| #259 | `prototypes/bl-tiktok-ops/AB_POSTS.md` | ยังไม่มี | เก็บ | บน main ค้างที่สถานะ `scheduled` 14 ต.ค. (`3c00a12f`); PR มี live post IDs และผลอ่าน Pair-1 (16 ต.ค.) ที่ยังไม่เข้า main |
| #259 | `prototypes/bl-tiktok-ops/STATUS.md` | ยังไม่มี | เก็บ | บน main ค้างที่ 14 ต.ค. (`683e84e5`); PR มีบันทึก EP62, Motion A/B, 10s test และ M9 (14-16 ต.ค.) |

### PR #203 — `film5-cb63de3a` (`bd2722be`, 2026-10-02, 35 ไฟล์)

| PR | ไฟล์ | อยู่ใน main แล้วหรือยัง | ควรเก็บหรือทิ้ง | เหตุผลสั้นๆ (ตรวจจาก git จริง) |
|---|---|---|---|---|
| #203 | `.claude/skills/ALL_Rules_DiskHygiene/SKILL.md` | main ใหม่กว่า | ทิ้ง | โน้ต `code_sign_clone` (2026-10-03) เข้า main แล้วที่บรรทัด 310; main อัปเดตต่อถึง `368f2ce0` |
| #203 | `.claude/skills/CMO_Gate_Flow_Omni1.1_Continuity/SKILL.md` | main ใหม่กว่า | ทิ้ง | โน้ต `flip-flop` (2026-10-02) เข้า main แล้วที่บรรทัด 532; main อัปเดตต่อถึง `368f2ce0` |
| #203 | `.claude/skills/CMO_Knowledge_Flow_Omni1.1/SKILL.md` | main ใหม่กว่า | ทิ้ง | โน้ต `download-resolution 720p` (2026-10-03) เข้า main แล้วที่บรรทัด 1882; main อัปเดตต่อถึง `368f2ce0` |
| #203 | `.claude/skills/CMO_Workflow_LakornSerial/SKILL.md` | main ใหม่กว่า | ทิ้ง | สกิลอยู่ใน main แล้วและอัปเดตต่อถึง `e8377764` (2026-11-21) |
| #203 | `.claude/skills/CTO_ILAG_LakornTheme/SKILL.md` | main ใหม่กว่า | ทิ้ง | โน้ต `--profile-directory=Default` และ `sticky Meta terms` (`cb328bb4`) เข้า main แล้วที่บรรทัด 166-167 |
| #203 | `docs/ops/credit-ledger.jsonl` | main ใหม่กว่า | ทิ้ง | รายการ `film5` ทั้ง 4 แถวเข้า main แล้วที่บรรทัด 8-11 |
| #203 | `docs/org/SKILL-INDEX.md` | main ใหม่กว่า | ทิ้ง | ไฟล์ generated; main อัปเดตล่าสุด `0ae60e1f` (2026-12-26) |
| #203 | `docs/reports/cto-cb63de3a-ep5-ep2-post/comment-check.png` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/reports/cto-cb63de3a-ep5-ep2-post/dryrun.png` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/reports/cto-cb63de3a-ep5-ep2-post/publish.png` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/reports/cto-cb63de3a-ep5-ep3-post/dryrun.png` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT1-v2.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT1-v3.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT2-v2.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT2-v3.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT3-v2.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT3-v3.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT3-v4.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT3-v5.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT3.data.py` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT4-v2.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT4.data.py` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-ACT4.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-EP1-first-comment.txt` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-EP1-flow-rewrites.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-EP1-reels-caption.txt` | main ใหม่กว่า | ทิ้ง | main แทนที่อักขระต้องห้าม (`«»…`) ด้วย ASCII แล้ว |
| #203 | `docs/scripts/ep5-EP2-first-comment.txt` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-EP2-reels-caption.txt` | main ใหม่กว่า | ทิ้ง | main แทนที่อักขระต้องห้าม (`«»…·`) ด้วย ASCII / ขึ้นบรรทัดใหม่แล้ว |
| #203 | `docs/scripts/ep5-EP3-SCRIPT-v1.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-EP3-first-comment.txt` | main ใหม่กว่า | ทิ้ง | main แทนที่ `«»` ด้วย `"` แล้ว |
| #203 | `docs/scripts/ep5-EP3-reels-caption.txt` | main ใหม่กว่า | ทิ้ง | main แทนที่อักขระต้องห้าม (`«»…·`) ด้วย ASCII / ขึ้นบรรทัดใหม่แล้ว |
| #203 | `docs/scripts/ep5-common.py` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `docs/scripts/ep5-khaichue-EP1-SCRIPT-v1.md` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `tests/test_fb_reel_post.py` | เหมือนกัน | ทิ้ง | ไม่มี diff เทียบ `e9fd8aa2` |
| #203 | `tools/fb_reel_post.py` | main ใหม่กว่า | ทิ้ง | main แทนที่ `«»` ใน comment เป็น `"` (`9aa9ad31`, 2026-10-26) |
