# BL comment reply: dry-run table (SAMPLE, NOT the real comments)

> **The real comments were NOT read.** The Browser Home `tiktok-bl` (Contabo, CDP port 9282) was **stopped** when this ran:
> nothing was listening on 9282. Only 9292 was up, and that is the MYPASAKON account, not ours. A stopped home cannot show a
> signed-in session, a worker may not launch it, and a worker has no `home_lock` token. So the read-only step was stopped, as
> the task says. Nothing was opened, logged in, clicked or typed.
>
> **Everything below is a SAMPLE.** It is 14 made-up comments (`tests/fixtures/bl_comment_reply/comments.json`, texts taken from
> the plan) run through the real tool with the **real COO keyword registry** and the writer in `--no-model` mode (templates,
> $0.00 spent). The classification logic and the columns are real. The commenters and the counts are not. The "would DM" column
> says "NOT READ" because a dry run from a file cannot read a DM thread. From the live home it reads the conversation list
> and never types.
>
> To get the real table (CEO step 4 in `docs/design/bl-comment-reply.md`):
> 1. Someone with the token launches Browser Home `tiktok-bl`, signed in as @black_liquidity. A login goes through relay-login only.
> 2. The C-level or PH runs this with the home lock held and the title of the 14 Dec clip:
>    `python3 tools/bl_comment_reply.py --dry-run --clip-title "<title>" --out docs/reports/task-bl-comment-reply/dryrun.md --card-out <file> --dm-card-out <file>`
>    Add `--no-model` for $0, or leave the model on with the default `--max-usd 0.05`. The model was never called in this task.

# Dry run: โบรกสายมืด กินเงิน 2 ต่อ


- source of comments: file comments.json
- clip in registry: EP72, intent rebate, keyword คืนสเปรด
- comments: 14 = keyword 5 + general 3 + skipped 6 (of which unsure, for the daily card: 3)
- skip reasons: already_answered 1, no_text 1, political_or_named_official 1, replies_not_loaded 1, scam_accusation 1, spam_or_link 1
- would DM (first DM by script, CEO ruling 15 Dec; needs his own tap): 5 (thread state: not_read 5)
- writer: template (--no-model); model spend this run: $0.00000
- NOTHING was posted, liked or sent, and nothing was typed. The DM thread was only READ (or not read at all, shown in the DM column).
- The public reply only invites to the Inbox. The first-DM draft carries the Inbox block; the DM text is built without a model.

| # | commenter | comment | class | why | proposed public reply | like | would DM | first DM draft |
|---|---|---|---|---|---|---|---|---|
| 1 | user_a | คืนสเปรด | keyword | rebate; matched 'คืนสเปรด' (edits=0) | ได้เลยครับ ทัก inbox มาบอกโบรกที่ใช้อยู่ แล้วทีมงานจะดูให้ครับ 🙏 | unknown_state | YES keyword:คืนสเปรด; thread: NOT READ (offline; live reads it first) | ขอบคุณที่สนใจนะครับ ตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ และเทรดประมาณกี่ lot ต่อเดือนครับ แจ้งมาได้เลย เดี๋ยวทีมงานดูให้ครับ |
| 2 | user_b | คืนเสปรด ครับ | keyword | rebate; matched 'คืนเสปรด' (edits=0) | ขอบคุณที่สนใจครับ ทัก inbox มาบอกโบรกที่ใช้อยู่ แล้วทีมงานจะดูให้ครับ ✅ | unknown_state | YES keyword:คืนเสปรด; thread: NOT READ (offline; live reads it first) | สวัสดีครับ Admin MoonieX ครับ ขอบคุณที่สนใจนะครับ ตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ และเทรดประมาณกี่ lot ต่อเดือนครับ แจ้งมาได้เลย เดี๋ยวทีมงานดูให้ครับ |
| 3 | user_c | คืนสเปรต | keyword | rebate; matched 'คืนสเปรต' (edits=0) | ได้เลยครับ ใช้โบรกไหนอยู่ ทัก inbox แจ้งได้เลยครับ ✅ | unknown_state | YES keyword:คืนสเปรต; thread: NOT READ (offline; live reads it first) | สวัสดีครับ ขอบคุณที่คอมเมนต์ไว้นะครับ ตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ และเทรดประมาณกี่ lot ต่อเดือนครับ แจ้งมาได้เลย เดี๋ยวทีมงานดูให้ครับ |
| 4 | user_d | :คืนสเปรด | keyword | rebate; matched 'คืนสเปรด' (edits=0) | สนใจเรื่องนี้ใช่ไหมครับ ใช้โบรกไหนอยู่ ทัก inbox แจ้งได้เลยครับ 😊 | unknown_state | YES keyword:คืนสเปรด; thread: NOT READ (offline; live reads it first) | ยินดีครับ ขอบคุณที่ติดตามนะครับ ตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ และเทรดประมาณกี่ lot ต่อเดือนครับ แจ้งมาได้เลย เดี๋ยวทีมงานดูให้ครับ |
| 5 | user_e | ไม่ว่าจะซื้อ-ขายคือ มันได้% 555 | general | template:general | ขอบคุณที่ดูคลิปครับ ถ้ามีคำถามเพิ่ม คอมเมนต์ไว้ได้เลยครับ 😊 | unknown_state | no (not interested) | — |
| 6 | user_f | เอ้าละต่างจากในคลิปตรงไหน | general | template:general | รับทราบครับ ขอบคุณที่บอกนะครับ ✅ | unknown_state | no (not interested) | — |
| 7 | user_g | เลิกเทรดไปละ ขาดทุน ชิกแนวก็กาก | general | template:general | ขอบคุณที่แชร์มุมมองนะครับ | unknown_state | no (not interested) | — |
| 8 | user_h | คืนสเปรด | skipped | already_answered | — | — | no (already_answered) | — |
| 9 | user_i | ทัก line @abc123 สอนเทรดกำไรวันละ | skipped | spam_or_link | — | — | no (spam_or_link) | — |
| 10 | user_j | คืนสเปรดคือหลอกลวงใช่ไหม | skipped (unsure) | scam_accusation | — | — | no (scam_accusation) | — |
| 11 | user_k | 👍👍 | skipped | no_text | — | — | no (no_text) | — |
| 12 | user_l | ตำรวจ ก.ล.ต. ไม่จัดการเหรอ | skipped (unsure) | political_or_named_official | — | — | no (political_or_named_official) | — |
| 13 | user_m | รีเบทยังไงครับ | keyword | rebate; matched 'รีเบท' (edits=0) | ขอบคุณที่สนใจครับ ทัก inbox มาแจ้งโบรกเกอร์ที่เทรดอยู่ได้เลยนะครับ ✅ | already_liked | YES keyword:รีเบท; thread: NOT READ (offline; live reads it first) | สวัสดีครับ ขอบคุณที่คอมเมนต์ไว้นะครับ ตอนนี้เทรดกับโบรกเกอร์ไหนอยู่ และเทรดประมาณกี่ lot ต่อเดือนครับ แจ้งมาได้เลย เดี๋ยวทีมงานดูให้ครับ |
| 14 | user_n | มีคนตอบแล้วแต่โหลดไม่หมด | skipped (unsure) | replies_not_loaded | — | — | no (replies_not_loaded) | — |


