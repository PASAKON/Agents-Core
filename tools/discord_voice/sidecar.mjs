/**
 * Thin Node v22 Discord DAVE E2EE multi-bot voice sidecar for T007 Phase 1 (Option B-Lite).
 *
 * Offline-safe: `discord.js` and `@discordjs/voice` are lazy-imported ONLY inside `startSidecar()`,
 * so module loading, syntax checking, and unit tests run with zero `node_modules/` installed.
 *
 * Hard invariants:
 *   - Strictly 1 listening ear (`cos`, selfDeaf: false); all other bots join `selfDeaf: true`.
 *   - Audio packets accepted ONLY from `DISCORD_CEO_USER_ID` (all bot/other IDs dropped).
 *   - Immediate barge-in when CEO starts speaking (`<200ms`).
 *   - Never logs or prints Discord bot token values.
 */
import readline from 'node:readline';
import { PassThrough } from 'node:stream';
import { pathToFileURL } from 'node:url';
import {
  assertValidSnowflake,
  buildBotTopology,
  createCeoAudioCapture,
  createSecurityGuard,
  isAllowedSpeakerPacket,
  FloorLock,
} from './floor_lock.mjs';

export function createOpusDecoderOrThrow(prismMod, { rate = 48000, channels = 2, frameSize = 960 } = {}) {
  const Decoder = prismMod?.opus?.Decoder;
  if (typeof Decoder !== 'function') {
    throw new Error('opus_decoder_unavailable:prism-media_missing_decoder');
  }
  let decoder;
  try {
    decoder = new Decoder({ rate, channels, frameSize });
  } catch (err) {
    throw new Error(`opus_decoder_unavailable:${err?.message ?? err}`);
  }
  return decoder;
}

export function handleVoiceStateChange(
  oldState,
  newState,
  { voiceChannelId, ceoUserId, securityGuard = null, emit = () => {}, nowMs = () => Date.now() } = {},
) {
  if (securityGuard) {
    securityGuard.onVoiceStateUpdate(newState);
  }
  const targetCh = String(voiceChannelId ?? '').trim();
  const prevCh = String(oldState?.channelId ?? '').trim();
  const nextCh = String(newState?.channelId ?? '').trim();
  const uid = String(oldState?.id ?? newState?.id ?? '').trim();
  const ceo = String(ceoUserId ?? '').trim();
  if (targetCh && uid && uid === ceo) {
    if (prevCh === targetCh && nextCh !== targetCh) {
      emit({ type: 'ceo_left', userId: uid, channelId: targetCh, tsMs: nowMs() });
      return { ceoLeft: true, ceoJoined: false, userId: uid };
    }
    if (prevCh !== targetCh && nextCh === targetCh) {
      emit({ type: 'ceo_joined', userId: uid, channelId: targetCh, tsMs: nowMs() });
      return { ceoLeft: false, ceoJoined: true, userId: uid };
    }
  }
  return { ceoLeft: false, ceoJoined: false };
}

