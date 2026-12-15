#!/usr/bin/env bash
# check-post-text.sh — refuse text that reads as AI-written before it is published.
#
#   ./scripts/check-post-text.sh [--mode social|formal] [--strict-warn|--no-warn] <file>...
#   cat draft.txt | ./scripts/check-post-text.sh [--mode social|formal] -
#
# CEO 2026-09-17, 2026-10-26, 2026-12-07:
#   - Every public, customer-facing, on-screen video, social, chat, and formal text across
#     all MoonieX HQ channels, projects, and products (TH & EN) must pass this gate.
#   - --mode social (default): blocks all 13 non-keyboard glyphs (—, –, …, “ ”, ‘ ’, « », ·, →, ←, ×).
#   - --mode formal (contracts, quotations, invoices, official letters): allows print curly quotes
#     (“ ” ‘ ’) and numeric/date en-dash ranges (e.g. 10–15, 2026–2027), while still blocking
#     clause-joining — / –, « », …, ·, →, ←, ×.
#   - Prints bilingual TH/EN AI-slop phrase warnings ([WARN]); pass --strict-warn to fail on warnings.
#   - Two Thai misspellings always fail (every mode): อย่าพึ่ง -> อย่าเพิ่ง, ทับมือ -> พักมือ (COO 2026-12-16).
set -uo pipefail

MODE="social"
WARN_MODE="warn"   # warn | strict | off
FILES=()

usage() {
  echo "usage: $0 [--mode social|formal] [--social|--formal] [--strict-warn|--no-warn] <file>... | -" >&2
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --mode)
      [ $# -ge 2 ] || usage
      MODE="$2"
      shift 2
      ;;
    --mode=*)
      MODE="${1#--mode=}"
      shift
      ;;
    --social)
      MODE="social"
      shift
      ;;
    --formal)
      MODE="formal"
      shift
      ;;
    --strict-warn)
      WARN_MODE="strict"
      shift
      ;;
    --no-warn)
      WARN_MODE="off"
      shift
      ;;
    -h|--help)
      usage
      ;;
    --)
      shift
      while [ $# -gt 0 ]; do FILES+=("$1"); shift; done
      ;;
    -?*)
      usage
      ;;
    *)
      FILES+=("$1")
      shift
      ;;
  esac
done

case "$MODE" in
  social|formal) ;;
  *) echo "ไม่รู้จักโหมด: $MODE (ใช้ social หรือ formal)" >&2; exit 2 ;;
esac

