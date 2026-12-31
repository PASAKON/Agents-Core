import test from 'node:test';
import assert from 'node:assert/strict';
import {
  MAX_CONSECUTIVE_AGENT_TURNS,
  assertValidSnowflake,
  buildBotTopology,
  isAllowedSpeakerPacket,
  FloorLock,
} from './floor_lock.mjs';
import { handleControlMessage } from './sidecar.mjs';

const CEO_ID = '123456789012345678';
const BOT_COS_ID = '223456789012345678';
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
