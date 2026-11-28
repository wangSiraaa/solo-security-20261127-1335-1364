// Conditional branches, derived reordering, cursor clamping on branch change,
// draft save/resume, and the public handoff projection.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  createStation,
  setValue,
  jumpToErrorField,
  undoSeat,
  serializeDraft,
  applyDraft,
  revealErrors,
  submitSeat,
  switchActiveSeat,
  startDemo,
} from '../src/core/station.js';
import { deriveOrder } from '../src/core/ordering.js';
import {
  buildSeatProjection,
  buildPublicHandoff,
  flatten,
} from '../src/core/projection.js';

test('supplemental items reorder immediately after their anchor when relevant', () => {
  const st = createStation();
  assert.deepEqual(deriveOrder(st.seats.A.values), ['event', 'identity', 'contact', 'note', 'hold']);

  setValue(st, 'A', 'identity', 'agent');
  let order = deriveOrder(st.seats.A.values);
  const iIdentity = order.indexOf('identity');
  assert.equal(order[iIdentity + 1], 'authorization', 'authorization follows identity');

  setValue(st, 'A', 'event', 'material');
  order = deriveOrder(st.seats.A.values);
  assert.equal(order[order.indexOf('event') + 1], 'materialDetail');
});

test('changing a branch back lands A on a still-meaningful position', () => {
  const st = createStation();
  setValue(st, 'A', 'identity', 'agent');
  jumpToErrorField(st, 'A', 'authorization');
  assert.equal(st.seats.A.logical.nodeId, 'public.field.authorization');

  // Switch identity to 个人 -> authorization branch disappears.
  setValue(st, 'A', 'identity', 'individual');
  assert.ok(
    !deriveOrder(st.seats.A.values).includes('authorization'),
    'authorization no longer relevant'
  );
  // Cursor must land on a relevant field (not a dead node).
  const nodeId = st.seats.A.logical.nodeId;
  const fieldId = nodeId.replace('public.field.', '');
  assert.ok(
    deriveOrder(st.seats.A.values).includes(fieldId),
    `cursor ${nodeId} lands on relevant field`
  );
  // It fell back to the nearest preceding relevant field: identity.
  assert.equal(nodeId, 'public.field.identity');
});

test('removing material branch clamps cursor to event', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'material');
  jumpToErrorField(st, 'A', 'materialDetail');
  assert.equal(st.seats.A.logical.nodeId, 'public.field.materialDetail');

  setValue(st, 'A', 'event', 'consult'); // materialDetail disappears
  assert.equal(st.seats.A.logical.nodeId, 'public.field.event');
});

test('undo record is visible and reversible', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'review', { label: '选择事项' });
  const rec = st.seats.A.history;
  assert.ok(rec.some((e) => e.label === '选择事项'));
  const u = undoSeat(st, 'A');
  assert.ok(u.ok);
  assert.equal(st.seats.A.values.event, undefined);
  assert.ok(st.seats.A.history.some((e) => e.kind === 'undo'));
});

test('draft saves after hold and resumes its own logical position', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'review');
  setValue(st, 'A', 'identity', 'agent');
  setValue(st, 'A', 'authorization', 'AG-77');
  setValue(st, 'A', 'hold', true);
  jumpToErrorField(st, 'A', 'authorization');

  const draft = serializeDraft(st, 'A');
  // Reset A to empty, then resume.
  st.seats.A.values = {};
  st.seats.A.logical = { scope: 'public', nodeId: 'public.root' };

  const r = applyDraft(st, 'A', draft);
  assert.ok(r.ok);
  assert.equal(st.seats.A.values.authorization, 'AG-77');
  assert.equal(st.seats.A.values.hold, true);
  // Logical position restored to the saved field if still relevant.
  assert.equal(st.seats.A.logical.nodeId, 'public.field.authorization');
});

test('draft restores into a changed branch and still lands meaningfully', () => {
  const st = createStation();
  setValue(st, 'A', 'identity', 'agent');
  setValue(st, 'A', 'authorization', 'AG-77');
  jumpToErrorField(st, 'A', 'authorization');
  const draft = serializeDraft(st, 'A');

  // Edit the draft's logic by resuming into a seat that now has identity=personal.
  const tampered = {
    ...draft,
    values: { ...draft.values, identity: 'individual' },
    logical: { scope: 'public', nodeId: 'public.field.authorization' },
  };
  const r = applyDraft(st, 'A', tampered);
  assert.ok(r.ok);
  // authorization was dropped from relevance; cursor clamps to identity.
  assert.equal(st.seats.A.logical.nodeId, 'public.field.identity');
});

test('public handoff projects only shareable public steps, never private', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'consult');
  startDemo(st);
  const handoff = buildPublicHandoff(st);
  assert.equal(handoff.demo, true);
  const names = handoff.steps.map((s) => s.name).join('\n');
  assert.ok(names.includes('公开事项'));
  assert.ok(!names.includes('个人验证码'), 'no private field in handoff');
  assert.ok(!names.includes('P-'), 'no private values in handoff');
});

test('submitting a valid public form yields a per-seat receipt', () => {
  const st = createStation();
  for (const [f, v] of [
    ['event', 'consult'],
    ['identity', 'individual'],
    ['contact', 'admit@example.org'],
    ['hold', true],
  ]) {
    setValue(st, 'A', f, v);
  }
  const r = submitSeat(st, 'A');
  assert.ok(r.ok);
  assert.equal(r.receipt.label, '公开表单已确认');
  const proj = buildSeatProjection(st, 'A');
  assert.ok(flatten(proj.public).some((n) => n.kind === 'receipt'));

  // B receives no receipt from A.
  const projB = buildSeatProjection(st, 'B');
  assert.ok(!flatten(projB.public).some((n) => n.kind === 'receipt'));
});

test('concurrent operation: A and B can both edit public fields independently', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'review');
  setValue(st, 'B', 'event', 'consult');
  setValue(st, 'A', 'contact', '13800000001');
  setValue(st, 'B', 'contact', '13800000002');
  assert.equal(st.seats.A.values.event, 'review');
  assert.equal(st.seats.B.values.event, 'consult');
  assert.equal(st.seats.A.values.contact, '13800000001');
  assert.equal(st.seats.B.values.contact, '13800000002');
});
