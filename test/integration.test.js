// End-to-end integration tests over the REAL controller + renderer, using a
// minimal DOM shim. Verifies the rendered attribute tree — the same material a
// browser accessibility tree or replaceable assistive client would expose —
// and confirms cross-seat isolation at the DOM level.

import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';

import { installDom } from './dom-shim.js';

// Install the DOM shim BEFORE importing modules that touch `document`.
const { doc, window } = installDom();
globalThis.document = doc;
globalThis.window = window;

const { Controller } = await import('../src/ui/controller.js');
const { scanStatus } = await import('../src/core/scan.js');

function scanStatusOf(c, seatId) {
  return scanStatus(c.state, seatId, c.projection(seatId));
}

function buildStationDom() {
  doc.body.replaceChildren();
  const station = doc.createElement('main');
  station.setAttribute('id', 'station');
  station.setAttribute('aria-label', '离线报名台主区');
  for (const id of ['A', 'B']) {
    const section = doc.createElement('section');
    section.setAttribute('aria-label', `席 ${id} 区域`);
    const panel = doc.createElement('div');
    panel.setAttribute('data-seat-panel', id);
    section.appendChild(panel);
    station.appendChild(section);
  }
  doc.body.appendChild(station);
  return station;
}

function panel(seatId) {
  return doc.querySelector(`[data-seat-panel="${seatId}"]`);
}

function allAttrsText(el, out = []) {
  if (el.nodeType === 1) {
    for (const [k, v] of el.attributes) out.push(`${k}=${v}`);
    if (el.textContent) out.push(el.textContent);
  }
  for (const c of el.children) allAttrsText(c, out);
  return out;
}

beforeEach(() => {
  doc.body.replaceChildren();
});

test('initial render produces two independent seat panels with accessible controls', () => {
  const root = buildStationDom();
  const c = new Controller(root);

  const pa = panel('A');
  const pb = panel('B');
  assert.ok(pa.querySelectorAll('fieldset').length >= 1, 'A has form groups');
  assert.ok(pb.querySelectorAll('fieldset').length >= 1, 'B has form groups');

  // Both seats expose the public event select with proper label.
  const selA = pa.querySelector('select[data-field="event"]');
  const selB = pb.querySelector('select[data-field="event"]');
  assert.ok(selA, 'A event select exists');
  assert.ok(selB, 'B event select exists');
  assert.equal(selA.getAttribute('aria-label'), '公开事项');
  // label element wired via for=id.
  const ctlId = selA.getAttribute('id');
  assert.ok(pa.querySelector(`label[for="${ctlId}"]`), 'label associated with select');
});

test('typing in A updates A value and never changes B value in the DOM', () => {
  const root = buildStationDom();
  const c = new Controller(root);

  const inputA = panel('A').querySelector('input[data-field="contact"]');
  inputA.value = 'A-ONLY-13800000001';
  inputA.dispatchEvent({ type: 'input', target: inputA });

  const inputB = panel('B').querySelector('input[data-field="contact"]');
  assert.equal(inputB.value, '', 'B contact control still empty');
  assert.ok(!allAttrsText(panel('B')).some((s) => s.includes('A-ONLY-13800000001')),
    'A value absent from B subtree');
  assert.equal(c.state.seats.A.values.contact, 'A-ONLY-13800000001');
  assert.equal(c.state.seats.B.values.contact, undefined);
});

test('B can complete a public form via switch scanning in the compiled DOM', () => {
  const root = buildStationDom();
  const c = new Controller(root);

  const startBtn = panel('B').querySelector('[data-action="scan-start"]');
  startBtn.dispatchEvent({ type: 'click', target: startBtn });

  const want = {
    event: 'consult',
    identity: 'individual',
    contact: '13800000001',
    note: '无',
    hold: true,
  };

  // Drive as a single-switch user: read the current highlight, select only when
  // it is a token we still need, otherwise step forward.
  for (let i = 0; i < 400; i += 1) {
    const done = Object.entries(want).every(([k, v]) => c.state.seats.B.values[k] === v);
    if (done) break;

    const st = scanStatusOf(c, 'B');
    // Parse current token id: public.field.<field>::<value>
    const cur = st.current && st.current.itemId;
    let field = null;
    let valRaw = null;
    if (cur) {
      const m = /public\.field\.([^:]+)::(.+)$/.exec(cur);
      if (m) {
        field = m[1];
        valRaw = m[2];
      }
    }
    const need = field && Object.prototype.hasOwnProperty.call(want, field)
      && c.state.seats.B.values[field] !== want[field];
    const matches = need && (String(want[field]) === valRaw);
    const selectBtn = panel('B').querySelector('[data-action="scan-select"]');
    const stepBtn = panel('B').querySelector('[data-action="scan-step"]');
    if (matches) {
      selectBtn.dispatchEvent({ type: 'click', target: selectBtn });
    } else {
      stepBtn.dispatchEvent({ type: 'click', target: stepBtn });
    }
  }

  for (const [k, v] of Object.entries(want)) {
    assert.equal(c.state.seats.B.values[k], v, `B ${k} achieved via scan`);
  }
  // A untouched.
  assert.deepEqual(c.state.seats.A.values, {});
});

