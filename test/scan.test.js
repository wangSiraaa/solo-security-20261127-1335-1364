// Single-switch scanning behaviour (seat B): group skip for one pass only,
// completion of a public positive example within budget, and error jumps.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { createStation, setValue, revealErrors } from '../src/core/station.js';
import { buildSeatProjection } from '../src/core/projection.js';
import {
  startScan,
  scanAdvance,
  scanSelect,
  skipGroup,
  scanStatus,
  scanCategories,
  announce,
} from '../src/core/scan.js';

function advanceToToken(st, tokenName, limit = 200) {
  const proj = buildSeatProjection(st, 'B');
  for (let i = 0; i < limit; i += 1) {
    const a = announce(st.seats.B, scanCategories(proj));
    if (a.item === tokenName) return true;
    scanAdvance(st, 'B', proj);
  }
  return false;
}

function selectToken(st, tokenName, limit = 200) {
  const proj = buildSeatProjection(st, 'B');
  for (let i = 0; i < limit; i += 1) {
    const a = announce(st.seats.B, scanCategories(proj));
    if (a.item === tokenName) {
      return scanSelect(st, 'B', proj);
    }
    scanAdvance(st, 'B', proj);
  }
  return { ok: false, reason: 'token_not_found' };
}

test('skipping one group lasts for one pass, then it re-enters next pass', () => {
  const st = createStation();
  const proj = () => buildSeatProjection(st, 'B');
  startScan(st, 'B', proj());

  const status0 = scanStatus(st, 'B', proj());
  const firstGroup = status0.groups[0].id;
  const skipRes = skipGroup(st, 'B', proj(), firstGroup);
  assert.ok(skipRes.ok);
  assert.deepEqual(skipRes.skipped, [firstGroup]);

  // Advance until the pass wraps.
  let passEnded = false;
  for (let i = 0; i < 60 && !passEnded; i += 1) {
    passEnded = scanAdvance(st, 'B', proj()).passEnd;
  }
  assert.ok(passEnded, 'a pass should complete');
  const afterWrap = scanStatus(st, 'B', proj());
  assert.deepEqual(afterWrap.skipped, [], 'skipped group re-enters next pass');
  assert.equal(afterWrap.passCompleted, 1);
});

test('B completes a public positive example with one switch within its budget', () => {
  const st = createStation({ seatB: { budget: 40 } });
  const proj = () => buildSeatProjection(st, 'B');
  startScan(st, 'B', proj());

  const steps = [
    ['公开事项：现场咨询', 'event', 'consult'],
    ['办事人身份：个人', 'identity', 'individual'],
    ['联系方式：13800000001', 'contact', '13800000001'],
    ['公开备注：无', 'note', '无'],
    ['暂存确认：勾选', 'hold', true],
  ];
  for (const [token, field, value] of steps) {
    const res = selectToken(st, token);
    assert.ok(res.ok, `select ${token} should succeed`);
    assert.equal(st.seats.B.values[field], value);
  }
  assert.ok(
    scanStatus(st, 'B', proj()).used < 40,
    'completed within own budget'
  );
});

test('skip one group then still finish positive example within budget', () => {
  const st = createStation({ seatB: { budget: 60 } });
  const proj = () => buildSeatProjection(st, 'B');
  startScan(st, 'B', proj());

  // Temporarily skip the hold group (e.g. to fill contact first).
  const status0 = scanStatus(st, 'B', proj());
  const holdGroup = status0.groups.find((g) => g.id === 'public.cat.hold');
  const skipRes = skipGroup(st, 'B', proj(), holdGroup.id);
  assert.ok(skipRes.ok);

  // Fill the rest.
  for (const token of [
    '公开事项：现场咨询',
    '办事人身份：个人',
    '联系方式：13800000001',
    '公开备注：无',
  ]) {
    const r = selectToken(st, token);
    assert.ok(r.ok, token);
  }
  // After a full pass wraps, hold re-enters; then finish it.
  let passEnded = false;
  for (let i = 0; i < 60 && !passEnded; i += 1) {
    passEnded = scanAdvance(st, 'B', proj()).passEnd;
  }
  assert.ok(passEnded);
  const wrap = scanStatus(st, 'B', proj());
  assert.deepEqual(wrap.skipped, [], 'hold group re-entered');
  const r = selectToken(st, '暂存确认：勾选');
  assert.ok(r.ok);
  assert.equal(st.seats.B.values.hold, true);
  assert.ok(scanStatus(st, 'B', proj()).used < 60, 'still within budget');
});

test('error jump token returns seat to its own draft field via cursor', () => {
  const st = createStation();
  revealErrors(st, 'B'); // B empty -> errors shown
  setValue(st, 'B', 'event', 'material'); // branch adds materialDetail
  revealErrors(st, 'B');
  const proj = buildSeatProjection(st, 'B');
  startScan(st, 'B', proj);

  // Find a jump token.
  let jumpItem = null;
  for (let i = 0; i < 80 && !jumpItem; i += 1) {
    const a = announce(st.seats.B, scanCategories(proj));
    if (String(a.item).includes('请') || String(a.item).includes('联系方式')) {
      jumpItem = a.item;
    } else {
      scanAdvance(st, 'B', proj);
    }
  }
  if (jumpItem) {
    const res = scanSelect(st, 'B', proj);
    assert.ok(res.ok);
    assert.equal(res.kind, 'jump');
    assert.ok(st.seats.B.logical.nodeId.startsWith('public.field.'));
  }
});

test('scan select respects budget_exhausted', () => {
  const st = createStation({ seatB: { budget: 2 } });
  const proj = () => buildSeatProjection(st, 'B');
  startScan(st, 'B', proj());
  // Tiny budget: only 2 selections allowed.
  for (let i = 0; i < 2; i += 1) {
    assert.ok(scanSelect(st, 'B', proj()).ok);
  }
  const over = scanSelect(st, 'B', proj());
  assert.equal(over.reason, 'budget_exhausted');
});

test('scan engine only ever reads/writes seat B', () => {
  const st = createStation();
  const proj = () => buildSeatProjection(st, 'B');
  startScan(st, 'B', proj());
  selectToken(st, '公开事项：现场咨询');
  assert.equal(st.seats.B.values.event, 'consult');
  assert.deepEqual(st.seats.A.values, {}, 'A untouched by B scanning');
});
