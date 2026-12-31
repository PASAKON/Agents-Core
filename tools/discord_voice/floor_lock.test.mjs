import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough, Transform } from 'node:stream';
import {
  MAX_CONSECUTIVE_AGENT_TURNS,
  assertValidSnowflake,
  buildBotTopology,
  computePcm16Rms,
  createCeoAudioCapture,
  createSecurityGuard,
  isAllowedSpeakerPacket,
  verifyPrivateExecutiveChannel,
  FloorLock,
} from './floor_lock.mjs';
import {
  attachCeoAudioReceiver,
  createOpusDecoderOrThrow,
  handleControlMessage,
  handleVoiceStateChange,
  joinReadyExecutiveBots,
} from './sidecar.mjs';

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

function makePcm16StereoFrame({ durationMs = 20, sampleRate = 48000, amplitude = 0, freqHz = 440 } = {}) {
  const frames = Math.round((sampleRate * durationMs) / 1000);
  const buf = Buffer.alloc(frames * 4);
  for (let i = 0; i < frames; i += 1) {
    const sample = amplitude === 0
      ? 0
      : Math.round(amplitude * Math.sin((2 * Math.PI * freqHz * i) / sampleRate));
    buf.writeInt16LE(sample, i * 4);
    buf.writeInt16LE(sample, i * 4 + 2);
  }
  return buf;
}

test('Ear createCeoAudioCapture decodes CEO speech PCM + silence into ceo_utterance WAV and drops non-CEO', () => {
  const events = [];
  const capture = createCeoAudioCapture({
    ceoUserId: CEO_ID,
    knownBotIds: [BOT_COS_ID],
    silenceMs: 120,
    minSpeechMs: 60,
    rmsThreshold: 350,
    nowMs: () => 1700000000123,
    emit: (e) => events.push(e),
  });

  const speechFrame = makePcm16StereoFrame({ durationMs: 20, amplitude: 8000 });
  const silenceFrame = makePcm16StereoFrame({ durationMs: 20, amplitude: 0 });
  assert.ok(computePcm16Rms(speechFrame) > 350);
  assert.equal(computePcm16Rms(silenceFrame), 0);

  // Non-CEO and bot frames are dropped without emitting ceo_utterance.
  assert.equal(capture.pushPcmFrame(OTHER_USER_ID, speechFrame).accepted, false);
  assert.equal(capture.pushPcmFrame(BOT_COS_ID, speechFrame).accepted, false);
  assert.equal(events.filter((e) => e.type === 'ceo_utterance').length, 0);
  assert.equal(events.filter((e) => e.type === 'packet_dropped').length, 2);

  // Feed real CEO speech PCM frames (100ms) then silence frames (140ms) to trigger EOS emit.
  for (let i = 0; i < 5; i += 1) {
    assert.equal(capture.pushPcmFrame(CEO_ID, speechFrame).accepted, true);
  }
  for (let i = 0; i < 7; i += 1) {
    capture.pushPcmFrame(CEO_ID, silenceFrame);
  }

  const utterances = events.filter((e) => e.type === 'ceo_utterance');
  assert.equal(utterances.length, 1);
  const utt = utterances[0];
  assert.equal(utt.userId, CEO_ID);
  assert.equal(utt.mimeType, 'audio/wav');
  assert.equal(utt.sampleRate, 16000);
  assert.equal(utt.channels, 1);
  assert.equal(utt.eosTsMs, 1700000000123);
  assert.ok(utt.speechMs >= 100);
  assert.ok(utt.durationMs >= 220);
  const wav = Buffer.from(utt.audioB64, 'base64');
  assert.equal(wav.subarray(0, 4).toString('ascii'), 'RIFF');
  assert.equal(wav.subarray(8, 12).toString('ascii'), 'WAVE');
  assert.ok(wav.length > 44);
  assert.equal(capture.hasActiveSpeech(), false);
});

