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

/**
 * Breaker 7: Verify a Discord voice channel on a shared community guild is strictly isolated
 * to `DISCORD_CEO_USER_ID` + `knownBotIds`. `@everyone` MUST explicitly deny ViewChannel and Connect.
 */
export function verifyPrivateExecutiveChannel(channelSnapshot, { guildId, ceoUserId, knownBotIds = [] } = {}) {
  let expectedGuild;
  let expectedCeo;
  try {
    expectedGuild = assertValidSnowflake(guildId, 'guild_id');
    expectedCeo = assertValidSnowflake(ceoUserId, 'ceo_user_id');
  } catch (err) {
    return { ok: false, reason: String(err?.message ?? 'invalid_expected_id'), unauthorizedMembers: [] };
  }
  if (!channelSnapshot || typeof channelSnapshot !== 'object') {
    return { ok: false, reason: 'missing_channel_snapshot', unauthorizedMembers: [] };
  }
  if (String(channelSnapshot.guildId ?? '').trim() !== expectedGuild) {
    return { ok: false, reason: 'cross_guild_mismatch', unauthorizedMembers: [] };
  }
  if (channelSnapshot.everyoneCanView !== false || channelSnapshot.everyoneCanConnect !== false) {
    return { ok: false, reason: 'public_channel_refused', unauthorizedMembers: [] };
  }
  const allowed = new Set([expectedCeo, ...(knownBotIds ?? []).map((id) => String(id).trim())]);
  const overwrites = Array.isArray(channelSnapshot.overwrites) ? channelSnapshot.overwrites : [];
  const badOverwrites = overwrites
    .filter((ow) => ow && String(ow.id ?? '').trim() !== expectedGuild && (ow.allowView === true || ow.allowConnect === true))
    .map((ow) => String(ow.id).trim())
    .filter((id) => !allowed.has(id));
  if (badOverwrites.length > 0) {
    return {
      ok: false,
      reason: 'unauthorized_overwrite_refused',
      unauthorizedMembers: badOverwrites,
    };
  }
  const memberIds = Array.isArray(channelSnapshot.memberIds) ? channelSnapshot.memberIds : [];
  const unauthorizedMembers = memberIds
    .map((id) => String(id).trim())
    .filter((id) => id && !allowed.has(id));
  if (unauthorizedMembers.length > 0) {
    return {
      ok: false,
      reason: 'unauthorized_member_in_voice',
      unauthorizedMembers,
    };
  }
  return { ok: true, reason: 'ok', unauthorizedMembers: [] };
}

/**
 * Stateful Breaker 7 runtime guard combining pre-join check, pre-send text check,
 * and real-time `voiceStateUpdate` intruder kill-switch.
 */
export function createSecurityGuard({
  guildId,
  voiceChannelId,
  ceoUserId,
  knownBotIds = [],
  stopAll = () => {},
  destroyConnections = () => {},
  emit = () => {},
} = {}) {
  let locked = false;
  let lockReason = null;

  const lockDown = (reason, extra = {}) => {
    locked = true;
    lockReason = reason;
    stopAll();
    destroyConnections();
    emit({ type: 'security_lockdown', reason, ...extra });
  };

  return {
    isLocked: () => locked,
    reason: () => lockReason,
    verifyJoin(channelSnapshot) {
      if (locked) return { ok: false, reason: lockReason || 'intruder_locked' };
      const res = verifyPrivateExecutiveChannel(channelSnapshot, { guildId, ceoUserId, knownBotIds });
      if (!res.ok) {
        lockDown(res.reason, res.unauthorizedMembers.length ? { unauthorizedMembers: res.unauthorizedMembers } : {});
      }
      return res;
    },
    canSendText(channelSnapshot) {
      if (locked) return { ok: false, reason: 'intruder_locked' };
      if (!channelSnapshot || String(channelSnapshot.guildId ?? '').trim() !== String(guildId ?? '').trim()) {
        lockDown('cross_guild_mismatch');
        return { ok: false, reason: 'cross_guild_mismatch' };
      }
      if (channelSnapshot.everyoneCanView !== false) {
        lockDown('public_channel_refused');
        return { ok: false, reason: 'public_channel_refused' };
      }
      return { ok: true, reason: 'ok' };
    },
    onVoiceStateUpdate(newState) {
      if (!newState || String(newState.channelId ?? '').trim() !== String(voiceChannelId ?? '').trim()) {
        return { locked, triggered: false };
      }
      const uid = String(newState.id ?? '').trim();
      const allowed = new Set([String(ceoUserId ?? '').trim(), ...(knownBotIds ?? []).map((id) => String(id).trim())]);
      if (!uid || !allowed.has(uid)) {
        lockDown('unauthorized_member_in_exec_voice', { userId: uid });
        return { locked: true, triggered: true };
      }
      return { locked, triggered: false };
    },
  };
}

