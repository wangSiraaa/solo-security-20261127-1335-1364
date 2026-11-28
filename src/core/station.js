// Station state: two isolated seats sharing one offline registration machine.
//
// Architecture (Route A, documented in README): each seat gets its OWN
// independent assistive navigation tree, projected from that seat's own values
// and logical cursor. The guide's handoff console projects only the shareable
// public steps. `activeSeat` governs (a) who the handoff console projects and
// (b) who may receive personal-field delivery through the restricted focus
// proxy. Switching restores that seat's own logical position.
//
// Isolation invariants enforced here:
//   * Public operations (edit/validate/error-jump/submit/undo) are per-seat and
//     may run CONCURRENTLY; they never read another seat's state.
//   * Personal fields are delivered only to the currently active seat, and only
//     after enterPrivate admits it through the restricted focus proxy.
//   * A draft can only be reopened by the seat that saved it (seatId match).
//
// Dependency direction: fields <- ordering <- validate <- station <- projection
// <- scan. station never imports projection/scan.

import { FIELDS, fieldById, relevantPublicFields } from './fields.js';
import { deriveOrder } from './ordering.js';
import { validateSeat } from './validate.js';

export const DRAFT_VERSION = 1;
const MAX_UNDO = 100;

const clone = (value) => JSON.parse(JSON.stringify(value));

function newScan(opts) {
  return {
    running: false,
    current: null, // { categoryId, itemId }
    skipped: [], // current pass only
    passCompleted: 0,
    used: 0,
    budget: opts.budget ?? 200,
    intervalMs: opts.intervalMs ?? 4000,
  };
}

export function createSeat(id, opts = {}) {
  return {
    id,
    label: opts.label ?? id,
    modality: opts.modality ?? 'screenreader',
    modalityLabel:
      (opts.modality ?? 'screenreader') === 'switch'
        ? '单开关分组扫描'
        : '键盘与读屏标题导航',
    values: {},
    // Logical cursor. scope is 'public' or 'private'; nodeId is a stable
    // projection node id (e.g. 'public.field.contact').
    logical: { scope: 'public', nodeId: 'public.root' },
    scan: newScan(opts),
    undo: [],
    history: [],
    showErrors: false,
    submitted: false,
    receipt: null,
    savedDraft: null,
  };
}

export function createStation(opts = {}) {
  return {
    activeSeat: opts.activeSeat ?? 'A',
    seats: {
      A: createSeat('A', { label: '甲', modality: 'screenreader', ...(opts.seatA || {}) }),
      B: createSeat('B', { label: '乙', modality: 'switch', ...(opts.seatB || {}) }),
    },
    demo: { active: false },
    clock: opts.clock ?? (() => new Date().toISOString()),
    revision: 0,
  };
}

export function getSeat(state, seatId) {
  const seat = state.seats[seatId];
  if (!seat) throw new Error(`未知席位: ${seatId}`);
  return seat;
}

export function isActive(state, seatId) {
  return state.activeSeat === seatId;
}

export function activeSeat(state) {
  return state.seats[state.activeSeat];
}

function logHistory(state, seat, label, kind = 'action') {
  seat.history.push({ label, kind, at: state.clock() });
  if (seat.history.length > 200) seat.history.shift();
}

function pushUndo(state, seat, label) {
  seat.undo.push({ label, values: clone(seat.values), logical: clone(seat.logical) });
  if (seat.undo.length > MAX_UNDO) seat.undo.shift();
  logHistory(state, seat, label, 'action');
}

// Re-project the logical cursor onto a still-meaningful node after the value
// graph (and hence conditional branches / ordering) changed. "只改公开表单的
// 条件分支，甲退回后要落到仍有意义的位置": when an anchored supplemental
// field disappears, fall back to the nearest preceding still-relevant step.
export function clampLogicalPosition(state, seatId) {
  const seat = getSeat(state, seatId);
  const relevant = relevantPublicFields(seat.values).map((f) => f.id);

  if (seat.logical.scope === 'private') {
    // A seat may hold a private cursor only while it is the active seat.
    if (!isActive(state, seatId)) {
      seat.logical = { scope: 'public', nodeId: 'public.root' };
    }
    return;
  }

  const node = seat.logical.nodeId;
  const fieldMatch = /^public\.field\.([^.]+)$/.exec(node);
  if (fieldMatch) {
    const fieldId = fieldMatch[1];
    if (!relevant.includes(fieldId)) {
      // The anchored step disappeared. Prefer its declared anchor (`after`)
      // when that anchor is still relevant (e.g. authorization -> identity,
      // materialDetail -> event); otherwise fall back to the nearest preceding
      // *rendered* step so the reader lands on a meaningful position.
      const gone = FIELDS.find((f) => f.id === fieldId);
      const anchor = gone?.after;
      let target = null;
      if (anchor && relevant.includes(anchor)) {
        target = anchor;
      } else {
        const visible = deriveOrder(seat.values);
        const idx = visible.indexOf(fieldId);
        target = idx > 0 ? visible[idx - 1] : visible[0] ?? null;
      }
      seat.logical = target
        ? { scope: 'public', nodeId: `public.field.${target}` }
        : { scope: 'public', nodeId: 'public.root' };
    }
    return;
  }

  const known = /^public\.(root|cat|errors|errorlink|receipt|history|status|action)/.test(node);
  if (!known) {
    seat.logical = { scope: 'public', nodeId: 'public.root' };
  }
}

export function setLogicalPosition(state, seatId, scope, nodeId) {
  const seat = getSeat(state, seatId);
  if (scope === 'private' && !isActive(state, seatId)) {
    return { ok: false, reason: 'seat_not_active' };
  }
  seat.logical = { scope, nodeId };
  state.revision += 1;
  return { ok: true };
}

