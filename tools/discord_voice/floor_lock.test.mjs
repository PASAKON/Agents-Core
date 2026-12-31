import test from 'node:test';
import assert from 'node:assert/strict';
import {
  MAX_CONSECUTIVE_AGENT_TURNS,
  assertValidSnowflake,
  buildBotTopology,
  createSecurityGuard,
  isAllowedSpeakerPacket,
  verifyPrivateExecutiveChannel,
  FloorLock,
} from './floor_lock.mjs';
import { handleControlMessage, joinReadyExecutiveBots } from './sidecar.mjs';

const GUILD_ID = '923456789012345678';
const VOICE_CH_ID = '823456789012345678';
const CEO_ID = '123456789012345678';
const BOT_COS_ID = '223456789012345678';
const BOT_CTO_ID = '223456789012345679';
const OTHER_USER_ID = '323456789012345678';

test('buildBotTopology loads 2-bot minimal demo with strictly 1 listening ear (cos)', () => {
  const topo = buildBotTopology({
    DISCORD_CEO_USER_ID: CEO_ID,
    DISCORD_COS_BOT_TOKEN: 'dummy-cos-placeholder',
    DISCORD_CTO_BOT_TOKEN: 'dummy-cto-placeholder',
  });
  assert.equal(topo.ceoUserId, CEO_ID);
  assert.deepEqual(topo.bots.map((b) => b.role), ['cos', 'cto']);
  assert.equal(topo.bots[0].selfDeaf, false);
  assert.equal(topo.bots[0].receiverEnabled, true);
  assert.equal(topo.bots[1].selfDeaf, true);
  assert.equal(topo.bots[1].receiverEnabled, false);
});

test('buildBotTopology dynamically scales to 5 bots without code change', () => {
  const topo = buildBotTopology({
    DISCORD_CEO_USER_ID: CEO_ID,
    DISCORD_COS_BOT_TOKEN: 't1',
    DISCORD_CTO_BOT_TOKEN: 't2',
    DISCORD_CMO_BOT_TOKEN: 't3',
    DISCORD_CGO_BOT_TOKEN: 't4',
    DISCORD_CFO_BOT_TOKEN: 't5',
  });
  assert.deepEqual(topo.bots.map((b) => b.role), ['cos', 'cto', 'cmo', 'cgo', 'cfo']);
  const ears = topo.bots.filter((b) => !b.selfDeaf);
  assert.deepEqual(ears.map((b) => b.role), ['cos']);
  assert.ok(topo.bots.slice(1).every((b) => b.selfDeaf && !b.receiverEnabled));
});

test('buildBotTopology rejects missing required tokens and invalid CEO snowflake', () => {
  assert.throws(() => assertValidSnowflake('not-a-snowflake', 'ceo_user_id'), /invalid_ceo_user_id/);
  assert.throws(() => buildBotTopology({
    DISCORD_CEO_USER_ID: '12345',
    DISCORD_COS_BOT_TOKEN: 't1',
    DISCORD_CTO_BOT_TOKEN: 't2',
  }), /invalid_ceo_user_id/);
  assert.throws(() => buildBotTopology({
    DISCORD_CEO_USER_ID: CEO_ID,
    DISCORD_COS_BOT_TOKEN: 't1',
  }), /missing_required_bot_token:DISCORD_CTO_BOT_TOKEN/);
});

test('isAllowedSpeakerPacket allows ONLY DISCORD_CEO_USER_ID and drops bots/others/invalid IDs', () => {
  assert.equal(isAllowedSpeakerPacket(CEO_ID, CEO_ID, [BOT_COS_ID]), true);
  assert.equal(isAllowedSpeakerPacket(BOT_COS_ID, CEO_ID, [BOT_COS_ID]), false);
  assert.equal(isAllowedSpeakerPacket(CEO_ID, CEO_ID, [CEO_ID]), false);
  assert.equal(isAllowedSpeakerPacket(OTHER_USER_ID, CEO_ID, [BOT_COS_ID]), false);
  assert.equal(isAllowedSpeakerPacket('', CEO_ID, []), false);
  assert.equal(isAllowedSpeakerPacket('abc123456789012345', CEO_ID, []), false);
});