test('A error jump from rendered error link returns A cursor; B subtree unaffected', () => {
  const root = buildStationDom();
  const c = new Controller(root);

  // A submits empty -> errors rendered as links.
  const submitA = panel('A').querySelector('[data-action="submit"]');
  submitA.dispatchEvent({ type: 'click', target: submitA });

  const errorsBox = panel('A').querySelector('.error-links');
  assert.ok(errorsBox, 'A error links rendered');
  const link = errorsBox.querySelector('.error-link');
  link.dispatchEvent({ type: 'click', target: link });
  assert.ok(c.state.seats.A.logical.nodeId.startsWith('public.field.'));

  // B has no error links from A.
  assert.equal(panel('B').querySelector('.error-links'), null, 'B shows no A errors');
  const bText = allAttrsText(panel('B')).join('\n');
  assert.ok(!bText.includes('请填写'), 'A error text absent from B');
});

test('private zone: only active seat exposes an entry; inactive seat shows note', () => {
  const root = buildStationDom();
  const c = new Controller(root); // A active

  assert.ok(panel('A').querySelector('[data-action="enter-private"]'), 'A can enter private');
  assert.equal(panel('B').querySelector('[data-action="enter-private"]'), null, 'B cannot enter private');
  assert.ok(panel('B').querySelector('.private-note'), 'B shows private notice');

  // Enter private on A and type a private code.
  const enter = panel('A').querySelector('[data-action="enter-private"]');
  enter.dispatchEvent({ type: 'click', target: enter });
  const codeA = panel('A').querySelector('input[data-field="privateCode"]');
  assert.ok(codeA, 'private field rendered for active A');
  codeA.value = 'A-SECRET-CODE';
  codeA.dispatchEvent({ type: 'input', target: codeA });

  // B subtree has no private input and no value.
  assert.equal(panel('B').querySelector('input[data-field="privateCode"]'), null);
  assert.ok(!allAttrsText(panel('B')).some((s) => s.includes('A-SECRET-CODE')));
});

test('switching seats moves private delivery and restores the other seat position', () => {
  const root = buildStationDom();
  const c = new Controller(root);

  // A edits a public field.
  const selA = panel('A').querySelector('select[data-field="identity"]');
  selA.value = 'agent';
  selA.dispatchEvent({ type: 'change', target: selA });
  // A jumps to authorization (branch exists now).
  c.jumpError('A', 'authorization');

  // Switch to B via rendered button.
  const switchBtn = panel('B').querySelector('[data-action="switch-seat"]');
  assert.ok(switchBtn, 'B switch button exists');
  switchBtn.dispatchEvent({ type: 'click', target: switchBtn });
  assert.equal(c.state.activeSeat, 'B');

  // Now B can enter private; A cannot.
  assert.ok(panel('B').querySelector('[data-action="enter-private"]'));
  assert.equal(panel('A').querySelector('[data-action="enter-private"]'), null);

  // Switch back to A: its cursor still points at authorization.
  const switchA = panel('A').querySelector('[data-action="switch-seat"]');
  switchA.dispatchEvent({ type: 'click', target: switchA });
  assert.equal(c.state.activeSeat, 'A');
  assert.equal(c.state.seats.A.logical.nodeId, 'public.field.authorization');
});