export function attachCeoAudioReceiver(
  conn,
  {
    ceoUserId,
    knownBotIds = [],
    floorLock,
    securityGuard = null,
    audioCapture = null,
    opusDecoderFactory = null,
    afterSilenceBehavior = null,
    silenceMs = 700,
    emit = () => {},
    nowMs = () => Date.now(),
  } = {},
) {
  const activeStreams = new Map();
  const cleanupUserStream = (uid) => {
    const entry = activeStreams.get(uid);
    if (!entry) return;
    activeStreams.delete(uid);
    try {
      entry.decoder?.destroy?.();
    } catch {
      // ignore close errors
    }
    try {
      entry.opusStream?.destroy?.();
    } catch {
      // ignore close errors
    }
  };

  const cleanupAll = () => {
    for (const uid of [...activeStreams.keys()]) {
      cleanupUserStream(uid);
    }
    audioCapture?.reset?.();
  };

  conn.receiver.speaking.on('start', (userId) => {
    const prevHolder = floorLock.state().holder;
    const uid = String(userId ?? '').trim();
    const res = handleControlMessage(
      { type: 'ceo_speaking_start', userId },
      { ceoUserId, knownBotIds, floorLock, securityGuard, emit, nowMs },
    );
    if (!res.handled) {
      return;
    }
    // Emit ceo_speaking_start to Python supervisor whenever starting a new turn or interrupting.
    if (prevHolder !== 'ceo' || res.bargedIn) {
      emit({
        type: 'ceo_speaking_start',
        userId: uid,
        bargedIn: Boolean(res.bargedIn),
        tsMs: nowMs(),
      });
    }
    if (!audioCapture || typeof conn.receiver.subscribe !== 'function') {
      return;
    }
    // Keep existing AfterSilence subscription alive across mid-sentence SpeakingMap pauses.
    if (activeStreams.has(uid) || typeof opusDecoderFactory !== 'function') {
      return;
    }
    const subscribeOpts =
      afterSilenceBehavior !== null
        ? { end: { behavior: afterSilenceBehavior, duration: silenceMs } }
        : undefined;
    const opusStream = conn.receiver.subscribe(uid, subscribeOpts);
    let decoder;
    try {
      decoder = opusDecoderFactory();
    } catch (err) {
      try {
        opusStream?.destroy?.();
      } catch {
        // ignore close errors
      }
      emit({ type: 'ear_decoder_error', error: err?.name || 'Error' });
      return;
    }
    activeStreams.set(uid, { opusStream, decoder });

    let finalized = false;
    const finalize = (reason) => {
      if (finalized) return;
      finalized = true;
      cleanupUserStream(uid);
      audioCapture.flush({ userId: uid, reason });
      floorLock.onCeoSpeakingEnd();
    };

    decoder.on('data', (pcmBuf) => {
      const pushRes = audioCapture.pushPcmFrame(uid, pcmBuf);
      if (pushRes && pushRes.emitted) {
        floorLock.onCeoSpeakingEnd();
      }
    });
    decoder.on('error', () => finalize('decoder_error'));
    opusStream.on('error', () => finalize('stream_error'));
    opusStream.on('end', () => {
      if (typeof decoder.end === 'function') {
        decoder.end();
      } else {
        finalize('after_silence');
      }
    });
    decoder.on('end', () => finalize('after_silence'));
    opusStream.pipe(decoder);
  });

  // SpeakingMap fires 'end' after 100ms without packets. Do NOT flush, destroy the stream,
  // or release the floor while AfterSilence (silenceMs) is still waiting for the sentence to finish.
  conn.receiver.speaking.on('end', (userId) => {
    if (!isAllowedSpeakerPacket(userId, ceoUserId, knownBotIds)) {
      return;
    }
    const uid = String(userId).trim();
    if (!activeStreams.has(uid) && (!audioCapture || !audioCapture.hasActiveSpeech())) {
      floorLock.onCeoSpeakingEnd();
    }
  });

  return { cleanupAll, activeCount: () => activeStreams.size };
}

