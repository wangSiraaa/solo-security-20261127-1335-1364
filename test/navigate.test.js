// The precise hand-off question: "换人后，读屏光标回到上一层会把哪一位的草稿读出来？"
// After a person switch, moving the reader cursor up a level must read the
// CURRENT occupant's own draft material — never the previous person's.

import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  createStation,
  setValue,
  jumpToErrorField,
  switchActiveSeat,
  enterPrivate,
  leavePrivate,
} from '../src/core/station.js';
import { navigateUp, readCurrent, readAtNode } from '../src/core/navigate.js';
import { buildSeatProjection } from '../src/core/projection.js';
import { buildA11yProjection } from '../src/core/a11y.js';

test('A up-a-level reads A own draft; B never surfaces in A reading', () => {
  const st = createStation(); // A active
  setValue(st, 'A', 'event', 'review');
  setValue(st, 'A', 'contact', 'A-contact-111');
  // Put A's cursor on the contact field.
  jumpToErrorField(st, 'A', 'contact');

  // Up one level -> its category group; reading must include A's own values.
  const readUp = navigateUp(st, 'A');
  assert.equal(readUp.scope, 'public');
  assert.ok(readUp.childValues.some((c) => c.fieldId === 'contact' && c.value === 'A-contact-111'),
    'A contact draft is read from A own material');
  assert.ok(!readUp.childValues.some((c) => c.value === 'B-contact'), 'no B data');
});

test('after switch to B, up-a-level reads B draft, not A draft', () => {
  const st = createStation(); // A active
  setValue(st, 'A', 'event', 'review');
  setValue(st, 'A', 'contact', 'A-ONLY-111');
  jumpToErrorField(st, 'A', 'contact');

  switchActiveSeat(st, 'B');
  setValue(st, 'B', 'event', 'consult');
  setValue(st, 'B', 'contact', 'B-ONLY-222');
  jumpToErrorField(st, 'B', 'contact');

  // Now move B up a level. What is read must be B's material.
  const readBUp = navigateUp(st, 'B');
  const serialized = JSON.stringify(readBUp);
  assert.ok(serialized.includes('B-ONLY-222'), 'reads B own draft');
  assert.ok(!serialized.includes('A-ONLY-111'), 'does NOT read A draft');

  // Switching back to A, up-a-level reads A's draft (restored), not B's.
  switchActiveSeat(st, 'A');
  // A's cursor was restored by clamp; read current then up.
  const readA = readCurrent(st, 'A');
  const readAUp = navigateUp(st, 'A');
  const serializedA = JSON.stringify([readA, readAUp]);
  assert.ok(serializedA.includes('A-ONLY-111'), 'A reads its own restored draft');
  assert.ok(!serializedA.includes('B-ONLY-222'), 'A never reads B draft');
});

test('concurrent: A error-jump while B scans next level — B reading stays B', () => {
  const st = createStation();
  // B has a partial draft; put B one level above a field.
  setValue(st, 'B', 'event', 'material');
  jumpToErrorField(st, 'B', 'event');

  // A reveals errors and jumps back into its draft (other person's action).
  setValue(st, 'A', 'identity', 'agent');
  jumpToErrorField(st, 'A', 'authorization');

  // B up-a-level: must reflect B (event=material), not A's authorization.
  const readB = navigateUp(st, 'B');
  const s = JSON.stringify(readB);
  assert.ok(s.includes('材料补正'), 'B reads its own event choice');
  assert.ok(!s.includes('代理授权补充项'), 'B does not read A branch/field');
});

test('up-a-level inside private scope reads only that seat private draft', () => {
  const st = createStation();
  switchActiveSeat(st, 'B');
  enterPrivate(st, 'B');
  setValue(st, 'B', 'privateCode', 'B-PRIVATE-9');

  const read = navigateUp(st, 'B');
  assert.equal(read.scope, 'private');
  const s = JSON.stringify(read);
  assert.ok(s.includes('B-PRIVATE-9'), 'reads B own private code');
  assert.ok(!s.includes('A-PRIVATE'), 'no A private material');

  // A never sees B private: A's private scope is unavailable while B active.
  const projA = buildSeatProjection(st, 'A');
  assert.equal(projA.private, null);
  const ariaA = buildA11yProjection(st, 'A', projA);
  assert.ok(!JSON.stringify(ariaA).includes('B-PRIVATE-9'));
});

test('up-a-level from a category lands on the public root and reads seat own name', () => {
  const st = createStation();
  setValue(st, 'A', 'event', 'consult');
  jumpToErrorField(st, 'A', 'event');
  const up1 = navigateUp(st, 'A'); // -> category
  assert.equal(up1.role, 'group');
  const up2 = navigateUp(st, 'A'); // -> root
  assert.equal(up2.role, 'region');
  const up3 = navigateUp(st, 'A'); // already at root
  assert.equal(up3.role, 'region');
});