[ ${#FILES[@]} -eq 0 ] && usage

# char | name | what to use instead
BANNED_SOCIAL=$'—|em dash|เว้นวรรค หรือขึ้นบรรทัดใหม่ (EN: comma/period)
–|en dash|-
…|ellipsis|... (จุดสามจุดพิมพ์เอง)
“|smart quote|"
”|smart quote|"
‘|smart quote|'"'"'
’|smart quote|'"'"'
«|guillemet|" หรือไม่ต้องใส่ (CEO 2026-10-26)
»|guillemet|" หรือไม่ต้องใส่ (CEO 2026-10-26)
·|middle dot|- หรือ / หรือขึ้นบรรทัดใหม่
→|arrow|-> หรือเขียนเป็นคำ
←|arrow|<- หรือเขียนเป็นคำ
×|multiplication sign|x'

BANNED_FORMAL=$'—|em dash|จุลภาค อัฒภาค หรือแบ่งประโยค (ห้ามใช้ — คั่นประโยค)
…|ellipsis|เขียนข้อความให้จบสมบูรณ์ในเอกสารทางการ
«|guillemet|" หรือไม่ต้องใส่ (CEO 2026-10-26: ห้ามใช้ในไทย/เอกสารทุกชนิด)
»|guillemet|" หรือไม่ต้องใส่ (CEO 2026-10-26: ห้ามใช้ในไทย/เอกสารทุกชนิด)
·|middle dot|- หรือ / หรือจัดคอลัมน์ตาราง
→|arrow|เขียนเป็นคำเชื่อม (เช่น ส่งผลให้)
←|arrow|เขียนเป็นคำเชื่อม
×|multiplication sign|x'

scan() {          # $1=label  $2=path
  local label="$1" path="$2" bad=0
  local banned_list="$BANNED_SOCIAL"
  [ "$MODE" = "formal" ] && banned_list="$BANNED_FORMAL"

  while IFS='|' read -r ch name fix; do
    [ -z "$ch" ] && continue
    local hits
    hits=$(grep -n -- "$ch" "$path" 2>/dev/null) || continue
    [ -z "$hits" ] && continue
    bad=1
    printf '\033[31m  ✗ %s\033[0m  (%s)  ใช้แทน: %s\n' "$ch" "$name" "$fix"
    echo "$hits" | head -5 | sed 's/^/      /'
    local n; n=$(echo "$hits" | wc -l)
    [ "$n" -gt 5 ] && echo "      ... อีก $((n-5)) บรรทัด"
  done <<< "$banned_list"

  # Formal en-dash range check + bilingual TH/EN AI-slop phrase warnings (portable Python stdlib)
  local py_rc=0
  python3 - "$path" "$MODE" "$WARN_MODE" <<'PY' || py_rc=$?
import re
import sys

path, mode, warn_mode = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, "r", encoding="utf-8", errors="replace") as fh:
    lines = [ln.rstrip("\r\n") for ln in fh]

hard_fail = False
warn_hit = False

if mode == "formal":
    bad_endash = []
    for idx, line in enumerate(lines, 1):
        if "\u2013" not in line:
            continue
        cleaned = re.sub(r"[0-9A-Za-z\u0e00-\u0e7f]\u2013[0-9A-Za-z\u0e00-\u0e7f]", "", line)
        if "\u2013" in cleaned:
            bad_endash.append(f"      {idx}:{line}")
    if bad_endash:
        hard_fail = True
        print("\033[31m  ✗ –\033[0m  (en dash นอกช่วงตัวเลข/วันที่)  ใช้แทน: ใช้ – เฉพาะช่วงตัวเลขติดกัน (เช่น 10–15) ห้ามใช้คั่นประโยค")
        for row in bad_endash[:5]:
            print(row)

# Thai misspellings ruled out by the COO review of 2026-12-16 (task-14ef9234). A hard fail in every mode:
# a wrong spelling is not a style opinion. The look-arounds keep the correct words that contain them:
# อย่าพึ่งพา (do not rely on) and มือทับมือ (hand on hand). scripts/line_autopost/gen_week.py keeps the same two
# rules for its own prompt and flags (a test runs both on the same strings).
MISSPELLINGS = [
    (re.compile(r"อย่าพึ่ง(?!พา)"), "อย่าพึ่ง", "อย่าเพิ่ง"),
    (re.compile(r"(?<!มือ)ทับมือ"), "ทับมือ", "พักมือ"),
]
for rx, wrong, right in MISSPELLINGS:
    rows = [f"      {idx}:{ln}" for idx, ln in enumerate(lines, 1) if rx.search(ln)]
    if rows:
        hard_fail = True
        print(f"\033[31m  ✗ {wrong}\033[0m  (สะกดผิด)  ใช้แทน: {right}")
        for row in rows[:5]:
            print(row)

if warn_mode != "off":
    patterns = [
        (
            "TH Not-X-but-Y",
            re.compile(r"ไม่ใช่แค่[^\n]{1,80}แต่"),
            "ตัดครึ่งแรกถ้าไม่ใช่การแก้ความเข้าใจผิดจริง พูดข้อเท็จจริงตรงๆ",
        ),
        (
            "TH Not-only-but",
            re.compile(r"ไม่เพียงแต่[^\n]{1,80}(?:แต่ยัง|ยัง)"),
            "พูดประเด็นหลักตรงๆ ไม่ต้องตั้งแง่อวย",
        ),
        (
            "TH Staged opener",
            re.compile(r"(?:ในยุคที่|ในยุคปัจจุบัน|ปฏิเสธไม่ได้ว่า|มาดูกันเลยว่า|สรุปง่ายๆ\s*คือ)"),
            "ตัดคำเกริ่นออก เริ่มที่ข้อเท็จจริงทันที",
        ),
        (
            "TH AI buzzword",
            re.compile(r"(?:ปลดล็อกศักยภาพ|ไร้รอยต่อ|เป็นกุญแจสำคัญ|ก้าวข้ามขีดจำกัด|ทำการดำเนินการ)"),
            "ใช้คำกริยาธรรมดาที่คนพูดจริง (ทำ, ช่วย, ลดเวลา, ตรวจสอบ)",
        ),
        (
            "TH Chatbot residue",
            re.compile(r"หวังว่าจะเป็นประโยชน์"),
            "ตัดคำปิดท้ายแบบแชตบอทออก (ยกเว้น ปล. บทความยาวตามสไตล์ CEO)",
        ),
        (
            "EN Not-X-but-Y",
            re.compile(r"\bnot\s+(?:just|only|merely)\b[^\n]{1,80}\bbut\b", re.IGNORECASE),
            "State the point directly unless correcting a real misconception",
        ),
        (
            "EN Staged opener",
            re.compile(
                r"(?:in today['\u2019]s fast-paced|let['\u2019]s dive (?:in|into|deep)|here['\u2019]s what you need to know|it['\u2019]s no secret that)",
                re.IGNORECASE,
            ),
            "Delete the throat-clearing opener and start with the fact",
        ),
        (
            "EN AI trope word",
            re.compile(
                r"\b(?:delve|delving|tapestry|game-changer|unlock your potential|harness the power of|underscores?|pivotal|seamless|utilize|synergy|empower)\b",
                re.IGNORECASE,
            ),
            "Replace AI buzzwords with plain English verbs (use, help, show, improve)",
        ),
        (
            "EN Chatbot residue",
            re.compile(r"(?:i hope this helps|let that sink in|read that again)", re.IGNORECASE),
            "Strip chatbot wrapper / dramatic one-liner",
        ),
    ]
    if mode == "social":
        patterns.append(
            (
                "TH Stacked connector",
                re.compile(r"(?:นอกจากนี้|ยิ่งไปกว่านั้น|อย่างไรก็ตาม)"),
                'ในโพสต์โซเชียล/แชต ใช้ "แต่" "แล้วก็" หรือขึ้นบรรทัดใหม่แทนคำเชื่อมเรียงความ',
            )
        )

    for wname, rx, wfix in patterns:
        matches = [f"      {idx}:{ln}" for idx, ln in enumerate(lines, 1) if rx.search(ln)]
        if matches:
            warn_hit = True
            print(f"\033[33m  ⚠ [WARN] {wname}\033[0m  คำแนะนำ: {wfix}")
            for row in matches[:3]:
                print(row)

if hard_fail or (warn_mode == "strict" and warn_hit):
    sys.exit(1)
sys.exit(0)
PY
  if [ "$py_rc" -ne 0 ]; then
    bad=1
  fi

  if [ "$bad" -eq 0 ]; then
    printf '\033[32m  ✓ %s ผ่าน (mode=%s)\033[0m\n' "$label" "$MODE"; return 0
  fi
  printf '\033[31m  → %s ไม่ผ่าน (mode=%s)\033[0m\n' "$label" "$MODE"; return 1
}

rc=0
for f in "${FILES[@]}"; do
  if [ "$f" = "-" ]; then
    tmp=$(mktemp); cat > "$tmp"; echo "stdin:"; scan "stdin" "$tmp" || rc=1; rm -f "$tmp"
  else
    [ -f "$f" ] || { echo "ไม่พบไฟล์: $f" >&2; rc=2; continue; }
    echo "$f:"; scan "$f" "$f" || rc=1
  fi
done
exit $rc