/**
 * Pure PCM16LE audio helpers for T007 Ear:
 *   - RMS energy VAD on decoded 48kHz stereo (or arbitrary rate/channels) PCM16LE buffers.
 *   - Downsample to 16kHz mono PCM16LE + 44-byte RIFF/WAVE header strictly in memory (zero disk).
 */
export function computePcm16Rms(pcmBuffer) {
  const buf = Buffer.isBuffer(pcmBuffer) ? pcmBuffer : Buffer.from(pcmBuffer ?? []);
  const sampleCount = Math.floor(buf.length / 2);
  if (sampleCount <= 0) return 0;
  let sumSq = 0;
  for (let i = 0; i < sampleCount; i += 1) {
    const sample = buf.readInt16LE(i * 2);
    sumSq += sample * sample;
  }
  return Math.sqrt(sumSq / sampleCount);
}

export function downsamplePcm16ToMono(
  pcmBuffer,
  { inputRate = 48000, inputChannels = 2, outputRate = 16000 } = {},
) {
  const buf = Buffer.isBuffer(pcmBuffer) ? pcmBuffer : Buffer.from(pcmBuffer ?? []);
  const ch = Math.max(1, Number(inputChannels) || 1);
  const frameBytes = ch * 2;
  const totalFrames = Math.floor(buf.length / frameBytes);
  if (totalFrames <= 0) return Buffer.alloc(0);

  const mono = new Int16Array(totalFrames);
  for (let f = 0; f < totalFrames; f += 1) {
    let acc = 0;
    const base = f * frameBytes;
    for (let c = 0; c < ch; c += 1) {
      acc += buf.readInt16LE(base + c * 2);
    }
    mono[f] = Math.round(acc / ch);
  }

  const ratio = inputRate / outputRate;
  if (ratio <= 1.01 && ratio >= 0.99) {
    return Buffer.from(mono.buffer, mono.byteOffset, mono.byteLength);
  }
  const outFrames = Math.max(1, Math.floor(totalFrames / ratio));
  const out = Buffer.alloc(outFrames * 2);
  for (let i = 0; i < outFrames; i += 1) {
    const srcIdx = Math.min(totalFrames - 1, Math.floor(i * ratio));
    out.writeInt16LE(mono[srcIdx], i * 2);
  }
  return out;
}

export function encodePcm16ToWav(pcmBuffer, { sampleRate = 16000, channels = 1 } = {}) {
  const data = Buffer.isBuffer(pcmBuffer) ? pcmBuffer : Buffer.from(pcmBuffer ?? []);
  const header = Buffer.alloc(44);
  const byteRate = sampleRate * channels * 2;
  const blockAlign = channels * 2;
  header.write('RIFF', 0);
  header.writeUInt32LE(36 + data.length, 4);
  header.write('WAVE', 8);
  header.write('fmt ', 12);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20); // PCM
  header.writeUInt16LE(channels, 22);
  header.writeUInt32LE(sampleRate, 24);
  header.writeUInt32LE(byteRate, 28);
  header.writeUInt16LE(blockAlign, 32);
  header.writeUInt16LE(16, 34); // bits per sample
  header.write('data', 36);
  header.writeUInt32LE(data.length, 40);
  return Buffer.concat([header, data]);
}

/**
 * CEO-only decoded PCM frame accumulator with RMS VAD and end-of-speech emit.
 * Strictly drops any non-CEO or bot user ID before touching audio bytes.
 * Keeps audio in memory only and wipes chunk buffers immediately after emit.
 */