export function handleControlMessage(
  msg,
  {
    ceoUserId,
    knownBotIds = [],
    floorLock,
    securityGuard = null,
    verifyExecTextChannel = null,
    emit = () => {},
    sendText = () => {},
    playAudio = () => {},
    startAudioStream = () => ({ async: false }),
    writeAudioChunk = () => false,
    endAudioStream = () => false,
    cancelAudioStream = () => false,
    stopAll = () => {},
    onShutdown = () => {},
    nowMs = () => Date.now(),
  } = {},
) {
  if (!msg || typeof msg !== 'object') {
    return { handled: false, reason: 'invalid_message' };
  }
  switch (msg.type) {
    case 'ceo_speaking_start': {
      if (!isAllowedSpeakerPacket(msg.userId, ceoUserId, knownBotIds)) {
        emit({ type: 'packet_dropped', reason: 'speaker_not_ceo' });
        return { handled: false, reason: 'speaker_not_ceo' };
      }
      const res = floorLock.onCeoSpeakingStart();
      if (res.bargedIn) {
        emit({ type: 'barge_in', elapsedMs: res.elapsedMs, holder: 'ceo' });
      }
      return { handled: true, ...res };
    }
    case 'ceo_speaking_end': {
      if (!isAllowedSpeakerPacket(msg.userId, ceoUserId, knownBotIds)) {
        return { handled: false, reason: 'speaker_not_ceo' };
      }
      const res = floorLock.onCeoSpeakingEnd();
      return { handled: true, ...res };
    }
    case 'speak': {
      if (securityGuard && securityGuard.isLocked()) {
        emit({ type: 'floor_denied', role: String(msg.role ?? ''), reason: 'intruder_locked' });
        return { handled: false, reason: 'intruder_locked' };
      }
      const role = String(msg.role ?? '').trim().toLowerCase();
      const grant = floorLock.requestAgentFloor(role);
      if (!grant.granted) {
        emit({ type: 'floor_denied', role, reason: grant.reason });
        return { handled: false, reason: grant.reason };
      }
      let asyncStarted = false;
      try {
        const playRes = playAudio(role, msg.audioPath, msg.text ?? '');
        asyncStarted = Boolean(playRes && typeof playRes === 'object' && playRes.async === true);
      } finally {
        if (!asyncStarted) {
          floorLock.releaseAgentFloor(role);
        }
      }
      emit({ type: 'spoke', role, consecutiveAgentTurns: grant.consecutiveAgentTurns, async: asyncStarted });
      return { handled: true, role, consecutiveAgentTurns: grant.consecutiveAgentTurns, async: asyncStarted };
    }
    case 'speak_stream_start': {
      if (securityGuard && securityGuard.isLocked()) {
        emit({ type: 'floor_denied', role: String(msg.role ?? ''), reason: 'intruder_locked' });
        return { handled: false, reason: 'intruder_locked' };
      }
      const role = String(msg.role ?? '').trim().toLowerCase();
      const turnId = String(msg.turnId ?? '').trim();
      const grant = floorLock.requestAgentFloor(role);
      if (!grant.granted) {
        emit({ type: 'floor_denied', role, turnId, reason: grant.reason });
        return { handled: false, reason: grant.reason };
      }
      const res = startAudioStream(role, { turnId, text: String(msg.text ?? '') });
      if (!res || res.ok === false) {
        floorLock.releaseAgentFloor(role);
        return { handled: false, reason: res?.reason ?? 'stream_start_failed' };
      }
      emit({ type: 'stream_started', role, turnId, tsMs: nowMs() });
      return { handled: true, role, turnId, async: Boolean(res.async) };
    }
    case 'speak_stream_chunk': {
      if (securityGuard && securityGuard.isLocked()) {
        return { handled: false, reason: 'intruder_locked' };
      }
      const role = String(msg.role ?? '').trim().toLowerCase();
      const turnId = String(msg.turnId ?? '').trim();
      const chunkB64 = String(msg.chunkB64 ?? '');
      if (!chunkB64) return { handled: false, reason: 'empty_chunk' };
      const buf = Buffer.from(chunkB64, 'base64');
      const ok = writeAudioChunk(role, turnId, buf);
      if (!ok) return { handled: false, reason: 'no_active_stream' };
      return { handled: true, role, turnId, bytes: buf.length };
    }
    case 'speak_stream_end': {
      const role = String(msg.role ?? '').trim().toLowerCase();
      const turnId = String(msg.turnId ?? '').trim();
      const ok = endAudioStream(role, turnId);
      if (!ok) return { handled: false, reason: 'no_active_stream' };
      emit({ type: 'stream_ended', role, turnId, tsMs: nowMs() });
      return { handled: true, role, turnId };
    }
    case 'speak_stream_cancel': {
      const role = String(msg.role ?? '').trim().toLowerCase();
      const turnId = String(msg.turnId ?? '').trim();
      const cancelled = cancelAudioStream(role, turnId);
      if (cancelled) {
        floorLock.releaseAgentFloor(role);
      }
      emit({ type: 'stream_cancelled', role, turnId, cancelled: Boolean(cancelled), tsMs: nowMs() });
      return { handled: true, role, turnId, cancelled: Boolean(cancelled) };
    }
    case 'post_text': {
      if (securityGuard && securityGuard.isLocked()) {
        emit({ type: 'security_blocked', reason: 'intruder_locked' });
        return { handled: false, reason: 'intruder_locked' };
      }
      if (typeof verifyExecTextChannel === 'function') {
        const check = verifyExecTextChannel();
        if (!check || !check.ok) {
          emit({ type: 'security_lockdown', reason: check?.reason ?? 'public_channel_refused' });
          return { handled: false, reason: check?.reason ?? 'public_channel_refused' };
        }
      }
      const role = String(msg.role ?? 'cos').trim().toLowerCase();
      const text = String(msg.text ?? '');
      if (!text) return { handled: false, reason: 'empty_text' };
      try {
        const res = sendText(role, text);
        if (res && typeof res.then === 'function') {
          res.catch((err) => {
            emit({ type: 'send_text_error', role, error: err?.name || 'Error' });
          });
        }
      } catch (err) {
        emit({ type: 'send_text_error', role, error: err?.name || 'Error' });
      }
      return { handled: true, role };
    }
    case 'stop_all': {
      stopAll();
      floorLock.onCeoSpeakingEnd();
      return { handled: true };
    }
    case 'shutdown': {
      stopAll();
      floorLock.onCeoSpeakingEnd();
      emit({ type: 'shutting_down', tsMs: nowMs() });
      onShutdown();
      return { handled: true };
    }
    default:
      return { handled: false, reason: 'unknown_type' };
  }
}

