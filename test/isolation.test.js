// Cross-seat isolation tests: the central requirement that one person's input
// can never surface as another person's accessible name, value, description or
// error reminder — even when A jumps back from an error while B scans onward.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  createStation,
  setValue,
  revealErrors,
  jumpToErrorField,
  switchActiveSeat,
  enterPrivate,
  leavePrivate,
  submitSeat,
  undoSeat,
  serializeDraft,
  applyDraft,
} from '../src/core/station.js';
import {
  buildSeatProjection,
  flatten,
  readingOrder,
} from '../src/core/projection.js';
import { startScan, scanAdvance, scanSelect, skipGroup, scanStatus } from '../src/core/scan.js';

function nodesOfKind(projection, kind) {
  return [...flatten(projection.public), ...(projection.private ? flatten(projection.private) : [])]
    .filter((n) => n.kind === kind);
}

// Every accessible string a replaceable assistive client could read for a seat.
function allStrings(projection) {
  const out = [];
  for (const n of readingOrder(projection)) {
    out.push(n.name, n.value, n.description);
    for (const d of n.describedBy) out.push(d);
  }
  return out.filter((s) => typeof s === 'string' && s.length);
}

test('a value entered by A never appears in B projection (name/value/description)', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'review');
  setValue(st, 'A', 'identity', 'agent');
  setValue(st, 'A', 'authorization', 'AG-SECRET-A');
  setValue(st, 'A', 'contact', 'a-only@example.net');

  const projB = buildSeatProjection(st, 'B');
  const stringsB = allStrings(projB).join('\n');

  assert.ok(!stringsB.includes('AG-SECRET-A'), 'A authorization must not leak into B');
  assert.ok(!stringsB.includes('a-only@example.net'), 'A contact must not leak into B');
  assert.equal(
    nodesOfKind(projB, 'field').find((n) => n.fieldId === 'event').value,
    '',
    'B event stays empty despite A selection'
  );
});

test('A jumping back from an error does not alter B current scan target/value', () => {
  const st = createStation(); // A active by default
  // B builds up state in the background via direct per-seat ops.
  setValue(st, 'B', 'event', 'consult');
  const projB0 = buildSeatProjection(st, 'B');
  startScan(st, 'B', projB0);

  // Drive B forward a couple tokens.
  scanAdvance(st, 'B', buildSeatProjection(st, 'B'));
  const before = scanStatus(st, 'B', buildSeatProjection(st, 'B')).current;

  // A submits empty -> errors, then jumps from an error link back to draft.
  const res = revealErrors(st, 'A');
  assert.equal(res.ok, true);
  assert.equal(res.valid, false, 'A empty form is invalid');
  const firstErr = res.errors[0];
  assert.ok(firstErr, 'A should have validation errors');
  jumpToErrorField(st, 'A', firstErr.fieldId);

  const after = scanStatus(st, 'B', buildSeatProjection(st, 'B')).current;
  assert.deepEqual(after, before, 'B scan target unchanged by A error jump');

  const projB = buildSeatProjection(st, 'B');
  assert.ok(
    !allStrings(projB).join('\n').includes(firstErr.message),
    "A's error message must not become B's accessible description"
  );
  assert.equal(
    nodesOfKind(projB, 'field').find((n) => n.fieldId === 'event').value,
    '现场咨询',
    'B keeps its own event value'
  );
});

test('per-seat errors are derived only from that seat values', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'consult');
  setValue(st, 'A', 'identity', 'individual');
  setValue(st, 'A', 'contact', '13800000001');
  setValue(st, 'A', 'hold', true);

  const rA = revealErrors(st, 'A');
  assert.equal(rA.ok, true, 'A has a complete valid form');

  const projB = buildSeatProjection(st, 'B');
  assert.equal(nodesOfKind(projB, 'errorlink').length, 0, 'B shows no error links from A');
  assert.equal(nodesOfKind(projB, 'error').length, 0);
});

test('private field is delivered only to the active seat and only after proxy admission', () => {
  const st = createStation(); // A active
  const projB = buildSeatProjection(st, 'B');
  assert.equal(projB.private, null, 'B is inactive: no private scope');

  const projA = buildSeatProjection(st, 'A');
  assert.equal(projA.private, null, 'A active but not admitted yet');

  enterPrivate(st, 'A');
  const projA2 = buildSeatProjection(st, 'A');
  assert.ok(projA2.private, 'A admitted: private scope present');

  setValue(st, 'A', 'privateCode', 'P-A-ONLY');
  const projB2 = buildSeatProjection(st, 'B');
  assert.equal(projB2.private, null, 'B still cannot see private data');
  assert.ok(
    !allStrings(projB2).join('\n').includes('P-A-ONLY'),
    'private value never leaks to B'
  );

  // Leaving the seat active while private: next switch demotes its cursor.
  leavePrivate(st, 'A');
  assert.equal(buildSeatProjection(st, 'A').private, null);
});

test('switching active seat restores own logical position, not the other person\'s', () => {
  const st = createStation(); // A active
  setValue(st, 'A', 'event', 'review');
  setValue(st, 'A', 'identity', 'agent');
  jumpToErrorField(st, 'A', 'authorization');
  // A's logical cursor is authorization, which requires identity=agent.

  switchActiveSeat(st, 'B');
  enterPrivate(st, 'B');
  setValue(st, 'B', 'privateCode', 'P-B-ONLY');

  // Back to A: its cursor should still be authorization (still relevant).
  switchActiveSeat(st, 'A');
  assert.equal(st.seats.A.logical.nodeId, 'public.field.authorization');

  // A's value remains; B's private value remains in B only.
  assert.equal(st.seats.A.values.identity, 'agent');
  assert.equal(st.seats.B.values.privateCode, 'P-B-ONLY');
  assert.ok(!allStrings(buildSeatProjection(st, 'A')).join('\n').includes('P-B-ONLY'));
});

test('draft from A cannot be applied to B even if offered', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'review');
  const draftA = serializeDraft(st, 'A');
  assert.equal(draftA.seatId, 'A');

  assert.equal(applyDraft(st, 'B', draftA).reason, 'draft_seat_mismatch');
  assert.equal(st.seats.B.values.event, undefined);
  assert.equal(applyDraft(st, 'A', draftA).ok, true);
});