test('FloorLock enforces single holder, barge-in <200ms, and max_consecutive_agent_turns = 2', () => {
  const stopped = [];
  let clock = 1000;
  const lock = new FloorLock({
    maxConsecutiveAgentTurns: MAX_CONSECUTIVE_AGENT_TURNS,
    stopPlayback: (role) => {
      clock += 3;
      stopped.push(role);
    },
    nowMs: () => clock,
  });

  const t1 = lock.requestAgentFloor('cos');
  assert.equal(t1.granted, true);
  assert.equal(t1.consecutiveAgentTurns, 1);

  // Concurrent bot blocked while cos holds floor.
  const denied = lock.requestAgentFloor('cto');
  assert.equal(denied.granted, false);
  assert.equal(denied.reason, 'floor_held_by:cos');

  assert.equal(lock.releaseAgentFloor('cto'), false);
  assert.equal(lock.releaseAgentFloor('cos'), true);

  const t2 = lock.requestAgentFloor('cto');
  assert.equal(t2.granted, true);
  assert.equal(t2.consecutiveAgentTurns, 2);
  assert.equal(lock.releaseAgentFloor('cto'), true);

  // 3rd consecutive agent turn refused without CEO speaking.
  const t3 = lock.requestAgentFloor('cos');
  assert.equal(t3.granted, false);
  assert.equal(t3.reason, 'max_consecutive_agent_turns');

  // Re-acquire simulation via handleControlMessage barge-in after CEO speaks.
  const barge0 = lock.onCeoSpeakingStart();
  assert.equal(barge0.bargedIn, false);
  assert.equal(lock.state().consecutiveAgentTurns, 0);
  lock.onCeoSpeakingEnd();

  const afterReset = lock.requestAgentFloor('cto');
  assert.equal(afterReset.granted, true);
  const barge1 = lock.onCeoSpeakingStart();
  assert.equal(barge1.bargedIn, true);
  assert.deepEqual(stopped, ['cto']);
  assert.ok(barge1.elapsedMs < 200);
});

test('sidecar handleControlMessage enforces packet filter and barge-in offline', () => {
  const events = [];
  const texts = [];
  const played = [];
  const stopped = [];
  const floorLock = new FloorLock({ stopPlayback: (r) => stopped.push(r) });

  const dropRes = handleControlMessage(
    { type: 'ceo_speaking_start', userId: OTHER_USER_ID },
    { ceoUserId: CEO_ID, knownBotIds: [BOT_COS_ID], floorLock, emit: (e) => events.push(e) },
  );
  assert.equal(dropRes.handled, false);
  assert.equal(events[0].type, 'packet_dropped');

  const spkRes = handleControlMessage(
    { type: 'speak', role: 'cos', audioPath: '/tmp/a.mp3', text: 'hi' },
    {
      ceoUserId: CEO_ID,
      knownBotIds: [BOT_COS_ID],
      floorLock,
      emit: (e) => events.push(e),
      playAudio: (role, audioPath) => played.push({ role, audioPath }),
    },
  );
  assert.equal(spkRes.handled, true);
  assert.deepEqual(played, [{ role: 'cos', audioPath: '/tmp/a.mp3' }]);

  const txtRes = handleControlMessage(
    { type: 'post_text', role: 'cto', text: 'summary' },
    { floorLock, sendText: (role, text) => texts.push({ role, text }) },
  );
  assert.equal(txtRes.handled, true);
  assert.deepEqual(texts, [{ role: 'cto', text: 'summary' }]);

  floorLock.requestAgentFloor('cto');
  const bi = handleControlMessage(
    { type: 'ceo_speaking_start', userId: CEO_ID },
    { ceoUserId: CEO_ID, knownBotIds: [BOT_COS_ID], floorLock, emit: (e) => events.push(e) },
  );
  assert.equal(bi.bargedIn, true);
  assert.deepEqual(stopped, ['cto']);
});

test('async AudioPlayer playback holds FloorLock against second bot and barges in mid-speech', () => {
  const stopped = [];
  const floorLock = new FloorLock({ stopPlayback: (r) => stopped.push(r) });

  const spk1 = handleControlMessage(
    { type: 'speak', role: 'cos', audioPath: '/tmp/cos.mp3', text: 'speaking live' },
    { floorLock, playAudio: () => ({ async: true }) },
  );
  assert.equal(spk1.handled, true);
  assert.equal(spk1.async, true);
  assert.equal(floorLock.state().holder, 'cos');

  // Second bot cannot talk over live async playback.
  const spk2 = handleControlMessage(
    { type: 'speak', role: 'cto', audioPath: '/tmp/cto.mp3', text: 'overlap' },
    { floorLock, playAudio: () => ({ async: true }) },
  );
  assert.equal(spk2.handled, false);
  assert.equal(spk2.reason, 'floor_held_by:cos');

  // CEO speaking mid-playback immediately stops cos player (<200ms).
  const barge = handleControlMessage(
    { type: 'ceo_speaking_start', userId: CEO_ID },
    { ceoUserId: CEO_ID, knownBotIds: [BOT_COS_ID], floorLock },
  );
  assert.equal(barge.bargedIn, true);
  assert.deepEqual(stopped, ['cos']);
  assert.equal(floorLock.state().holder, 'ceo');
});