// Public edits are allowed for ANY seat (concurrent operation), but personal
// fields are only writable while that seat is active AND inside its private
// scope (restricted focus proxy).
export function setValue(state, seatId, fieldId, value, options = {}) {
  const seat = getSeat(state, seatId);
  const field = fieldById(fieldId);
  if (!field) return { ok: false, reason: 'unknown_field' };
  if (!field.public) {
    if (!isActive(state, seatId)) return { ok: false, reason: 'seat_not_active' };
    if (seat.logical.scope !== 'private') {
      return { ok: false, reason: 'private_scope_required' };
    }
  }
  pushUndo(state, seat, options.label ?? `修改 ${field.label}`);
  seat.values[fieldId] = value;
  seat.showErrors = false;
  clampLogicalPosition(state, seatId);
  state.revision += 1;
  return { ok: true, relevantOrder: relevantPublicFields(seat.values).map((f) => f.id) };
}

export function revealErrors(state, seatId) {
  const seat = getSeat(state, seatId);
  seat.showErrors = true;
  state.revision += 1;
  const result = validateSeat(seat);
  return { ok: true, valid: result.ok, errors: result.list, byField: result.byField };
}

// Error link: jump this seat's own cursor from an error message back to the
// corresponding draft field.
export function jumpToErrorField(state, seatId, fieldId) {
  const seat = getSeat(state, seatId);
  const field = fieldById(fieldId);
  if (!field) return { ok: false, reason: 'unknown_field' };
  seat.logical = { scope: field.public ? 'public' : 'private', nodeId: `${field.public ? 'public' : 'private'}.field.${fieldId}` };
  state.revision += 1;
  return { ok: true, nodeId: seat.logical.nodeId };
}

export function submitSeat(state, seatId) {
  const seat = getSeat(state, seatId);
  const result = validateSeat(seat);
  if (!result.ok) {
    seat.showErrors = true;
    state.revision += 1;
    return { ok: false, reason: 'validation_failed', errors: result.list };
  }
  pushUndo(state, seat, '提交公开表单');
  seat.showErrors = false;
  seat.submitted = true;
  const at = state.clock();
  seat.receipt = {
    id: `${seatId}-${at}`,
    at,
    event: seat.values.event ?? '',
    label: '公开表单已确认',
  };
  state.revision += 1;
  return { ok: true, receipt: seat.receipt };
}

export function undoSeat(state, seatId) {
  const seat = getSeat(state, seatId);
  if (!seat.undo.length) return { ok: false, reason: 'nothing_to_undo' };
  const snap = seat.undo.pop();
  seat.values = clone(snap.values);
  seat.logical = clone(snap.logical);
  clampLogicalPosition(state, seatId);
  logHistory(state, seat, `撤销：${snap.label}`, 'undo');
  state.revision += 1;
  return { ok: true, restoredLabel: snap.label };
}

export function undoRecord(state, seatId) {
  return getSeat(state, seatId).history.slice();
}

export function switchActiveSeat(state, seatId) {
  getSeat(state, seatId);
  const previousSeat = state.activeSeat;
  state.activeSeat = seatId;
  // Restore THIS seat's own logical position (never the other person's).
  clampLogicalPosition(state, seatId);
  state.revision += 1;
  return { ok: true, previousSeat, activeSeat: seatId };
}

// --- restricted focus proxy ----------------------------------------------
// Personal controls are reachable only for the active seat, and only after the
// proxy explicitly admits that seat into its private scope. Entering/leaving
// clears scan state so the UI hands fresh scan opportunities to the switch.

export function enterPrivate(state, seatId) {
  if (!isActive(state, seatId)) return { ok: false, reason: 'seat_not_active' };
  const seat = getSeat(state, seatId);
  seat.logical = { scope: 'private', nodeId: 'private.field.privateCode' };
  seat.scan.current = null;
  seat.scan.skipped = [];
  logHistory(state, seat, '进入个人辅助区', 'proxy');
  state.revision += 1;
  return { ok: true, seatId };
}

export function leavePrivate(state, seatId) {
  if (!isActive(state, seatId)) return { ok: false, reason: 'seat_not_active' };
  const seat = getSeat(state, seatId);
  seat.logical = { scope: 'public', nodeId: 'public.root' };
  seat.scan.current = null;
  seat.scan.skipped = [];
  logHistory(state, seat, '离开个人辅助区', 'proxy');
  state.revision += 1;
  return { ok: true, seatId };
}

// --- public demonstration / handoff --------------------------------------

export function startDemo(state) {
  state.demo.active = true;
  state.revision += 1;
  return { ok: true };
}

export function stopDemo(state) {
  state.demo.active = false;
  state.revision += 1;
  return { ok: true };
}

// --- draft persistence (pure) ---------------------------------------------

export function serializeDraft(state, seatId) {
  const seat = getSeat(state, seatId);
  return {
    version: DRAFT_VERSION,
    seatId,
    values: clone(seat.values),
    logical: clone(seat.logical),
    savedAt: state.clock(),
  };
}

export function applyDraft(state, seatId, draft) {
  const seat = getSeat(state, seatId);
  if (!draft || draft.version !== DRAFT_VERSION) {
    return { ok: false, reason: 'bad_draft_version' };
  }
  if (draft.seatId !== seatId) {
    // The central guard: a seat can never reopen another person's draft.
    return { ok: false, reason: 'draft_seat_mismatch' };
  }
  pushUndo(state, seat, '恢复暂存草稿');
  seat.values = clone(draft.values || {});
  seat.logical = clone(draft.logical || { scope: 'public', nodeId: 'public.root' });
  seat.showErrors = false;
  clampLogicalPosition(state, seatId);
  state.revision += 1;
  return { ok: true, restoredAt: draft.savedAt };
}