export function emitJsonl(stream, payload) {
  stream.write(`${JSON.stringify(payload)}\n`);
}

/**
 * Populate `knownBotIds` from ALL ready bot clients first, then run Breaker 7 `verifyJoin`
 * and `joinVoiceChannel` for each bot. Prevents Bot #1 (`cos`) from false-rejecting sibling
 * bot (`cto`/`cmo`/`cgo`/`cfo`) permission overwrites on a shared guild voice channel.
 */
export function joinReadyExecutiveBots({
  topology,
  clients,
  players,
  connections,
  knownBotIds,
  guildId,
  channelId,
  securityGuard,
  floorLock,
  audioCapture = null,
  opusDecoderFactory = null,
  afterSilenceBehavior = null,
  silenceMs = 700,
  snapshotChannel,
  joinVoiceChannel,
  emit,
  onFatalExit = (code) => process.exit(code),
}) {
  for (const client of clients.values()) {
    const uid = String(client?.user?.id ?? '').trim();
    if (uid && !knownBotIds.includes(uid)) {
      knownBotIds.push(uid);
    }
  }

  const abortAll = () => {
    for (const conn of connections.values()) {
      try {
        conn.destroy();
      } catch {
        // ignore close errors during lockdown
      }
    }
    connections.clear();
    for (const c of clients.values()) {
      try {
        c.destroy();
      } catch {
        // ignore destroy errors during lockdown
      }
    }
    onFatalExit(2);
  };

  let earReceiverHandle = null;
  for (const bot of topology.bots) {
    const client = clients.get(bot.role);
    const player = players.get(bot.role);
    const guild = client?.guilds?.cache?.get(guildId);
    const voiceChannel = guild?.channels?.cache?.get(channelId);
    if (!guild || !voiceChannel) {
      const check = securityGuard.verifyJoin({
        guildId: guild?.id ?? '',
        everyoneCanView: true,
        everyoneCanConnect: true,
      });
      abortAll();
      return { ok: false, reason: check.reason, failedRole: bot.role };
    }
    const joinCheck = securityGuard.verifyJoin(snapshotChannel(guild, voiceChannel));
    if (!joinCheck.ok) {
      abortAll();
      return { ok: false, reason: joinCheck.reason, failedRole: bot.role };
    }
    const conn = joinVoiceChannel({
      channelId,
      guildId: guild.id,
      adapterCreator: guild.voiceAdapterCreator,
      selfDeaf: bot.selfDeaf, // true for EVERY bot except cos
      selfMute: false,
    });
    conn.subscribe(player);
    connections.set(bot.role, conn);

    if (bot.receiverEnabled) {
      client.on('voiceStateUpdate', (oldState, newState) => {
        handleVoiceStateChange(oldState, newState, {
          voiceChannelId: channelId,
          ceoUserId: topology.ceoUserId,
          securityGuard,
          emit,
        });
      });
      earReceiverHandle = attachCeoAudioReceiver(conn, {
        ceoUserId: topology.ceoUserId,
        knownBotIds,
        floorLock,
        securityGuard,
        audioCapture,
        opusDecoderFactory,
        afterSilenceBehavior,
        silenceMs,
        emit,
      });
    }
  }
  return { ok: true, knownBotIds: [...knownBotIds], earReceiverHandle };
}

