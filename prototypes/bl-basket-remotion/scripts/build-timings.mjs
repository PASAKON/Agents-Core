// Builds timings/A.json and timings/B.json.
// Wording is the SCRIPT (whisper misspells Thai); times are speech spans read off the
// voice wav (silencedetect, -35 dB, 0.1 s) and checked against whisper-cli segment times.
// Word times inside a span are spread by grapheme count, so they are interpolated.
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..");
const work = process.env.BL_WORK || `${process.env.HOME}/MoonieXHQ/Assets/BlackLiquidity/basket-pilot1-work`;

const SCRIPT =
  "ถ้าคุณเทรดถึงตีสอง ทุกคืน ติดกันหนึ่งปี จะเกิดอะไรขึ้น ข้อแรก ตาล้า โฟกัสหลุด ดูแท่งเทียนผิด กดออเดอร์ผิดฝั่ง " +
  "ข้อสอง พักผ่อนไม่พอ อารมณ์แกว่ง ขาดทุนแล้วอยากเอาคืน ข้อสาม ปิดจอแล้วก็ยังหลับยาก เพราะห้องสว่าง หัวยังคิดเรื่องกราฟ " +
  "เทรดเดอร์ที่อยู่รอดในตลาด ไม่ได้เก่งกว่าคุณ แต่เขาจัดเวลานอนเป็น ตัวที่ผมแนะนำ อยู่ในตะกร้าแล้ว";

// id -> words; a word is never split across caption lines
const PHRASES = {
  1: ["ถ้าคุณ", "เทรด", "ถึง", "ตีสอง"],
  2: ["ทุกคืน"],
  3: ["ติดกัน", "หนึ่งปี"],
  4: ["จะเกิด", "อะไร", "ขึ้น"],
  5: ["ข้อแรก"],
  6: ["ตาล้า"],
  7: ["โฟกัส", "หลุด"],
  8: ["ดูแท่ง", "เทียนผิด"],
  9: ["กดออเดอร์", "ผิดฝั่ง"],
  10: ["ข้อสอง"],
  11: ["พักผ่อน", "ไม่พอ"],
  12: ["อารมณ์", "แกว่ง"],
  13: ["ขาดทุน", "แล้ว", "อยากเอาคืน"],
  14: ["ข้อสาม"],
  15: ["ปิดจอ", "แล้วก็", "ยัง", "หลับยาก"],
  16: ["เพราะ", "ห้องสว่าง"],
  17: ["หัวยัง", "คิดเรื่อง", "กราฟ"],
  18: ["เทรดเดอร์", "ที่อยู่รอด", "ในตลาด"],
  19: ["ไม่ได้", "เก่งกว่าคุณ"],
  20: ["แต่เขา", "จัดเวลา", "นอนเป็น"],
  21: ["ตัวที่", "ผมแนะนำ"],
  22: ["อยู่ใน", "ตะกร้า", "แล้ว"],
};
// caption chunk = phrases on screen together
const CHUNKS = [[1], [2, 3], [4], [5], [6, 7], [8], [9], [10], [11], [12], [13], [14], [15], [16], [17], [18], [19], [20], [21], [22]];

// speech spans: [phrase ids sharing one continuous span, start, end] (voice-clock seconds)
const ARMS = {
  A: {
    wav: "A_pilot1_no6.wav", voiceEnd: 26.92, cut: 24.62,
    spans: [
      [[1], 0.159, 1.463], [[2], 1.593, 2.001], [[3], 2.147, 3.108], [[4], 3.271, 4.013],
      [[5], 4.651, 5.088], [[6], 5.613, 6.239], [[7], 6.493, 6.999], [[8], 7.287, 8.185], [[9], 8.301, 9.295],
      [[10], 10.246, 10.731], [[11], 11.112, 11.858], [[12], 12.119, 12.668], [[13], 13.034, 14.329],
      [[14], 15.093, 15.542], [[15], 15.959, 17.334], [[16], 17.611, 18.323], [[17], 18.570, 19.421],
      [[18], 20.426, 21.726], [[19], 21.901, 22.711], [[20], 23.030, 24.324],
      [[21], 24.914, 25.721], [[22], 25.904, 26.698],
    ],
  },
  B: {
    wav: "B_pilot1_no6.wav", voiceEnd: 22.16, cut: 20.43,
    spans: [
      [[1, 2, 3], 0.203, 2.420], [[4], 2.622, 3.263],
      [[5], 3.771, 4.135], [[6], 4.450, 4.985], [[7], 5.174, 5.658], [[8], 5.907, 6.623], [[9], 6.817, 7.539],
      [[10], 8.114, 8.629], [[11], 8.821, 9.580], [[12], 9.827, 10.375], [[13], 10.650, 11.697],
      [[14], 12.228, 12.722], [[15], 12.997, 14.077], [[16, 17], 14.368, 16.034],
      [[18], 16.626, 17.705], [[19], 17.944, 18.681], [[20], 19.055, 20.164],
      [[21, 22], 20.694, 21.862],
    ],
  },
};