export function createCeoAudioCapture({
  ceoUserId,
  knownBotIds = [],
  sampleRate = 48000,
  channels = 2,
  targetSampleRate = 16000,
  silenceMs = 700,
  minSpeechMs = 160,
  rmsThreshold = 350,
  maxUtteranceMs = 30000,
  nowMs = () => Date.now(),
  emit = () => {},
} = {}) {
  let chunks = [];
  let hasSpeech = false;
  let speechMs = 0;
  let trailingSilenceMs = 0;
  let totalMs = 0;
  let activeUserId = null;

  const reset = () => {
    chunks = [];
    hasSpeech = false;
    speechMs = 0;
    trailingSilenceMs = 0;
    totalMs = 0;
    activeUserId = null;
  };

  const flush = ({ userId = activeUserId, reason = 'end_of_speech', tsMs } = {}) => {
    if (!hasSpeech || speechMs < minSpeechMs || chunks.length === 0) {
      reset();
      return { emitted: false, reason: 'insufficient_speech' };
    }
    const uid = String(userId ?? ceoUserId ?? '').trim();
    if (!isAllowedSpeakerPacket(uid, ceoUserId, knownBotIds)) {
      reset();
      emit({ type: 'packet_dropped', reason: 'speaker_not_ceo' });
      return { emitted: false, reason: 'speaker_not_ceo' };
    }
    const rawPcm = Buffer.concat(chunks);
    const mono16k = downsamplePcm16ToMono(rawPcm, {
      inputRate: sampleRate,
      inputChannels: channels,
      outputRate: targetSampleRate,
    });
    const wavBuf = encodePcm16ToWav(mono16k, { sampleRate: targetSampleRate, channels: 1 });
    const eosTsMs = Number.isFinite(tsMs) ? Number(tsMs) : nowMs();
    const event = {
      type: 'ceo_utterance',
      userId: uid,
      turnId: `u-${Math.round(eosTsMs)}`,
      audioB64: wavBuf.toString('base64'),
      mimeType: 'audio/wav',
      sampleRate: targetSampleRate,
      channels: 1,
      durationMs: Math.round(totalMs),
      speechMs: Math.round(speechMs),
      eosTsMs: Math.round(eosTsMs),
      eosReason: reason,
    };
    // Wipe in-memory audio buffers immediately after creating the emit payload.
    reset();
    emit(event);
    return { emitted: true, event };
  };

  const pushPcmFrame = (userId, pcmBuffer, { tsMs } = {}) => {
    if (!isAllowedSpeakerPacket(userId, ceoUserId, knownBotIds)) {
      emit({ type: 'packet_dropped', reason: 'speaker_not_ceo' });
      return { accepted: false, emitted: false, reason: 'speaker_not_ceo' };
    }
    const buf = Buffer.isBuffer(pcmBuffer) ? pcmBuffer : Buffer.from(pcmBuffer ?? []);
    if (buf.length < channels * 2) {
      return { accepted: false, emitted: false, reason: 'empty_frame' };
    }
    const frameDurMs = (buf.length / (channels * 2) / sampleRate) * 1000;
    const rms = computePcm16Rms(buf);

    if (rms >= rmsThreshold) {
      activeUserId = String(userId).trim();
      hasSpeech = true;
      trailingSilenceMs = 0;
      speechMs += frameDurMs;
      totalMs += frameDurMs;
      chunks.push(Buffer.from(buf));
      if (totalMs >= maxUtteranceMs) {
        const res = flush({ userId: activeUserId, reason: 'max_utterance', tsMs });
        return { accepted: true, ...res };
      }
      return { accepted: true, emitted: false, rms: Math.round(rms) };
    }

    if (hasSpeech) {
      trailingSilenceMs += frameDurMs;
      totalMs += frameDurMs;
      chunks.push(Buffer.from(buf));
      if (trailingSilenceMs >= silenceMs) {
        const res = flush({ userId: activeUserId, reason: 'end_of_speech', tsMs });
        return { accepted: true, ...res };
      }
      if (totalMs >= maxUtteranceMs) {
        const res = flush({ userId: activeUserId, reason: 'max_utterance', tsMs });
        return { accepted: true, ...res };
      }
    }
    return { accepted: true, emitted: false, rms: Math.round(rms) };
  };

  return {
    pushPcmFrame,
    flush,
    reset,
    hasActiveSpeech: () => hasSpeech,
  };
}