test('Ear attachCeoAudioReceiver routes real decoded frame from receiver stream to ceo_utterance emit', async () => {
  const events = [];
  const speaking = new EventEmitter();
  const subscribed = [];
  const opusStream = new PassThrough();
  const conn = {
    receiver: {
      speaking,
      subscribe: (uid) => {
        subscribed.push(uid);
        return opusStream;
      },
    },
  };
  const speechFrame = makePcm16StereoFrame({ durationMs: 20, amplitude: 6500 });
  const silenceFrame = makePcm16StereoFrame({ durationMs: 20, amplitude: 0 });
  const capture = createCeoAudioCapture({
    ceoUserId: CEO_ID,
    knownBotIds: [BOT_COS_ID],
    silenceMs: 60,
    minSpeechMs: 40,
    rmsThreshold: 350,
    nowMs: () => 1700000000999,
    emit: (e) => events.push(e),
  });
  // Simulated Opus decoder emitting real decoded 48kHz stereo PCM16LE frames.
  const opusDecoderFactory = () =>
    new Transform({
      transform(chunk, _enc, cb) {
        if (chunk.toString('ascii') === 'OPUS_SPEECH') {
          cb(null, speechFrame);
        } else {
          cb(null, silenceFrame);
        }
      },
    });

  const handle = attachCeoAudioReceiver(conn, {
    ceoUserId: CEO_ID,
    knownBotIds: [BOT_COS_ID],
    floorLock: new FloorLock(),
    audioCapture: capture,
    opusDecoderFactory,
    emit: (e) => events.push(e),
  });

  // Non-CEO never triggers subscribe().
  speaking.emit('start', OTHER_USER_ID);
  assert.deepEqual(subscribed, []);

  // CEO speaking triggers subscribe -> decode -> ceo_utterance emit.
  speaking.emit('start', CEO_ID);
  assert.deepEqual(subscribed, [CEO_ID]);
  opusStream.write(Buffer.from('OPUS_SPEECH', 'ascii'));
  opusStream.write(Buffer.from('OPUS_SPEECH', 'ascii'));
  opusStream.write(Buffer.from('OPUS_SPEECH', 'ascii'));
  opusStream.write(Buffer.from('OPUS_SIL', 'ascii'));
  opusStream.end();
  await new Promise((resolve) => setTimeout(resolve, 30));

  const utterances = events.filter((e) => e.type === 'ceo_utterance');
  assert.equal(utterances.length, 1);
  assert.equal(utterances[0].userId, CEO_ID);
  assert.equal(utterances[0].eosTsMs, 1700000000999);
  assert.equal(Buffer.from(utterances[0].audioB64, 'base64').subarray(0, 4).toString('ascii'), 'RIFF');
  assert.equal(handle.activeCount(), 0);
});