const GAP = 4; // PRODUCT SLOT, seconds, inserted at `cut`
const TAIL = 0.4; // hold after the last word
const grapheme = new Intl.Segmenter("th", { granularity: "grapheme" });
const gcount = (s) => [...grapheme.segment(s)].length;
const r3 = (x) => Math.round(x * 1000) / 1000;

const joined = Object.values(PHRASES).map((w) => w.join("")).join("");
if (joined !== SCRIPT.replace(/ /g, "")) throw new Error("PHRASES do not spell the script");
const flat = CHUNKS.flat().sort((a, b) => a - b);
if (flat.join() !== Object.keys(PHRASES).join()) throw new Error("CHUNKS must cover every phrase once");

for (const [arm, cfg] of Object.entries(ARMS)) {
  const whisper = JSON.parse(readFileSync(join(work, `whisper_${arm}.json`), "utf8"));
  const segs = whisper.transcription.map((s) => ({ from: s.offsets.from / 1000, to: s.offsets.to / 1000, text: s.text.trim() }));
  const out = (t) => r3(t >= cfg.cut ? t + GAP : t); // voice clock -> output clock
  const phrases = {};
  for (const [ids, s0, s1] of cfg.spans) {
    const words = ids.flatMap((id) => PHRASES[id].map((w) => ({ id, w })));
    const total = words.reduce((n, x) => n + gcount(x.w), 0);
    let t = s0;
    for (const x of words) {
      const d = ((s1 - s0) * gcount(x.w)) / total;
      (phrases[x.id] ||= { id: x.id, words: [] }).words.push({ w: x.w, vs: r3(t), ve: r3(t + d) });
      t += d;
    }
    for (const id of ids) phrases[id].interpolated = ids.length > 1;
  }
  const list = Object.values(phrases).map((p) => {
    const vs = p.words[0].vs, ve = p.words.at(-1).ve;
    return {
      id: p.id, text: PHRASES[p.id].join(""), vs, ve, start: out(vs), end: out(ve), interpolated: p.interpolated,
      words: p.words.map((x) => ({ w: x.w, vs: x.vs, ve: x.ve, start: out(x.vs), end: out(x.ve) })),
    };
  });
  const P = (id) => list.find((p) => p.id === id);
  const mid = (prevId, id) => r3((P(prevId).ve + P(id).vs) / 2); // cut in the pause before a new beat
  const b = { p1: mid(4, 5), p2: mid(9, 10), p3: mid(13, 14), turn: mid(17, 18) };
  const total = r3(cfg.voiceEnd + GAP + TAIL);
  const shots = [
    { id: "hook", clip: "clip67.mp4", from: 0, to: b.p1 },
    { id: "point1", clip: "clip70.mp4", from: b.p1, to: b.p2 },
    { id: "point2", clip: "clip15.mp4", from: b.p2, to: b.p3 },
    { id: "point3", clip: "clip70.mp4", from: b.p3, to: b.turn, placeholder: true },
    { id: "turn", clip: "clip77.mp4", from: b.turn, to: cfg.cut },
    { id: "product", clip: null, from: cfg.cut, to: r3(cfg.cut + GAP), placeholder: true },
    { id: "cta", clip: "clip69.mp4", from: r3(cfg.cut + GAP), to: total },
  ];
  const json = {
    arm, wav: cfg.wav, voiceDur: cfg.voiceEnd, cut: cfg.cut, gap: GAP, total,
    note: "times in seconds; vs/ve = voice clock, start/end = output clock (after the PRODUCT SLOT gap)",
    chunks: CHUNKS, shots, phrases: list,
    whisperSegments: segs,
  };
  mkdirSync(join(root, "timings"), { recursive: true });
  writeFileSync(join(root, "timings", `${arm}.json`), JSON.stringify(json, null, 1));
  console.log(arm, "total", total, "shots", shots.map((s) => `${s.id} ${s.from}-${s.to}`).join(" | "));
}
