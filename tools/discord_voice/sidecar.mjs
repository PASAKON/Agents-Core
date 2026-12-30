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
import { buildBotTopology, isAllowedSpeakerPacket, FloorLock } from './floor_lock.mjs';

export function handleControlMessage(
  msg,
  {
    ceoUserId,
    knownBotIds = [],
    floorLock,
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

export async function startSidecar(env = process.env) {
  const topology = buildBotTopology(env);
  const channelId = String(env.DISCORD_VOICE_CHANNEL_ID ?? '').trim();
  const textChannelId = String(env.DISCORD_TEXT_CHANNEL_ID ?? channelId).trim();
  if (!/^\d{15,22}$/.test(channelId)) {
    throw new Error('invalid_voice_channel_id: must be a 15-22 digit numeric snowflake');
  }

  const { Client, GatewayIntentBits } = await import('discord.js');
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

    client.once('ready', () => {
      if (client.user?.id) knownBotIds.push(client.user.id);
      const guild = client.guilds.cache.find((g) => g.channels.cache.has(channelId));
      if (!guild) {
        emit({ type: 'error', role: bot.role, reason: 'voice_channel_guild_not_found' });
        return;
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
        conn.receiver.speaking.on('start', (userId) => {
          handleControlMessage(
            { type: 'ceo_speaking_start', userId },
            { ceoUserId: topology.ceoUserId, knownBotIds, floorLock, emit },
          );
        });
        conn.receiver.speaking.on('end', (userId) => {
          handleControlMessage(
            { type: 'ceo_speaking_end', userId },
            { ceoUserId: topology.ceoUserId, knownBotIds, floorLock, emit },
          );
        });
      }
    });

    await client.login(token);
  }

  const sendText = async (role, text) => {
    const client = clients.get(role) ?? clients.get('cos');
    const ch = client?.channels.cache.get(textChannelId);
    if (ch && ch.isTextBased()) {
      await ch.send(text.slice(0, 1950));
    }
  };

  const playAudio = (role, audioPath) => {
    const player = players.get(role);
    if (!player || !audioPath) return { async: false };
    player.play(createAudioResource(audioPath));
    return { async: true };
  };

  emit({
    type: 'ready',
    roles: topology.bots.map((b) => b.role),
    earRole: 'cos',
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
      emit,
      sendText,
      playAudio,
      stopAll,
    });
  });

  const shutdown = () => {
    stopAll();
    for (const conn of connections.values()) conn.destroy();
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