export async function startSidecar(env = process.env) {
  const topology = buildBotTopology(env);
  const guildId = assertValidSnowflake(env.DISCORD_GUILD_ID, 'guild_id');
  const channelId = assertValidSnowflake(env.DISCORD_VOICE_CHANNEL_ID, 'voice_channel_id');
  const execTextRaw = String(env.DISCORD_EXEC_TEXT_CHANNEL_ID ?? '').trim();
  const textChannelId = execTextRaw ? assertValidSnowflake(execTextRaw, 'exec_text_channel_id') : channelId;

  const { Client, Events, GatewayIntentBits, PermissionFlagsBits } = await import('discord.js');
  const voiceMod = await import('@discordjs/voice');
  const {
    joinVoiceChannel,
    createAudioPlayer,
    createAudioResource,
    NoSubscriberBehavior,
    AudioPlayerStatus,
    EndBehaviorType,
  } = voiceMod;
  // Require a working Opus decoder at startup (opusscript needs no native build).
  // Fail fast instead of crashing on the CEO's first spoken word.
  const prismMod = await import('prism-media');
  const prism = prismMod.default ?? prismMod;
  const probeDecoder = createOpusDecoderOrThrow(prism, { rate: 48000, channels: 2, frameSize: 960 });
  try {
    probeDecoder?.destroy?.();
  } catch {
    // ignore cleanup error after startup probe
  }

  const players = new Map();
  const clients = new Map();
  const connections = new Map();
  const activeStreams = new Map();
  const activeTurnMeta = new Map();
  const knownBotIds = [];

  const emit = (payload) => emitJsonl(process.stdout, payload);
  const destroyRoleStream = (role) => {
    const entry = activeStreams.get(role);
    if (!entry) return;
    activeStreams.delete(role);
    try {
      entry.stream.destroy();
    } catch {
      // ignore stream teardown errors
    }
  };

  const floorLock = new FloorLock({
    stopPlayback: (role) => {
      destroyRoleStream(role);
      activeTurnMeta.delete(role);
      const player = players.get(role);
      if (player) player.stop(true);
    },
  });

  const stopAll = () => {
    for (const role of [...activeStreams.keys()]) {
      destroyRoleStream(role);
    }
    activeTurnMeta.clear();
    for (const player of players.values()) {
      player.stop(true);
    }
  };

  const destroyConnections = () => {
    for (const conn of connections.values()) {
      try {
        conn.destroy();
      } catch {
        // ignore close errors during lockdown
      }
    }
    connections.clear();
  };

  const securityGuard = createSecurityGuard({
    guildId,
    voiceChannelId: channelId,
    ceoUserId: topology.ceoUserId,
    knownBotIds,
    stopAll,
    destroyConnections,
    emit,
  });

  const snapshotChannel = (guild, ch) => {
    const perms = ch?.permissionsFor?.(guild?.roles?.everyone);
    const memberIds = [...(ch?.members?.values?.() ?? [])].map((m) => m.id);
    const overwrites = [...(ch?.permissionOverwrites?.cache?.values?.() ?? [])].map((ow) => ({
      id: ow.id,
      allowView: Boolean(ow.allow?.has?.(PermissionFlagsBits.ViewChannel)),
      allowConnect: Boolean(ow.allow?.has?.(PermissionFlagsBits.Connect)),
    }));
    return {
      guildId: guild?.id ?? '',
      everyoneCanView: Boolean(perms?.has(PermissionFlagsBits.ViewChannel)),
      everyoneCanConnect: Boolean(perms?.has(PermissionFlagsBits.Connect)),
      memberIds,
      overwrites,
    };
  };

  const readyPromises = [];
  for (const bot of topology.bots) {
    const token = String(env[bot.tokenEnv] ?? '').trim();
    const intents = bot.receiverEnabled
      ? [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates, GatewayIntentBits.GuildMessages]
      : [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates];
    const client = new Client({ intents });
    const player = createAudioPlayer({
      behaviors: { noSubscriber: NoSubscriberBehavior.Pause },
    });
    player.on(AudioPlayerStatus.Playing, () => {
      const meta = activeTurnMeta.get(bot.role);
      if (meta && !meta.playedEmitted) {
        meta.playedEmitted = true;
        emit({ type: 'played', role: bot.role, turnId: meta.turnId, tsMs: Date.now() });
      }
    });
    player.on(AudioPlayerStatus.Idle, () => {
      const meta = activeTurnMeta.get(bot.role);
      if (meta) {
        emit({ type: 'playback_idle', role: bot.role, turnId: meta.turnId, tsMs: Date.now() });
        activeTurnMeta.delete(bot.role);
      }
      activeStreams.delete(bot.role);
      floorLock.releaseAgentFloor(bot.role);
    });
    player.on('error', () => {
      destroyRoleStream(bot.role);
      activeTurnMeta.delete(bot.role);
      floorLock.releaseAgentFloor(bot.role);
    });
    clients.set(bot.role, client);
    players.set(bot.role, player);

    const waitReady = new Promise((resolve, reject) => {
      client.once(Events.ClientReady, () => resolve(client));
      client.once('error', reject);
    });
    readyPromises.push(Promise.all([client.login(token), waitReady]));
  }

  await Promise.all(readyPromises);

  const silenceMs = Math.max(300, Math.min(2500, Number(env.DISCORD_VOICE_SILENCE_MS || 700)));
  const audioCapture = createCeoAudioCapture({
    ceoUserId: topology.ceoUserId,
    knownBotIds,
    silenceMs,
    emit,
  });
  const opusDecoderFactory = () => createOpusDecoderOrThrow(prism, { rate: 48000, channels: 2, frameSize: 960 });

  const joinRes = joinReadyExecutiveBots({
    topology,
    clients,
    players,
    connections,
    knownBotIds,
    guildId,
    channelId,
    securityGuard,
    floorLock,
    audioCapture,
    opusDecoderFactory,
    afterSilenceBehavior: EndBehaviorType?.AfterSilence ?? null,
    silenceMs,
    snapshotChannel,
    joinVoiceChannel,
    emit,
  });
  if (!joinRes.ok) {
    return;
  }

  const verifyExecTextChannel = () => {
    const cosClient = clients.get('cos');
    const guild = cosClient?.guilds.cache.get(guildId);
    const ch = guild?.channels.cache.get(textChannelId);
    return securityGuard.canSendText(snapshotChannel(guild, ch));
  };

  const sendText = async (role, text) => {
    try {
      const check = verifyExecTextChannel();
      if (!check.ok) return;
      const client = clients.get(role) ?? clients.get('cos');
      const guild = client?.guilds.cache.get(guildId);
      const ch = guild?.channels.cache.get(textChannelId);
      if (ch && ch.isTextBased()) {
        await ch.send(text.slice(0, 1950));
      }
    } catch (err) {
      emit({ type: 'send_text_error', role, error: err?.name || 'Error' });
    }
  };

  const playAudio = (role, audioPath) => {
    if (securityGuard.isLocked()) return { async: false };
    const player = players.get(role);
    if (!player || !audioPath) return { async: false };
    player.play(createAudioResource(audioPath));
    return { async: true };
  };

  const startAudioStream = (role, { turnId }) => {
    if (securityGuard.isLocked()) return { ok: false, reason: 'intruder_locked' };
    const player = players.get(role);
    if (!player) return { ok: false, reason: 'missing_player' };
    destroyRoleStream(role);
    const stream = new PassThrough();
    activeStreams.set(role, { turnId, stream, firstChunkEmitted: false });
    activeTurnMeta.set(role, { turnId, playedEmitted: false });
    player.play(createAudioResource(stream));
    return { ok: true, async: true };
  };

  const writeAudioChunk = (role, turnId, buf) => {
    const entry = activeStreams.get(role);
    if (!entry || (turnId && entry.turnId !== turnId) || entry.stream.destroyed) return false;
    entry.stream.write(buf);
    if (!entry.firstChunkEmitted && buf.length > 0) {
      entry.firstChunkEmitted = true;
      emit({ type: 'first_audio', role, turnId: entry.turnId, tsMs: Date.now() });
    }
    return true;
  };

  const endAudioStream = (role, turnId) => {
    const entry = activeStreams.get(role);
    if (!entry || (turnId && entry.turnId !== turnId) || entry.stream.destroyed) return false;
    entry.stream.end();
    return true;
  };

  const cancelAudioStream = (role, turnId) => {
    const entry = activeStreams.get(role);
    const meta = activeTurnMeta.get(role);
    const entryMatches = Boolean(entry && (!turnId || entry.turnId === turnId));
    const metaMatches = Boolean(meta && (!turnId || meta.turnId === turnId));
    if (!entryMatches && !metaMatches && turnId) {
      return false;
    }
    if (entryMatches) {
      destroyRoleStream(role);
    }
    if (metaMatches) {
      activeTurnMeta.delete(role);
    }
    const player = players.get(role);
    if (player) player.stop(true);
    return true;
  };

  emit({
    type: 'ready',
    roles: topology.bots.map((b) => b.role),
    earRole: 'cos',
    guildId,
    voiceChannelId: channelId,
  });

  let closed = false;
  const shutdown = () => {
    if (closed) return;
    closed = true;
    joinRes.earReceiverHandle?.cleanupAll?.();
    stopAll();
    destroyConnections();
    for (const client of clients.values()) client.destroy();
    rl.close();
  };

  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on('line', (line) => {
    const raw = line.trim();
    if (!raw) return;
    let msg;
    try {
      msg = JSON.parse(raw);
    } catch {
      return;
    }
    handleControlMessage(msg, {
      ceoUserId: topology.ceoUserId,
      knownBotIds,
      floorLock,
      securityGuard,
      verifyExecTextChannel,
      emit,
      sendText,
      playAudio,
      startAudioStream,
      writeAudioChunk,
      endAudioStream,
      cancelAudioStream,
      stopAll,
      onShutdown: shutdown,
    });
  });

  process.once('SIGTERM', shutdown);
  process.once('SIGINT', shutdown);
}

const isMain = process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href;
if (isMain) {
  startSidecar().catch((err) => {
    emitJsonl(process.stderr, { type: 'fatal', reason: String(err?.message ?? err) });
    process.exit(2);
  });
}