test('Mouth streaming speak_stream_start/chunk/end/cancel and ceo_left voiceStateUpdate', () => {
  const events = [];
  const written = [];
  let cancelled = 0;
  const floorLock = new FloorLock({
    stopPlayback: () => {
      cancelled += 1;
    },
  });
  const ctx = {
    ceoUserId: CEO_ID,
    knownBotIds: [BOT_COS_ID],
    floorLock,
    emit: (e) => events.push(e),
    nowMs: () => 5000,
    startAudioStream: (role, meta) => {
      written.push({ op: 'start', role, turnId: meta.turnId });
      return { ok: true, async: true };
    },
    writeAudioChunk: (role, turnId, buf) => {
      written.push({ op: 'chunk', role, turnId, bytes: buf.length });
      return true;
    },
    endAudioStream: (role, turnId) => {
      written.push({ op: 'end', role, turnId });
      return true;
    },
    cancelAudioStream: (role, turnId) => {
      written.push({ op: 'cancel', role, turnId });
      return true;
    },
  };

  assert.equal(
    handleControlMessage({ type: 'speak_stream_start', role: 'cos', turnId: 't-1', text: 'สวัสดี' }, ctx).handled,
    true,
  );
  assert.equal(
    handleControlMessage(
      { type: 'speak_stream_chunk', role: 'cos', turnId: 't-1', chunkB64: Buffer.from('mp3chunk').toString('base64') },
      ctx,
    ).handled,
    true,
  );
  assert.equal(
    handleControlMessage({ type: 'speak_stream_end', role: 'cos', turnId: 't-1' }, ctx).handled,
    true,
  );
  assert.deepEqual(written.map((w) => w.op), ['start', 'chunk', 'end']);
  assert.equal(floorLock.state().holder, 'cos');

  // CEO barge-in cancels active playback immediately and keeps CEO on the floor.
  handleControlMessage({ type: 'ceo_speaking_start', userId: CEO_ID }, ctx);
  assert.equal(cancelled, 1);
  handleControlMessage({ type: 'speak_stream_cancel', role: 'cos', turnId: 't-1' }, ctx);
  assert.equal(floorLock.state().holder, 'ceo');
  handleControlMessage({ type: 'ceo_speaking_end', userId: CEO_ID }, ctx);
  assert.equal(floorLock.state().holder, null);

  // Direct cancel without CEO speaking releases the agent's floor.
  assert.equal(
    handleControlMessage({ type: 'speak_stream_start', role: 'cos', turnId: 't-2', text: 'ทดสอบ' }, ctx).handled,
    true,
  );
  assert.equal(floorLock.state().holder, 'cos');
  handleControlMessage({ type: 'speak_stream_cancel', role: 'cos', turnId: 't-2' }, ctx);
  assert.equal(floorLock.state().holder, null);

  // ceo_left fires only when CEO exits the executive voice channel.
  const leftEvents = [];
  assert.equal(
    handleVoiceStateChange(
      { id: OTHER_USER_ID, channelId: VOICE_CH_ID },
      { id: OTHER_USER_ID, channelId: null },
      { voiceChannelId: VOICE_CH_ID, ceoUserId: CEO_ID, emit: (e) => leftEvents.push(e) },
    ).ceoLeft,
    false,
  );
  assert.equal(
    handleVoiceStateChange(
      { id: CEO_ID, channelId: VOICE_CH_ID },
      { id: CEO_ID, channelId: null },
      { voiceChannelId: VOICE_CH_ID, ceoUserId: CEO_ID, nowMs: () => 9999, emit: (e) => leftEvents.push(e) },
    ).ceoLeft,
    true,
  );
  assert.deepEqual(leftEvents, [{ type: 'ceo_left', userId: CEO_ID, channelId: VOICE_CH_ID, tsMs: 9999 }]);
});

test('Item 1: createOpusDecoderOrThrow fails hard without codec, and decodes real Opus packet when installed', async (t) => {
  assert.throws(
    () => createOpusDecoderOrThrow({}),
    /opus_decoder_unavailable/,
  );
  assert.throws(
    () =>
      createOpusDecoderOrThrow({
        opus: {
          Decoder: class BrokenDecoder {
            constructor() {
              throw new Error("Cannot find module '@discordjs/opus'");
            }
          },
        },
      }),
    /opus_decoder_unavailable/,
  );

  let opusscriptMod;
  let prismMod;
  try {
    opusscriptMod = await import('opusscript');
    prismMod = await import('prism-media');
  } catch {
    t.skip('node_modules/opusscript not installed in offline box (run npm --prefix tools/discord_voice install --omit=dev)');
    return;
  }
  const OpusScript = opusscriptMod.default ?? opusscriptMod;
  const encoder = new OpusScript(48000, 2, OpusScript.Application.VOIP);
  const pcm = makePcm16StereoFrame({ durationMs: 20, sampleRate: 48000, amplitude: 6000 });
  const encoded = encoder.encode(pcm, 960);
  const decoder = createOpusDecoderOrThrow(prismMod.default ?? prismMod, { rate: 48000, channels: 2, frameSize: 960 });
  const decoded = await new Promise((resolve, reject) => {
    const out = [];
    decoder.on('data', (b) => out.push(b));
    decoder.on('error', reject);
    decoder.on('end', () => resolve(Buffer.concat(out)));
    decoder.write(encoded);
    decoder.end();
  });
  assert.ok(decoded.length >= 960 * 2 * 2);
});