## The daily unsure card this run would raise (built, NOT sent)

```json
{
  "question": "คอมเมนต์ black_liquidity ที่ระบบไม่แน่ใจ 3 รายการ (2026-12-15) ให้ทำอย่างไร?",
  "why": "ระบบไม่ตอบหรือกดไลก์ 3 คอมเมนต์นี้ เพราะไม่แน่ใจ (ไม่มีอะไรถูกโพสต์):\n- user_j: \"คืนสเปรดคือหลอกลวงใช่ไหม\" (scam_accusation)\n- user_l: \"ตำรวจ ก.ล.ต. ไม่จัดการเหรอ\" (political_or_named_official)\n- user_n: \"มีคนตอบแล้วแต่โหลดไม่หมด\" (replies_not_loaded)\nคลิป: โบรกสายมืด กินเงิน 2 ต่อ",
  "options": [
    "ทีมตอบเอง ระบบข้ามทั้งหมด",
    "ข้ามทั้งหมด ไม่ต้องตอบ"
  ],
  "job": "bl-comment-unsure-black_liquidity-20261215",
  "count": 3,
  "ids": [
    0,
    0,
    0
  ]
}
```

## The separate enable-first-DMs card (built, NOT sent: needs the CEO's own tap)

This reverses his earlier "chat through the API only", so it is asked on its own and not folded into the dry-run approval.

```json
{
  "question": "เปิดให้ระบบส่ง DM แรกหาคนที่คอมเมนต์สนใจ (black_liquidity) หรือยัง?",
  "why": "ผลรันแห้ง: มี 5 คอมเมนต์ที่ระบบจะส่ง DM แรกให้ (คอมเมนต์ที่ตรงคีย์เวิร์ดหรือบอกว่าสนใจชัดเจนเท่านั้น).\nตอนนี้ DM ผ่าน API ส่งหาคนที่ยังไม่ทักเราไม่ได้ การส่งด้วยสคริปต์ของเราเองคือการเปลี่ยนคำสั่งเดิมที่ให้ใช้ API อย่างเดียว\nกติกาที่ใส่แล้ว: 1 คนได้ DM แรกครั้งเดียวตลอดไป ตรวจกล่องข้อความจริงก่อนส่ง จำกัดต่อชั่วโมงและต่อวัน ถ้า TikTok เตือนหรือจำกัด หยุดทั้งวันและส่งการ์ดเดียว ถ้าคนนั้นปิดรับ DM จะข้ามและบันทึกไว้\nความเสี่ยง: การใช้สคริปต์อัตโนมัติอาจขัดข้อตกลงของ TikTok บัญชีอาจถูกจำกัดหรือแบน และ DM เสี่ยงกว่าคอมเมนต์",
  "options": [
    "เปิดได้ ตามกติกาที่ใส่ไว้",
    "ยังไม่เปิด ใช้คอมเมนต์ตอบอย่างเดียว"
  ],
  "job": "bl-first-dm-enable-black_liquidity",
  "count": 5,
  "ids": []
}
```