test('draft save/resume via rendered controls keeps seat scope', () => {
  const root = buildStationDom();
  const c = new Controller(root);

  const selA = panel('A').querySelector('select[data-field="event"]');
  selA.value = 'material';
  selA.dispatchEvent({ type: 'change', target: selA });

  const save = panel('A').querySelector('[data-action="save-draft"]');
  save.dispatchEvent({ type: 'click', target: save });
  assert.ok(window.localStorage.getItem('regstation.draft.A'));

  // Resume on B must not exist (no B draft), and B storage has no A draft.
  assert.equal(window.localStorage.getItem('regstation.draft.B'), null);
  const resumeB = panel('B').querySelector('[data-action="resume-draft"]');
  resumeB.dispatchEvent({ type: 'click', target: resumeB });
  assert.equal(c.state.seats.B.values.event, undefined, 'B cannot resume A draft');
});

test('handoff console projects only public steps and never private values', () => {
  const root = buildStationDom();
  const c = new Controller(root);

  // Put a private value on the active seat.
  c.focusSeat('A', 'private', 'private.root');
  c.editField('A', 'privateCode', 'HANDOFF-SECRET');
  c.editField('A', 'event', 'review');

  // Turn demo on via rendered button.
  const demoBtn = root.querySelector('[data-action="demo-on"]');
  assert.ok(demoBtn, 'handoff demo button rendered');
  demoBtn.dispatchEvent({ type: 'click', target: demoBtn });

  const handoff = root.querySelector('[data-handoff]');
  const text = allAttrsText(handoff).join('\n');
  assert.ok(text.includes('公开事项'), 'shareable step present');
  assert.ok(!text.includes('HANDOFF-SECRET'), 'private value absent');
  assert.ok(!text.includes('个人验证码'), 'private field absent');

  // A's own panel still shows its private field (active seat).
  assert.equal(panel('B').querySelector('input[data-field="privateCode"]'), null);
});

test('rendered "up one level" reads current occupant own draft after a seat switch', () => {
  const root = buildStationDom();
  const c = new Controller(root);

  // B has a draft; A has a different draft.
  const selA = panel('A').querySelector('select[data-field="contact"]');
  // contact is text input; set via input event.
  const inA = panel('A').querySelector('input[data-field="contact"]');
  inA.value = 'A-DRAFT-333';
  inA.dispatchEvent({ type: 'input', target: inA });

  c.jumpError('A', 'contact'); // A cursor at contact

  const inB = panel('B').querySelector('input[data-field="contact"]');
  inB.value = 'B-DRAFT-444';
  inB.dispatchEvent({ type: 'input', target: inB });
  c.jumpError('B', 'contact'); // B cursor at contact

  // Switch to B, then press "up one level" via rendered control.
  const switchB = panel('B').querySelector('[data-action="switch-seat"]');
  switchB.dispatchEvent({ type: 'click', target: switchB });
  const upB = panel('B').querySelector('[data-action="nav-up"]');
  upB.dispatchEvent({ type: 'click', target: upB });

  const liveB = panel('B').querySelector('[data-seat-live]');
  const liveText = liveB ? liveB.textContent : '';
  assert.ok(liveText.includes('B-DRAFT-444'), 'B reads its own draft up a level');
  assert.ok(!liveText.includes('A-DRAFT-333'), 'B never reads A draft');

  // Switch back to A, press up; reads A's draft.
  const switchA = panel('A').querySelector('[data-action="switch-seat"]');
  switchA.dispatchEvent({ type: 'click', target: switchA });
  const upA = panel('A').querySelector('[data-action="nav-up"]');
  upA.dispatchEvent({ type: 'click', target: upA });
  const liveA = panel('A').querySelector('[data-seat-live]');
  assert.ok(liveA.textContent.includes('A-DRAFT-333'), 'A reads its own draft');
  assert.ok(!liveA.textContent.includes('B-DRAFT-444'), 'A never reads B draft');
});

test('no innerHTML injection: typed markup stays text', () => {
  const root = buildStationDom();
  const c = new Controller(root);
  const inputA = panel('A').querySelector('input[data-field="contact"]');
  inputA.value = '<img src=x onerror=alert(1)>';
  inputA.dispatchEvent({ type: 'input', target: inputA });

  // B subtree never contains the raw markup as an element or attribute value.
  const bText = allAttrsText(panel('B')).join('\n');
  assert.ok(!bText.includes('<img'), 'markup not injected into B');

  // The rendered A error/snapshot treats it as text; there is no <img> element.
  const imgs = doc.querySelectorAll('img');
  assert.equal(imgs.length, 0);
});