test('Breaker 7 verifyPrivateExecutiveChannel enforces guild, @everyone deny, overwrites, and members', () => {
  const opts = { guildId: GUILD_ID, ceoUserId: CEO_ID, knownBotIds: [BOT_COS_ID, BOT_CTO_ID] };
  assert.equal(
    verifyPrivateExecutiveChannel(
      {
        guildId: GUILD_ID,
        everyoneCanView: false,
        everyoneCanConnect: false,
        memberIds: [CEO_ID, BOT_COS_ID],
        overwrites: [
          { id: GUILD_ID, allowView: false, allowConnect: false },
          { id: CEO_ID, allowView: true, allowConnect: true },
          { id: BOT_COS_ID, allowView: true, allowConnect: true },
        ],
      },
      opts,
    ).ok,
    true,
  );

  assert.equal(
    verifyPrivateExecutiveChannel({ guildId: '777777777777777777', everyoneCanView: false, everyoneCanConnect: false }, opts).reason,
    'cross_guild_mismatch',
  );
  assert.equal(
    verifyPrivateExecutiveChannel({ guildId: GUILD_ID, everyoneCanView: true, everyoneCanConnect: false }, opts).reason,
    'public_channel_refused',
  );
  assert.equal(
    verifyPrivateExecutiveChannel({ guildId: GUILD_ID, everyoneCanView: false, everyoneCanConnect: true }, opts).reason,
    'public_channel_refused',
  );
  assert.equal(
    verifyPrivateExecutiveChannel(
      {
        guildId: GUILD_ID,
        everyoneCanView: false,
        everyoneCanConnect: false,
        overwrites: [{ id: OTHER_USER_ID, allowView: true, allowConnect: false }],
      },
      opts,
    ).reason,
    'unauthorized_overwrite_refused',
  );
  assert.equal(
    verifyPrivateExecutiveChannel(
      {
        guildId: GUILD_ID,
        everyoneCanView: false,
        everyoneCanConnect: false,
        memberIds: [CEO_ID, OTHER_USER_ID],
      },
      opts,
    ).reason,
    'unauthorized_member_in_voice',
  );
});

test('Breaker 7 real-time voiceStateUpdate intruder kill-switch halts audio and blocks post_text', () => {
  let stoppedAll = 0;
  let destroyed = 0;
  const events = [];
  const sent = [];
  const floorLock = new FloorLock();
  const guard = createSecurityGuard({
    guildId: GUILD_ID,
    voiceChannelId: VOICE_CH_ID,
    ceoUserId: CEO_ID,
    knownBotIds: [BOT_COS_ID, BOT_CTO_ID],
    stopAll: () => { stoppedAll += 1; },
    destroyConnections: () => { destroyed += 1; },
    emit: (e) => events.push(e),
  });

  // CEO joining does NOT trigger lockdown.
  assert.equal(guard.onVoiceStateUpdate({ channelId: VOICE_CH_ID, id: CEO_ID }).triggered, false);
  // Intruder in a different public channel does NOT trigger lockdown.
  assert.equal(guard.onVoiceStateUpdate({ channelId: '623456789012345678', id: OTHER_USER_ID }).triggered, false);
  // Pre-send refuses public text channel.
  const pubCheck = guard.canSendText({ guildId: GUILD_ID, everyoneCanView: true });
  assert.equal(pubCheck.ok, false);
  assert.equal(pubCheck.reason, 'public_channel_refused');
  assert.equal(guard.isLocked(), true);

  // Fresh guard tested directly against real-time intruder entering executive voice room.
  const guard2 = createSecurityGuard({
    guildId: GUILD_ID,
    voiceChannelId: VOICE_CH_ID,
    ceoUserId: CEO_ID,
    knownBotIds: [BOT_COS_ID],
    stopAll: () => { stoppedAll += 1; },
    destroyConnections: () => { destroyed += 1; },
    emit: (e) => events.push(e),
  });
  const res = guard2.onVoiceStateUpdate({ channelId: VOICE_CH_ID, id: OTHER_USER_ID });
  assert.equal(res.triggered, true);
  assert.equal(guard2.isLocked(), true);
  assert.equal(stoppedAll, 2);
  assert.equal(destroyed, 2);
  assert.equal(events.at(-1).reason, 'unauthorized_member_in_exec_voice');

  const spk = handleControlMessage(
    { type: 'speak', role: 'cos', audioPath: '/tmp/a.mp3' },
    { floorLock, securityGuard: guard2, emit: (e) => events.push(e) },
  );
  assert.equal(spk.handled, false);
  assert.equal(spk.reason, 'intruder_locked');

  const txt = handleControlMessage(
    { type: 'post_text', role: 'cos', text: 'secret summary' },
    { floorLock, securityGuard: guard2, sendText: (r, t) => sent.push({ r, t }), emit: (e) => events.push(e) },
  );
  assert.equal(txt.handled, false);
  assert.equal(txt.reason, 'intruder_locked');
  assert.equal(sent.length, 0);
});

