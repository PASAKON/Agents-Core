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
import { pathToFileURL } from 'node:url';
import {
  assertValidSnowflake,
  buildBotTopology,
  createSecurityGuard,
  isAllowedSpeakerPacket,
  FloorLock,
} from './floor_lock.mjs';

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
    stopAll = () => {},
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
      sendText(role, text);
      return { handled: true, role };
    }
    case 'stop_all': {
      stopAll();
      floorLock.onCeoSpeakingEnd();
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
      client.on('voiceStateUpdate', (_oldState, newState) => {
        securityGuard.onVoiceStateUpdate(newState);
      });
      conn.receiver.speaking.on('start', (userId) => {
        handleControlMessage(
          { type: 'ceo_speaking_start', userId },
          { ceoUserId: topology.ceoUserId, knownBotIds, floorLock, securityGuard, emit },
        );
      });
      conn.receiver.speaking.on('end', (userId) => {
        handleControlMessage(
          { type: 'ceo_speaking_end', userId },
          { ceoUserId: topology.ceoUserId, knownBotIds, floorLock, securityGuard, emit },
        );
      });
    }
  }
  return { ok: true, knownBotIds: [...knownBotIds] };
}

export async function startSidecar(env = process.env) {
  const topology = buildBotTopology(env);
  const guildId = assertValidSnowflake(env.DISCORD_GUILD_ID, 'guild_id');
  const channelId = assertValidSnowflake(env.DISCORD_VOICE_CHANNEL_ID, 'voice_channel_id');
  const execTextRaw = String(env.DISCORD_EXEC_TEXT_CHANNEL_ID ?? '').trim();
  const textChannelId = execTextRaw ? assertValidSnowflake(execTextRaw, 'exec_text_channel_id') : channelId;

  const { Client, GatewayIntentBits, PermissionFlagsBits } = await import('discord.js');
  const voiceMod = await import('@discordjs/voice');
  const {
    joinVoiceChannel,
    createAudioPlayer,
    createAudioResource,
    NoSubscriberBehavior,
    AudioPlayerStatus,
  } = voiceMod;

  const players = new Map();
  const clients = new Map();
  const connections = new Map();
  const knownBotIds = [];

  const emit = (payload) => emitJsonl(process.stdout, payload);
  const floorLock = new FloorLock({
    stopPlayback: (role) => {
      const player = players.get(role);
      if (player) player.stop(true);
    },
  });

  const stopAll = () => {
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
    player.on(AudioPlayerStatus.Idle, () => {
      floorLock.releaseAgentFloor(bot.role);
    });
    player.on('error', () => {
      floorLock.releaseAgentFloor(bot.role);
    });
    clients.set(bot.role, client);
    players.set(bot.role, player);

    const waitReady = new Promise((resolve, reject) => {
      client.once('ready', () => resolve(client));
      client.once('error', reject);
    });
    readyPromises.push(Promise.all([client.login(token), waitReady]));
  }

  await Promise.all(readyPromises);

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
    const check = verifyExecTextChannel();
    if (!check.ok) return;
    const client = clients.get(role) ?? clients.get('cos');
    const guild = client?.guilds.cache.get(guildId);
    const ch = guild?.channels.cache.get(textChannelId);
    if (ch && ch.isTextBased()) {
      await ch.send(text.slice(0, 1950));
    }
  };

  const playAudio = (role, audioPath) => {
    if (securityGuard.isLocked()) return { async: false };
    const player = players.get(role);
    if (!player || !audioPath) return { async: false };
    player.play(createAudioResource(audioPath));
    return { async: true };
  };

  emit({
    type: 'ready',
    roles: topology.bots.map((b) => b.role),
    earRole: 'cos',
    guildId,
    voiceChannelId: channelId,
  });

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
      stopAll,
    });
  });

  const shutdown = () => {
    stopAll();
    destroyConnections();
    for (const client of clients.values()) client.destroy();
    rl.close();
  };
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
