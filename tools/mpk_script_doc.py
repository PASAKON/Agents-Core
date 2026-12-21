#!/usr/bin/env python3
"""MYPASAKON client script Google Doc layout + revision markup + ElevenLabs-only text.

Skill: CMO_Procedure_ClientScript_Handoff (section "Readable layout") and CMO_Standard_MYPASAKON_Draft.

Source is a markdown file (header lines, `SCRIPT`, `[LABEL | time | visual]` lines, spoken lines, then FACTS /
EDITOR NOTES appendix). Revision markup inside the SCRIPT section:

    -- <old spoken text> :: <short comment why>     old line kept, dark-red highlight + gray comment
    ++ <new spoken text>                             client recommendation, green highlight

Commands:
    render --md F --doc DOC_ID [--brand bitunix|fxtm]   patch the existing Doc in place (same link)
    spoken --md F                                       print ONLY the text for ElevenLabs
                                                        (drops `--` old lines, keeps `++` and plain lines)
"""
import argparse, html, re, sys, urllib.request

GRAY = "#6b6b6b"
FONT = "font-family:Sarabun,'Noto Sans Thai',Arial;"
YELLOW = "background-color:#fff2a8;"   # wording the client brief requires verbatim
DARKRED = "background-color:#e6a0a0;"  # superseded line kept for history
GREEN = "background-color:#c6e8c6;"    # client recommendation
MANDATORY = {
    "bitunix": ["Cashback สูงสุดแปดเปอร์เซ็นต์", "LINE OA", "เปิดประสบการณ์การเทรดยุคใหม่", "Better Liquidity", "ความเสี่ยงจากการเทรด CFDs"],
    "fxtm": ["FSC Mauritius", "CMA Kenya", "ก่อตั้ง", "ไม่ใช่คำแนะนำการลงทุน"],
}
APPENDIX = ("FACTS", "EDITOR NOTES", "COMPLIANCE", "ON-SCREEN")


def p(text, size, color="#111111", bold=False, italic=False, mt=0, mb=4, bg=""):
    st = f"{FONT}font-size:{size}pt;color:{color};margin:{mt}pt 0 {mb}pt 0;line-height:1.45;"
    st += "font-weight:bold;" if bold else "font-weight:normal;"
    st += "font-style:italic;" if italic else ""
    inner = html.escape(text)
    if bg:
        inner = f'<span style="{bg}">{inner}</span>'
    return f'<p style="{st}">{inner}</p>'


def build(md, brand):
    mand = MANDATORY.get(brand, [])
    out, mode, title_done = ["<html><body>"], "head", False
    for ln in md.splitlines():
        raw = ln.strip()
        if not raw:
            continue
        if raw == "SCRIPT":
            mode = "script"
            out.append(p("ตัวใหญ่ = ประโยคที่พูด   |   ตัวเล็กเทา = โน้ตภาพสำหรับ Editor ไม่ต้องอ่านออกเสียง   |   "
                         "ไฮไลต์เหลือง = ถ้อยคำที่ลูกค้าบรีฟให้พูดตามนี้   |   แดงเข้ม = บรรทัดเก่าที่ถูกแก้ (เก็บไว้ ไม่ใช้พากย์)   |   "
                         "เขียว = ข้อเสนอแนะจากลูกค้า (ใช้พากย์)", 9, GRAY, mt=6, mb=10))
            continue
        if raw.startswith(APPENDIX):
            mode = "appendix"
            out.append(p(raw, 10, GRAY, bold=True, mt=18, mb=3))
            continue
        if mode == "head":
            if raw.startswith("Topic:") and not title_done:
                out.append(p(raw.split(":", 1)[1].strip(), 20, bold=True, mb=6)); title_done = True
            else:
                out.append(p(raw, 10, GRAY, mb=1))
        elif mode == "script":
            m = re.match(r"^\[(.+)\]$", raw)
            if m:
                parts = [x.strip() for x in m.group(1).split("|")]
                out.append(p(f"{parts[0]}   {parts[1] if len(parts) > 1 else ''}".strip(), 10, GRAY, bold=True, mt=16, mb=1))
                if len(parts) > 2:
                    out.append(p("ภาพ: " + " | ".join(parts[2:]), 10, GRAY, italic=True, mb=5))
            elif raw.startswith("--"):
                old, _, cm = raw[2:].strip().partition("::")
                out.append(p(old.strip(), 17, bg=DARKRED, mb=1))
                if cm.strip():
                    out.append(p("แก้เพราะ: " + cm.strip(), 9, GRAY, italic=True, mb=5))
            elif raw.startswith("++"):
                out.append(p(raw[2:].strip(), 17, bg=GREEN, mb=5))
            else:
                out.append(p(raw, 17, bg=YELLOW if any(k in raw for k in mand) else "", mb=5))
        else:
            out.append(p(raw, 10, GRAY, mb=1))
    out.append("</body></html>")
    return "\n".join(out)


def spoken(md):
    lines, on = [], False
    for ln in md.splitlines():
        raw = ln.strip()
        if raw == "SCRIPT":
            on = True; continue
        if raw.startswith(APPENDIX):
            on = False
        if not on or not raw or raw.startswith("--") or re.match(r"^\[.+\]$", raw):
            continue
        lines.append(raw[2:].strip() if raw.startswith("++") else raw)
    return "\n".join(lines)


def render(md_path, doc_id, brand):
    sys.path.insert(0, "/Users/gob/MoonieXHQ/Agents/Core/scripts/gdrive-bridge")
    import ilag_sync as s
    body = build(open(md_path, encoding="utf-8").read(), brand).encode()
    req = urllib.request.Request(s.DRIVE_UPLOAD + f"/{doc_id}?uploadType=media", data=body, method="PATCH",
                                 headers={"Authorization": "Bearer " + s.access_token(), "Content-Type": "text/html; charset=UTF-8"})
    urllib.request.urlopen(req, timeout=120).read()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render"); r.add_argument("--md", required=True); r.add_argument("--doc", required=True)
    r.add_argument("--brand", default="bitunix", choices=list(MANDATORY))
    sp = sub.add_parser("spoken"); sp.add_argument("--md", required=True)
    a = ap.parse_args()
    if a.cmd == "render":
        render(a.md, a.doc, a.brand); print("patched", a.doc)
    else:
        print(spoken(open(a.md, encoding="utf-8").read()))
