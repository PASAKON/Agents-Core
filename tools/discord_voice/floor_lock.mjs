/**
 * Pure ESM zero-dependency voice floor state machine, single-ear topology loader,
 * and CEO-only hardware packet gate for T007 Phase 1 (Option B-Lite).
 */

export const MAX_CONSECUTIVE_AGENT_TURNS = 2;
const SNOWFLAKE_RE = /^\d{15,22}$/;

export const BOT_DEFINITIONS = Object.freeze([
  Object.freeze({ role: 'cos', displayName: 'SomPong (COS)', tokenEnv: 'DISCORD_COS_BOT_TOKEN', selfDeaf: false, required: true }),
  Object.freeze({ role: 'cto', displayName: 'Kavin (CTO)', tokenEnv: 'DISCORD_CTO_BOT_TOKEN', selfDeaf: true, required: true }),
  Object.freeze({ role: 'cmo', displayName: 'CMO', tokenEnv: 'DISCORD_CMO_BOT_TOKEN', selfDeaf: true, required: false }),
  Object.freeze({ role: 'cgo', displayName: 'CGO', tokenEnv: 'DISCORD_CGO_BOT_TOKEN', selfDeaf: true, required: false }),
  Object.freeze({ role: 'cfo', displayName: 'CFO', tokenEnv: 'DISCORD_CFO_BOT_TOKEN', selfDeaf: true, required: false }),
]);

export function assertValidSnowflake(userId, label = 'userId') {
  const clean = String(userId ?? '').trim();
  if (!SNOWFLAKE_RE.test(clean)) {
    throw new Error(`invalid_${label}: must be a 15-22 digit numeric snowflake`);
  }
  return clean;
}

/**
 * Dynamic 2..5 bot topology loader. Enforces strictly ONE listening ear (`cos`, selfDeaf: false)
 * while every other bot joins with `selfDeaf: true`.
 */
export function buildBotTopology(env = {}) {
  const ceoUserId = assertValidSnowflake(env.DISCORD_CEO_USER_ID, 'ceo_user_id');
  const bots = [];
  for (const def of BOT_DEFINITIONS) {
    const token = String(env[def.tokenEnv] ?? '').trim();
    if (token) {
      bots.push({
        role: def.role,
        displayName: def.displayName,
        tokenEnv: def.tokenEnv,
        selfDeaf: def.selfDeaf,
        receiverEnabled: !def.selfDeaf,
      });
    } else if (def.required) {
      throw new Error(`missing_required_bot_token:${def.tokenEnv}`);
    }
  }
  const ears = bots.filter((b) => !b.selfDeaf).map((b) => b.role);
  if (ears.length !== 1 || ears[0] !== 'cos') {
    throw new Error(`single_ear_invariant_broken:${ears.join(',')}`);
  }
  if (bots.length < 2) {
    throw new Error('insufficient_bots:need_cos_and_cto');
  }
  return { ceoUserId, bots };
}

/**
 * Hardware-ear allowlist: accept audio packets ONLY from `DISCORD_CEO_USER_ID`.
 * All bot IDs and any other human user IDs are dropped immediately at packet entry.
 */
export function isAllowedSpeakerPacket(userId, ceoUserId, knownBotIds = []) {
  const uid = String(userId ?? '').trim();
  if (!SNOWFLAKE_RE.test(uid)) return false;
  const ceo = String(ceoUserId ?? '').trim();
  if (!SNOWFLAKE_RE.test(ceo)) return false;
  if (knownBotIds && knownBotIds.includes(uid)) return false;
  return uid === ceo;
}

/**
 * Floor Lock state machine:
 *   - Only 1 bot holds the speaking floor at any instant.
 *   - Immediate barge-in when CEO starts speaking (`onCeoSpeakingStart()` calls `stopPlayback()`).
 *   - `maxConsecutiveAgentTurns = 2` prevents agent-to-agent chaining without CEO input.
 */
export class FloorLock {
  constructor({
    maxConsecutiveAgentTurns = MAX_CONSECUTIVE_AGENT_TURNS,
    stopPlayback = () => {},
    nowMs = () => Date.now(),
  } = {}) {
    this.maxConsecutiveAgentTurns = maxConsecutiveAgentTurns;
    this.stopPlayback = stopPlayback;
    this.nowMs = nowMs;
    this.holder = null; // null | 'ceo' | bot role
    this.consecutiveAgentTurns = 0;
    this.lastBargeInMs = null;
    this.bargeInCount = 0;
  }

  requestAgentFloor(role) {
    const clean = String(role ?? '').trim().toLowerCase();
    if (!clean || clean === 'ceo') return { granted: false, reason: 'invalid_agent_role' };
    if (this.holder === 'ceo') return { granted: false, reason: 'ceo_speaking' };
    if (this.holder && this.holder !== clean) return { granted: false, reason: `floor_held_by:${this.holder}` };
    if (this.consecutiveAgentTurns >= this.maxConsecutiveAgentTurns) {
      return { granted: false, reason: 'max_consecutive_agent_turns' };
    }
    this.holder = clean;
    this.consecutiveAgentTurns += 1;
    return { granted: true, holder: clean, consecutiveAgentTurns: this.consecutiveAgentTurns };
  }

  releaseAgentFloor(role) {
    const clean = String(role ?? '').trim().toLowerCase();
    if (this.holder === clean) {
      this.holder = null;
      return true;
    }
    return false;
  }

  onCeoSpeakingStart() {
    const t0 = this.nowMs();
    const hadAgent = Boolean(this.holder && this.holder !== 'ceo');
    if (hadAgent) {
      this.stopPlayback(this.holder);
      this.bargeInCount += 1;
    }
    this.holder = 'ceo';
    this.consecutiveAgentTurns = 0;
    const elapsedMs = Math.max(0, this.nowMs() - t0);
    this.lastBargeInMs = hadAgent ? elapsedMs : null;
    return { bargedIn: hadAgent, elapsedMs, holder: 'ceo' };
  }

  onCeoSpeakingEnd() {
    if (this.holder === 'ceo') {
      this.holder = null;
    }
    return { holder: this.holder };
  }

  state() {
    return {
      holder: this.holder,
      consecutiveAgentTurns: this.consecutiveAgentTurns,
      bargeInCount: this.bargeInCount,
      lastBargeInMs: this.lastBargeInMs,
    };
  }
}