test('joinReadyExecutiveBots collects all 5 bot IDs before verifyJoin so sibling overwrites pass', () => {
  const botIds = {
    cos: BOT_COS_ID,
    cto: BOT_CTO_ID,
    cmo: '223456789012345680',
    cgo: '223456789012345681',
    cfo: '223456789012345682',
  };
  const topology = buildBotTopology({
    DISCORD_CEO_USER_ID: CEO_ID,
    DISCORD_COS_BOT_TOKEN: 't1',
    DISCORD_CTO_BOT_TOKEN: 't2',
    DISCORD_CMO_BOT_TOKEN: 't3',
    DISCORD_CGO_BOT_TOKEN: 't4',
    DISCORD_CFO_BOT_TOKEN: 't5',
  });

  const makeClient = (uid) => ({
    user: { id: uid },
    guilds: {
      cache: new Map([
        [
          GUILD_ID,
          {
            id: GUILD_ID,
            voiceAdapterCreator: {},
            channels: { cache: new Map([[VOICE_CH_ID, { id: VOICE_CH_ID }]]) },
          },
        ],
      ]),
    },
    on: () => {},
    destroy: () => {},
  });

  const clients = new Map(Object.entries(botIds).map(([role, id]) => [role, makeClient(id)]));
  const players = new Map(Object.keys(botIds).map((role) => [role, {}]));
  const connections = new Map();
  const knownBotIds = [];
  const joined = [];
  const exits = [];

  const securityGuard = createSecurityGuard({
    guildId: GUILD_ID,
    voiceChannelId: VOICE_CH_ID,
    ceoUserId: CEO_ID,
    knownBotIds,
  });

  // Channel has pre-configured allow overwrites for CEO + ALL 5 bots!
  const snapshotChannel = () => ({
    guildId: GUILD_ID,
    everyoneCanView: false,
    everyoneCanConnect: false,
    memberIds: [CEO_ID],
    overwrites: [
      { id: GUILD_ID, allowView: false, allowConnect: false },
      { id: CEO_ID, allowView: true, allowConnect: true },
      ...Object.values(botIds).map((id) => ({ id, allowView: true, allowConnect: true })),
    ],
  });

  const joinVoiceChannel = (opts) => {
    joined.push(opts);
    return {
      subscribe: () => {},
      destroy: () => {},
      receiver: { speaking: { on: () => {} } },
    };
  };

  const res = joinReadyExecutiveBots({
    topology,
    clients,
    players,
    connections,
    knownBotIds,
    guildId: GUILD_ID,
    channelId: VOICE_CH_ID,
    securityGuard,
    floorLock: new FloorLock(),
    snapshotChannel,
    joinVoiceChannel,
    emit: () => {},
    onFatalExit: (code) => exits.push(code),
  });

  assert.equal(res.ok, true);
  assert.deepEqual(exits, []);
  assert.equal(joined.length, 5);
  assert.equal(joined[0].selfDeaf, false);
  assert.ok(joined.slice(1).every((j) => j.selfDeaf === true));

  // Verify an unauthorized 6th overwrite is still rejected before ANY bot joins.
  const joinedBad = [];
  const exitsBad = [];
  const badGuard = createSecurityGuard({
    guildId: GUILD_ID,
    voiceChannelId: VOICE_CH_ID,
    ceoUserId: CEO_ID,
    knownBotIds: [],
  });
  const badRes = joinReadyExecutiveBots({
    topology,
    clients,
    players,
    connections: new Map(),
    knownBotIds: [],
    guildId: GUILD_ID,
    channelId: VOICE_CH_ID,
    securityGuard: badGuard,
    floorLock: new FloorLock(),
    snapshotChannel: () => ({
      guildId: GUILD_ID,
      everyoneCanView: false,
      everyoneCanConnect: false,
      memberIds: [],
      overwrites: [{ id: OTHER_USER_ID, allowView: true, allowConnect: true }],
    }),
    joinVoiceChannel: (o) => joinedBad.push(o),
    emit: () => {},
    onFatalExit: (code) => exitsBad.push(code),
  });
  assert.equal(badRes.ok, false);
  assert.equal(badRes.reason, 'unauthorized_overwrite_refused');
  assert.deepEqual(exitsBad, [2]);
  assert.equal(joinedBad.length, 0);
});