test('Item 2 + 8: SpeakingMap 100ms end during 300ms pause keeps ONE utterance and holds CEO floor', async () => {
  const events = [];
  const speaking = new EventEmitter();
  const opusStream = new PassThrough();
  let subscriptions = 0;
  const floorLock = new FloorLock();
  const conn = {
    receiver: {
      speaking,
      subscribe: () => {
        subscriptions += 1;
        return opusStream;
      },
    },
  };
  const speechFrame = makePcm16StereoFrame({ durationMs: 20, amplitude: 6500 });
  const silenceFrame = makePcm16StereoFrame({ durationMs: 20, amplitude: 0 });
  const capture = createCeoAudioCapture({
    ceoUserId: CEO_ID,
    knownBotIds: [BOT_COS_ID],
    silenceMs: 700,
    minSpeechMs: 60,
    rmsThreshold: 350,
    nowMs: () => 1700000002000,
    emit: (e) => events.push(e),
  });
  const opusDecoderFactory = () =>
    new Transform({
      transform(chunk, _enc, cb) {
        cb(null, chunk.toString('ascii') === 'S' ? speechFrame : silenceFrame);
      },
    });

  attachCeoAudioReceiver(conn, {
    ceoUserId: CEO_ID,
    knownBotIds: [BOT_COS_ID],
    floorLock,
    audioCapture: capture,
    opusDecoderFactory,
    silenceMs: 700,
    emit: (e) => events.push(e),
    nowMs: () => 1700000002000,
  });

  // First half of sentence (100ms speech).
  speaking.emit('start', CEO_ID);
  for (let i = 0; i < 5; i += 1) opusStream.write(Buffer.from('S'));
  // SpeakingMap fires 'end' after 100ms pause; must NOT flush or release CEO floor.
  speaking.emit('end', CEO_ID);
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(events.filter((e) => e.type === 'ceo_utterance').length, 0);
  assert.equal(floorLock.state().holder, 'ceo');
  assert.equal(floorLock.requestAgentFloor('cos').granted, false);

  // 300ms mid-sentence pause (15 x 20ms silence frames) then resume speaking.
  for (let i = 0; i < 15; i += 1) opusStream.write(Buffer.from('Z'));
  speaking.emit('start', CEO_ID);
  for (let i = 0; i < 5; i += 1) opusStream.write(Buffer.from('S'));
  // End via AfterSilence (stream closes after 700ms silence).
  opusStream.end();
  await new Promise((r) => setTimeout(r, 30));

  const utterances = events.filter((e) => e.type === 'ceo_utterance');
  assert.equal(utterances.length, 1);
  assert.equal(utterances[0].eosReason, 'after_silence');
  assert.ok(utterances[0].speechMs >= 200);
  assert.equal(subscriptions, 1);
  assert.equal(events.filter((e) => e.type === 'ceo_speaking_start').length, 1);
  assert.equal(floorLock.state().holder, null);
});

test('Item 7: async sendText rejection is caught and emits send_text_error without unhandled rejection', async () => {
  const events = [];
  const unhandled = [];
  const onUnhandled = (err) => unhandled.push(err);
  process.on('unhandledRejection', onUnhandled);
  try {
    const res = handleControlMessage(
      { type: 'post_text', role: 'cos', text: 'hello' },
      {
        floorLock: new FloorLock(),
        emit: (e) => events.push(e),
        sendText: async () => {
          throw new TypeError('Missing Permissions');
        },
      },
    );
    assert.equal(res.handled, true);
    await new Promise((r) => setTimeout(r, 25));
  } finally {
    process.off('unhandledRejection', onUnhandled);
  }
  assert.equal(unhandled.length, 0);
  assert.deepEqual(
    events.filter((e) => e.type === 'send_text_error'),
    [{ type: 'send_text_error', role: 'cos', error: 'TypeError' }],
  );
});

test('Item 9: handleVoiceStateChange emits ceo_joined when CEO re-enters voice room', () => {
  const events = [];
  const res = handleVoiceStateChange(
    { id: CEO_ID, channelId: null },
    { id: CEO_ID, channelId: VOICE_CH_ID },
    { voiceChannelId: VOICE_CH_ID, ceoUserId: CEO_ID, nowMs: () => 12345, emit: (e) => events.push(e) },
  );
  assert.equal(res.ceoJoined, true);
  assert.deepEqual(events, [{ type: 'ceo_joined', userId: CEO_ID, channelId: VOICE_CH_ID, tsMs: 12345 }]);
});
