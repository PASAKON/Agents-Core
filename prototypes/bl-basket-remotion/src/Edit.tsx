import React from "react";
import {
  AbsoluteFill,
  Audio,
  Easing,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import { loadFont } from "@remotion/google-fonts/Kanit";

const { fontFamily } = loadFont("normal", { weights: ["800"], subsets: ["thai", "latin"] });

export const INK = "#07080A";
export const WHITE = "#F4F6F7";
export const YELLOW = "#F4DF14";
export const RED = "#E0202F";
export const NEON = "#FF2D40";

// TikTok geometry on this canvas (CMO_Procedure_BlackLiquidity_Cut 6c): content x 120..840,
// nothing in the bottom 20% (y > 1536).
const SAFE_LEFT = 120;
const SAFE_W = 720;
const CAPTION_BOTTOM = 1500;

export type Word = { w: string; start: number; end: number };
export type Phrase = { id: number; text: string; start: number; end: number; words: Word[] };
export type Shot = { id: string; clip: string | null; from: number; to: number; placeholder?: boolean };
export type Timing = {
  arm: string;
  wav: string;
  cut: number;
  gap: number;
  total: number;
  chunks: number[][];
  shots: Shot[];
  phrases: Phrase[];
};

// clip lengths (s) read with ffprobe; a shot longer than its clip plays slightly slow instead of freezing
const CLIP_DUR: Record<string, number> = {
  "clip67.mp4": 5.04,
  "clip70.mp4": 5.04,
  "clip15.mp4": 8.04,
  "clip77.mp4": 5.04,
  "clip69.mp4": 5.04,
};

const expoOut = Easing.out(Easing.exp);
const strokeText = (px: number): React.CSSProperties => ({
  WebkitTextStroke: `${px}px ${INK}`,
  paintOrder: "stroke fill",
  textShadow: `0 6px 28px rgba(7,8,10,0.85)`,
});

const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;

const ShotView: React.FC<{ shot: Shot }> = ({ shot }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  if (!shot.clip) return <AbsoluteFill style={{ background: INK }} />;
  const dur = shot.to - shot.from;
  const rate = Math.min(1, (CLIP_DUR[shot.clip] - 0.08) / dur);
  const p = frame / Math.max(1, Math.round(dur * fps));
  const placeholder = shot.id === "point3";
  // placeholder for the bedroom shot: re-used laptop clip, zoomed onto the screen and graded dark/blue
  const scale = placeholder ? 1.55 + 0.2 * p : 1.0 + 0.07 * p;
  return (
    <AbsoluteFill style={{ background: INK, overflow: "hidden" }}>
      <AbsoluteFill
        style={{
          transform: `scale(${scale})`,
          transformOrigin: placeholder ? "55% 53%" : "50% 40%",
          filter: placeholder ? "brightness(0.34) saturate(0.6) contrast(1.15)" : undefined,
        }}
      >
        <OffthreadVideo
          src={staticFile(shot.clip)}
          muted
          playbackRate={rate}
          style={{ width: 1080, height: 1920, objectFit: "cover" }}
        />
      </AbsoluteFill>
      {placeholder ? <AbsoluteFill style={{ background: "rgba(14,30,70,0.38)" }} /> : null}
      {/* ground for the caption band */}
      <AbsoluteFill
        style={{ background: "linear-gradient(to bottom, rgba(7,8,10,0) 58%, rgba(7,8,10,0.62) 100%)" }}
      />
    </AbsoluteFill>
  );
};

const ProductCard: React.FC = () => {
  const frame = useCurrentFrame();
  const x = interpolate(frame, [0, 14], [0, 100], { ...clamp, easing: expoOut });
  return (
    <AbsoluteFill style={{ background: INK, justifyContent: "center", alignItems: "center" }}>
      <div
        style={{
          fontFamily,
          fontWeight: 800,
          fontSize: 190,
          letterSpacing: 6,
          color: WHITE,
          clipPath: `inset(0 ${100 - x}% 0 0)`,
        }}
      >
        PRODUCT
      </div>
      <div style={{ position: "absolute", top: 1060, width: 520 * (x / 100), height: 6, background: NEON, boxShadow: `0 0 24px ${NEON}` }} />
    </AbsoluteFill>
  );
};

const AiLabel: React.FC = () => (
  <div
    style={{
      position: "absolute",
      left: SAFE_LEFT,
      top: 262,
      fontFamily,
      fontWeight: 800,
      fontSize: 34,
      color: WHITE,
      background: "rgba(7,8,10,0.72)",
      border: "2px solid rgba(244,246,247,0.55)",
      borderRadius: 14,
      padding: "6px 22px 10px",
      whiteSpace: "nowrap",
      lineHeight: 1.4,
    }}
  >
    เนื้อหานี้สร้างด้วย AI
  </div>
);

// ---------- captions -------------------------------------------------------------------------
const Captions: React.FC<{ t: number; chunks: number[][]; phrases: Phrase[] }> = ({ t, chunks, phrases }) => {
  const byId = (id: number) => phrases.find((p) => p.id === id)!;
  const spans = chunks.map((ids) => {
    const ps = ids.map(byId);
    return { words: ps.flatMap((p) => p.words), start: ps[0].start, end: ps[ps.length - 1].end };
  });
  const i = spans.findIndex((c, k) => {
    const next = spans[k + 1];
    const until = Math.min(c.end + 0.2, next ? next.start - 0.02 : 1e9);
    return t >= c.start - 0.04 && t < until;
  });
  if (i < 0) return null;
  const c = spans[i];
  return (
    <div
      style={{
        position: "absolute",
        left: SAFE_LEFT,
        width: SAFE_W,
        bottom: 1920 - CAPTION_BOTTOM,
        textAlign: "center",
        fontFamily,
        fontWeight: 800,
        fontSize: 80,
        lineHeight: 1.42,
        color: WHITE,
      }}
    >
      {c.words.map((w, k) => {
        const active = t >= w.start && (k === c.words.length - 1 || t < c.words[k + 1].start);
        const pop = active ? interpolate(t - w.start, [0, 0.12], [0.9, 1.08], { ...clamp, easing: expoOut }) : 1;
        return (
          <span
            key={k}
            style={{
              display: "inline-block",
              whiteSpace: "nowrap",
              margin: "0 0.08em",
              color: active ? YELLOW : WHITE,
              transform: `scale(${pop})`,
              ...strokeText(16),
            }}
          >
            {w.w}
          </span>
        );
      })}
    </div>
  );
};

// ---------- titles ---------------------------------------------------------------------------
const Title: React.FC<{ lines: { text: string; color?: string }[][]; top: number; size: number }> = ({
  lines,
  top,
  size,
}) => {
  const frame = useCurrentFrame();
  return (
    <div
      style={{
        position: "absolute",
        left: SAFE_LEFT,
        width: SAFE_W,
        top,
        textAlign: "center",
        fontFamily,
        fontWeight: 800,
        fontSize: size,
        lineHeight: 1.3,
      }}
    >
      {lines.map((line, i) => {
        const x = interpolate(frame, [i * 5, i * 5 + 14], [0, 100], { ...clamp, easing: expoOut });
        return (
          <div key={i} style={{ clipPath: `inset(-40% ${100 - x}% -40% 0)`, whiteSpace: "nowrap", ...strokeText(18) }}>
            {line.map((seg, k) => (
              <span key={k} style={{ color: seg.color ?? WHITE }}>
                {seg.text}
              </span>
            ))}
          </div>
        );
      })}
    </div>
  );
};

const BasketCue: React.FC = () => {
  const frame = useCurrentFrame();
  const bob = Math.sin(frame / 4) * 10;
  const x = interpolate(frame, [6, 20], [0, 100], { ...clamp, easing: expoOut });
  return (
    <div
      style={{
        position: "absolute",
        left: SAFE_LEFT,
        top: 1250,
        display: "flex",
        alignItems: "center",
        gap: 20,
        padding: "12px 28px",
        background: "rgba(7,8,10,0.82)",
        border: `4px solid ${NEON}`,
        borderRadius: 28,
        boxShadow: `0 0 36px rgba(255,45,64,0.55)`,
        clipPath: `inset(-40px ${100 - x}% -40px 0)`,
      }}
    >
      <svg width="84" height="84" viewBox="0 0 24 24" fill="none" stroke={WHITE} strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
        <path d="M3 9h18l-2 11H5L3 9z" />
        <path d="M8 9l3-5M16 9l-3-5" />
        <path d="M9 13v4M12 13v4M15 13v4" />
      </svg>
      <svg width="84" height="84" viewBox="0 0 24 24" style={{ transform: `translateY(${bob}px)` }}>
        <path d="M12 3v14M5 11l7 8 7-8" fill="none" stroke={NEON} strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </div>
  );
};

// ---------- number cards ---------------------------------------------------------------------
const NumberCard: React.FC<{ n: number; word: Word; shotEnd: number }> = ({ n, word, shotEnd }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const t = frame / fps;
  const inAt = word.start - 0.06;
  const holdEnd = word.end + 0.3;
  const sIn = spring({ frame: frame - Math.round(inAt * fps), fps, config: { damping: 11, stiffness: 160 } });
  const shrink = interpolate(t, [holdEnd, holdEnd + 0.35], [0, 1], { ...clamp, easing: expoOut });
  const scale = interpolate(shrink, [0, 1], [1, 0.3]) * sIn;
  const dx = interpolate(shrink, [0, 1], [0, -330]);
  const dy = interpolate(shrink, [0, 1], [0, -250]);
  const out = interpolate(t, [shotEnd - 0.12, shotEnd], [1, 0], clamp);
  if (t < inAt || out <= 0) return null;
  return (
    <div
      style={{
        position: "absolute",
        left: 540 - 220,
        top: 700 - 220,
        width: 440,
        height: 440,
        borderRadius: 64,
        background: "rgba(7,8,10,0.86)",
        border: `10px solid ${RED}`,
        boxShadow: `0 0 70px rgba(255,45,64,0.75), inset 0 0 40px rgba(224,32,47,0.25)`,
        display: "flex",
        justifyContent: "center",
        alignItems: "center",
        transform: `translate(${dx}px, ${dy}px) scale(${scale})`,
        opacity: out,
      }}
    >
      <span
        style={{
          fontFamily,
          fontWeight: 800,
          fontSize: 380,
          lineHeight: 1.1,
          color: RED,
          textShadow: `0 0 40px ${NEON}`,
        }}
      >
        {n}
      </span>
    </div>
  );
};

// ---------- the edit -------------------------------------------------------------------------
export const Edit: React.FC<{ timing: Timing }> = ({ timing }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const t = frame / fps;
  const F = (s: number) => Math.round(s * fps);
  const shot = (id: string) => timing.shots.find((s) => s.id === id)!;
  const phrase = (id: number) => timing.phrases.find((p) => p.id === id)!;
  const cutF = F(timing.cut);
  const resumeF = F(timing.cut + timing.gap);
  const cards: [number, string][] = [[5, "point1"], [10, "point2"], [14, "point3"]];

  return (
    <AbsoluteFill style={{ background: INK, fontFamily }}>
      {timing.shots.map((s) => (
        <Sequence key={s.id} from={F(s.from)} durationInFrames={F(s.to) - F(s.from)}>
          {s.id === "product" ? <ProductCard /> : <ShotView shot={s} />}
        </Sequence>
      ))}

      {/* titles */}
      <Sequence from={0} durationInFrames={F(shot("hook").to)}>
        <Title
          top={890}
          size={112}
          lines={[
            [{ text: "เทรดถึง" }, { text: "ตี 2", color: YELLOW }],
            [{ text: "ทุกคืน " }, { text: "1 ปี", color: YELLOW }],
          ]}
        />
      </Sequence>
      <Sequence from={F(shot("turn").from)} durationInFrames={F(shot("turn").to) - F(shot("turn").from)}>
        <Title
          top={890}
          size={108}
          lines={[[{ text: "คนที่รอด" }], [{ text: "ไม่ได้", color: YELLOW }, { text: "เก่งกว่า" }]]}
        />
      </Sequence>
      <Sequence from={F(shot("cta").from)} durationInFrames={F(shot("cta").to) - F(shot("cta").from)}>
        <Title top={1060} size={120} lines={[[{ text: "อยู่ใน" }, { text: "ตะกร้า", color: YELLOW }]]} />
        <BasketCue />
      </Sequence>

      {/* number cards */}
      {cards.map(([id, shotId]) => (
        <NumberCard
          key={id}
          n={id === 5 ? 1 : id === 10 ? 2 : 3}
          word={{ w: phrase(id).text, start: phrase(id).start, end: phrase(id).end }}
          shotEnd={shot(shotId).to}
        />
      ))}

      <Captions t={t} chunks={timing.chunks} phrases={timing.phrases} />
      <AiLabel />

      {/* voice: one take, split at the PRODUCT SLOT so line 6 can be spliced into the gap */}
      <Sequence from={0} durationInFrames={cutF}>
        <Audio src={staticFile(timing.wav)} />
      </Sequence>
      <Sequence from={resumeF}>
        <Audio src={staticFile(timing.wav)} startFrom={cutF} />
      </Sequence>
    </AbsoluteFill>
  );
};
