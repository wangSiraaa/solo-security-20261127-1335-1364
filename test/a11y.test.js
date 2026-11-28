// Accessibility-contract tests: verify name/value/description/error semantics
// from the pure contract that both the DOM renderer and replaceable clients use.

import { test } from 'node:test';
import assert from 'assert/strict';

import {
  createStation,
  setValue,
  revealErrors,
  enterPrivate,
  switchActiveSeat,
} from '../src/core/station.js';
import { buildSeatProjection } from '../src/core/projection.js';
import {
  buildA11yProjection,
  ariaSnapshot,
  publicHandoffAria,
  toAriaAttributes,
} from '../src/core/a11y.js';

function ariaFor(state, seatId) {
  const proj = buildSeatProjection(state, seatId);
  return buildA11yProjection(state, seatId, proj);
}

test('field contract carries name, value, describedby text and required/invalid', () => {
  const st = createStation();
  enterPrivate(st, 'A');
  setValue(st, 'A', 'identity', 'agent'); // needs authorization
  revealErrors(st, 'A');

  const a = ariaFor(st, 'A');
  const auth = a.nodes.find((n) => n.kind === 'field' && n.fieldId === 'authorization');
  assert.ok(auth, 'authorization field present');
  assert.equal(auth.ariaLabel, '代理授权补充项');
  assert.equal(auth.ariaValueText, '');
  assert.equal(auth.ariaRequired, true);
  assert.equal(auth.ariaInvalid, true, 'empty required -> invalid');
  assert.ok(auth.ariaDescribedby.length >= 2, 'help + error described');
  assert.ok(
    auth.descriptionText.join(' ').includes('填写授权文书编号'),
    'help text is described'
  );
  assert.ok(
    auth.descriptionText.join(' ').includes('请填写'),
    'error message is described'
  );
});

test('error links are separate focusable nodes that target the draft field', () => {
  const st = createStation();
  revealErrors(st, 'A');
  const a = ariaFor(st, 'A');
  const links = a.nodes.filter((n) => n.kind === 'errorlink');
  assert.ok(links.length >= 1);
  const first = links[0];
  assert.equal(first.role, 'link');
  assert.ok(first.targetId.startsWith('public.field.'));
  const attrs = toAriaAttributes(first);
  assert.equal(attrs['data-target'], first.targetId);
});

test('aria attributes encode required, invalid and describedby', () => {
  const st = createStation();
  revealErrors(st, 'A');
  const a = ariaFor(st, 'A');
  const contact = a.nodes.find((n) => n.kind === 'field' && n.fieldId === 'contact');
  const attrs = toAriaAttributes(contact);
  assert.equal(attrs['aria-required'], 'true');
  assert.equal(attrs['aria-invalid'], 'true');
  assert.ok(attrs['aria-describedby'].includes('public.desc.contact.help'));
  assert.ok(attrs['aria-describedby'].includes('public.desc.contact.error'));
});

test('snapshot for B never contains A strings; B snapshot is self-consistent', () => {
  const st = createStation();
  setValue(st, 'A', 'contact', 'a-secret@example.com');
  enterPrivate(st, 'A');
  setValue(st, 'A', 'privateCode', 'A-PRIVATE');

  const snapB = ariaSnapshot(st, 'B', buildSeatProjection(st, 'B'));
  const joined = JSON.stringify(snapB);
  assert.ok(!joined.includes('a-secret@example.com'));
  assert.ok(!joined.includes('A-PRIVATE'));
  // Every B field value is B's own (empty).
  const bContact = snapB.find((n) => n.kind === 'field' && n.fieldId === 'contact');
  assert.equal(bContact.value, '');
});

test('private aria nodes exist only for active+admitted seat', () => {
  const st = createStation(); // A active
  switchActiveSeat(st, 'B');
  const snapB0 = ariaSnapshot(st, 'B', buildSeatProjection(st, 'B'));
  assert.ok(!snapB0.some((n) => n.scope === 'private'), 'B not admitted');

  enterPrivate(st, 'B');
  const snapB1 = ariaSnapshot(st, 'B', buildSeatProjection(st, 'B'));
  assert.ok(snapB1.some((n) => n.scope === 'private'));

  // A's snapshot has no private nodes while B is active.
  const snapA = ariaSnapshot(st, 'A', buildSeatProjection(st, 'A'));
  assert.ok(!snapA.some((n) => n.scope === 'private'));
});

test('public handoff aria excludes private and personal values', () => {
  const st = createStation();
  enterPrivate(st, 'A');
  setValue(st, 'A', 'privateCode', 'P-DELIVER-ONLY');
  setValue(st, 'A', 'event', 'review');
  const handoff = publicHandoffAria(st, 'A', buildSeatProjection(st, 'A'));
  const joined = JSON.stringify(handoff);
  assert.ok(!joined.includes('P-DELIVER-ONLY'));
  assert.ok(!joined.includes('个人验证码'));
  assert.ok(handoff.some((h) => h.name === '公开事项'));
});
