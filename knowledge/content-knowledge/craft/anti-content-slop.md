# Anti-content-slop rules

Concrete, checkable rules for MoonieX content work across all channels and products. Every rule traces to a
real incident or a documented brand decision — no abstract theory. Org-wide binding rules and the bilingual brand matrix live in `.claude/skills/ALL_Rules_HumanVoice/SKILL.md` and `.claude/skills/CMO_Standard_HumanVoice_BrandMatrix/SKILL.md`.

## P0 — Auto-reject (must fix before shipping)

1. **AI trope words** — any occurrence of these in published copy is an
   automatic reject: "unlock", "elevate", "delve", "harness the power of",
   "in today's fast-paced world", "tapestry of", "seamless",
   "game-changer", "leverage" (as verb), "empower", "transform your
   journey".
   *Incident: 2026-05 auto-generated rebate posts read like SaaS landing
   pages; user trust dropped.*

2. **Em-dash and non-keyboard glyphs in public copy** — Neither Thai nor English public social copy uses em-dash (`—`), guillemets (`« »`), middle-dot (`·`), single-char ellipsis (`…`), or curly quotes (`“ ”`). In Thai, use a space or a line break (never a sentence-ending period); in English, use a comma, period, or colon. Enforced mechanically by `scripts/check-post-text.sh` (`--mode social` default; `--mode formal` for contracts/quotations).
   `[SUPERSEDED 2026-12-07]` "Use period or middle-dot (·) instead. English-only sections may use em-dash sparingly (max 1 per 200 words)." — `·` is banned by `check-post-text.sh` in social posts, Thai statements do not end with `.`, and `—` is banned across both TH and EN public copy (CEO rulings 2026-09-17, 2026-10-26, 2026-12-07).
   *Checkable: `bash scripts/check-post-text.sh <file>`.*

3. **Percentage-based rebate claim** — MoonieX rebates are stated as
   $/lot (XM $15/lot, Exness $8/lot). Never convert to a percentage.
   "คืน 80%" is wrong; "รับคืน $15/lot (80% IB share)" is correct.
   *Incident: percentage claims attract DSI scrutiny (wiki DSI
   crackdown).*

4. **Crude Thai pronouns** — มึง, กู, มั้ย (as มึง+อะ) in any published
   social caption, chatbot reply, MYPASAKON script, MoonieX post, or product copy. Casual register is fine (ครับ, ค่ะ, นะ, เนอะ); crude is not. *(Sole channel exception: spoken avatar audio lines inside `BLACK LIQUIDITY` video scripts only — never in BL captions or bots; see `ALL_Rules_HumanVoice` rule 2.)*
   *Checkable: `grep -E 'มึง|กู' <file>` on all non-BL-spoken files.*

## P1 — Should fix

5. **Mid-sentence emoji** — Emoji inside a sentence ("รับคืน💰$15/lot")
   breaks the FB caption standard. One trailing 🙏 on the CTA line is
   the sole permitted exception.
   *Checkable: `grep -Pn '[\x{1F300}-\x{1F9FF}]' <file>` on non-CTA
   lines.*

6. **Bare "unlimited" / "infinite"** — Rebates accrue only on closed
   lots. "รับคืนไม่จำกัด" is misleading. Use "รับคืนตามปริมาณการเทรดจริง".
   *Incident: user complained expected vs actual rebate mismatch.*

7. **Missing disclaimer on financial claims** — Any post mentioning
   $/lot, returns, or savings must include: "รีเบทขึ้นกับปริมาณการเทรดจริง"
   or equivalent. Zero exceptions.
   *Checkable: if `$` or `lot` appears in copy, disclaimer must follow.*

## P2 — Nice to fix

8. **Headline >10 words** — FB hook lines over 10 words get truncated in
   feed. Keep hook ≤10 Thai words.

9. **Hashtag count >5** — FB caption standard caps at 5 tags. Extra tags
   are noise, not reach.

10. **English acronym without Thai gloss** — First use of IB, CFD, P&L
    should include Thai explanation in parentheses: "IB (Introducing
    Broker)".
