// Controller: wires user events to the pure core.
//
// It owns the station state, a per-seat draft store (localStorage-backed, with
// a namespaced key so drafts never cross seats), the single-switch scan timer,
// and the restricted focus proxy. Rendering is delegated to ui/render.js, which
// applies the pure aria contract from core/a11y.js to real DOM nodes.
//
// The controller never puts one seat's data into another seat's view: each
// render call passes the seat id it is rendering, and the core derives every
// string from that seat only.

import {
  createStation,
  getSeat,
  switchActiveSeat,
  setValue,
  revealErrors,
  jumpToErrorField,
  submitSeat,
  undoSeat,
  enterPrivate,
  leavePrivate,
  serializeDraft,
  applyDraft,
  setLogicalPosition,
  startDemo,
  stopDemo,
} from '../core/station.js';
import { buildSeatProjection } from '../core/projection.js';
import {
  startScan,
  scanAdvance,
  scanSelect,
  skipGroup,
  scanStatus,
  groupAnnouncement,
} from '../core/scan.js';
import { buildA11yProjection, publicHandoffAria } from '../core/a11y.js';
import { navigateUp, readCurrent } from '../core/navigate.js';
import {
  renderSeatPanel,
  renderHandoff,
  announceRegion,
} from './render.js';

const DRAFT_PREFIX = 'regstation.draft.';

export class Controller {
  constructor(root, opts = {}) {
    this.root = root;
    this.clock = opts.clock ?? (() => new Date().toISOString());
    this.state = createStation({ clock: this.clock, ...(opts.station || {}) });
    this.storage = opts.storage ?? safeStorage();
    this.timers = { A: null, B: null };
    this.lastFocused = { A: 'public.root', B: 'public.root' };
    this.lastAnnouncement = { A: '', B: '' };
    this.bind();
    this.renderAll('初始化');
  }

  // ---- helpers -----------------------------------------------------------

  seat(id) {
    return getSeat(this.state, id);
  }

  projection(id) {
    return buildSeatProjection(this.state, id);
  }

  activeProjection() {
    return this.projection(this.state.activeSeat);
  }

  draftKey(seatId) {
    return `${DRAFT_PREFIX}${seatId}`;
  }

  saveDraft(seatId) {
    const draft = serializeDraft(this.state, seatId);
    this.storage.setItem(this.draftKey(seatId), JSON.stringify(draft));
    this.seat(seatId).savedDraft = draft;
    return draft;
  }

  loadDraft(seatId) {
    const raw = this.storage.getItem(this.draftKey(seatId));
    if (!raw) return null;
    try {
      return JSON.parse(raw);
    } catch {
      return null;
    }
  }

  // ---- scan timer --------------------------------------------------------

  scanTick(seatId) {
    const seat = this.seat(seatId);
    if (!seat.scan.running) return;
    const proj = this.projection(seatId);
    const res = scanAdvance(this.state, seatId, proj);
    if (res.ok) {
      this.renderSeat(seatId, '扫描推进');
    }
  }

  scheduleScan(seatId) {
    this.stopScanTimer(seatId);
    const seat = this.seat(seatId);
    if (!seat.scan.running) return;
    const timer = setInterval(
      () => this.scanTick(seatId),
      Math.max(1200, seat.scan.intervalMs)
    );
    // In Node (headless tests) don't let the timer keep the process alive.
    if (typeof timer === 'object' && timer && typeof timer.unref === 'function') {
      timer.unref();
    }
    this.timers[seatId] = timer;
  }

  stopScanTimer(seatId) {
    if (this.timers[seatId]) {
      clearInterval(this.timers[seatId]);
      this.timers[seatId] = null;
    }
  }

  // ---- focus proxy / logical position -----------------------------------

  focusSeat(seatId, scope, nodeId, why = '') {
    if (scope === 'private') {
      // Entering private scope goes through the restricted focus proxy.
      const res = enterPrivate(this.state, seatId);
      if (!res.ok) {
        announceRegion(this.root, `个人字段只送到当前本人席位（${res.reason}）。`);
        this.renderAll('私区被拒');
        return res;
      }
    } else {
      setLogicalPosition(this.state, seatId, 'public', nodeId);
    }
    this.lastFocused[seatId] = scope === 'private' ? 'private.root' : nodeId;
    this.renderSeat(seatId, why || '焦点移动');
    // Private entry/exit grants fresh scan opportunity.
    if (this.seat(seatId).scan.running) {
      const proj = this.projection(seatId);
      startScan(this.state, seatId, proj);
      this.renderSeat(seatId, '扫描重置');
    }
    return { ok: true };
  }

  leavePrivate(seatId, returnNode = 'public.root') {
    const res = leavePrivate(this.state, seatId);
    if (!res.ok) return res;
    setLogicalPosition(this.state, seatId, 'public', returnNode);
    this.lastFocused[seatId] = returnNode;
    if (this.seat(seatId).scan.running) {
      const proj = this.projection(seatId);
      startScan(this.state, seatId, proj);
    }
    this.renderSeat(seatId, '离开个人辅助区');
    return { ok: true };
  }

  // ---- public actions (either seat, concurrently) -----------------------

  editField(seatId, fieldId, value) {
    const seat = this.seat(seatId);
    if (seat.logical.scope !== 'private') {
      // Keep the public cursor on the field being edited.
      setLogicalPosition(this.state, seatId, 'public', `public.field.${fieldId}`);
    }
    const res = setValue(this.state, seatId, fieldId, value);
    if (!res.ok && res.reason === 'private_scope_required') {
      announceRegion(this.root, '个人字段需先经由个人辅助区进入。');
    }
    this.renderAll('编辑');
    return res;
  }

  jumpError(seatId, fieldId) {
    const res = jumpToErrorField(this.state, seatId, fieldId);
    if (res.ok) {
      this.lastFocused[seatId] = res.nodeId;
      this.renderAll(`从错误提示跳回 ${fieldId}`);
    }
    return res;
  }

  // "读屏光标回到上一层": move up one level in THIS seat's own tree and read
  // out the current occupant's own draft at that level.
  navigateUp(seatId) {
    const readout = navigateUp(this.state, seatId);
    if (readout) {
      this.lastFocused[seatId] = readout.nodeId;
      const msg = `上一层：${readout.name}${readout.childValues.length ? '；本席草稿：' + readout.childValues.map((c) => `${c.name}=${c.value || '空'}`).join('，') : ''}。`;
      this.lastAnnouncement[seatId] = msg;
      announceRegion(this.root, msg);
      this.renderSeat(seatId, '回到上一层');
    }
    return readout;
  }

  readCurrent(seatId) {
    return readCurrent(this.state, seatId);
  }

  validate(seatId) {
    const res = revealErrors(this.state, seatId);
    this.renderAll('检查错误');
    return res;
  }

  submit(seatId) {
    const res = submitSeat(this.state, seatId);
    this.renderAll(res.ok ? '已确认' : '提交被拦截');
    if (res.ok) announceRegion(this.root, '公开表单已确认，回执已生成。');
    else announceRegion(this.root, '还有需要修正的问题，请沿错误提示返回。');
    return res;
  }

  undo(seatId) {
    const res = undoSeat(this.state, seatId);
    this.renderAll('撤销');
    if (res.ok) announceRegion(this.root, `已撤销：${res.restoredLabel}。`);
    return res;
  }

  // ---- scan actions ------------------------------------------------------

  startScan(seatId) {
    const proj = this.projection(seatId);
    const res = startScan(this.state, seatId, proj);
    this.scheduleScan(seatId);
    this.renderAll('开始扫描');
    return res;
  }

  stopScan(seatId) {
    const seat = this.seat(seatId);
    seat.scan.running = false;
    this.stopScanTimer(seatId);
    this.renderAll('停止扫描');
  }

  scanStep(seatId) {
    const proj = this.projection(seatId);
    const res = scanAdvance(this.state, seatId, proj);
    this.renderAll('手动推进扫描');
    return res;
  }

  selectCurrent(seatId) {
    const proj = this.projection(seatId);
    const res = scanSelect(this.state, seatId, proj);
    if (res.ok) {
      this.renderAll(res.kind === 'jump' ? '扫描跳转' : '扫描选择');
    }
    return res;
  }

  skipCurrentGroup(seatId, groupId) {
    const proj = this.projection(seatId);
    const res = skipGroup(this.state, seatId, proj, groupId);
    this.renderAll('跳过一组（本轮）');
    return res;
  }

  // ---- active-seat switching & public handoff ---------------------------

  switchSeat(seatId) {
    const res = switchActiveSeat(this.state, seatId);
    if (this.seat(seatId).scan.running) {
      startScan(this.state, seatId, this.projection(seatId));
      this.scheduleScan(seatId);
    }
    this.renderAll(`切换到${this.seat(seatId).label}的席位`);
    return res;
  }

  toggleDemo(on) {
    if (on) startDemo(this.state);
    else stopDemo(this.state);
    this.renderAll(on ? '导办示范开启' : '导办示范关闭');
  }

  // ---- draft -------------------------------------------------------------

  save(seatId) {
    const draft = this.saveDraft(seatId);
    this.renderAll('暂存');
    announceRegion(this.root, '草稿已暂存，仅本人席位可恢复。');
    return draft;
  }

  resume(seatId) {
    const draft = this.loadDraft(seatId);
    if (!draft) {
      announceRegion(this.root, '此席位还没有暂存草稿。');
      return { ok: false, reason: 'no_draft' };
    }
    const res = applyDraft(this.state, seatId, draft);
    if (!res.ok) {
      // Cross-seat drafts are structurally rejected; make that explicit.
      announceRegion(this.root, `无法恢复：${res.reason}。`);
    }
    this.renderAll('恢复草稿');
    return res;
  }

  // ---- rendering ---------------------------------------------------------

  renderAll(why = '') {
    const active = this.state.activeSeat;
    for (const id of ['A', 'B']) {
      this.renderSeat(id, why);
    }
    const projection = this.projection(active);
    const handoff = this.state.demo.active
      ? publicHandoffAria(this.state, active, projection)
      : null;
    renderHandoff(this.root, {
      state: this.state,
      activeSeat: active,
      handoff,
      demo: this.state.demo.active,
    });
    this.root.dataset.revision = String(this.state.revision);
    this.root.dataset.why = why;
  }

  renderSeat(id, why = '') {
    const projection = this.projection(id);
    const aria = buildA11yProjection(this.state, id, projection);
    const scan = scanStatus(this.state, id, projection);
    const panel = this.root.querySelector(`[data-seat-panel="${id}"]`);
    if (panel) {
      renderSeatPanel(panel, {
        state: this.state,
        seat: this.seat(id),
        seatId: id,
        isActive: this.state.activeSeat === id,
        projection,
        aria,
        scan,
        groupAnnouncement: groupAnnouncement(this.state, id, projection),
        why,
        lastFocused: this.lastFocused[id],
        announcement: this.lastAnnouncement[id],
      });
    }
  }

  // ---- event binding -----------------------------------------------------

  bind() {
    this.root.addEventListener('click', (e) => this.onClick(e));
    this.root.addEventListener('input', (e) => this.onInput(e));
    this.root.addEventListener('change', (e) => this.onChange(e));
    this.root.addEventListener('keydown', (e) => this.onKeydown(e));
  }

  seatFrom(el) {
    const holder = el.closest('[data-seat-panel]');
    return holder ? holder.dataset.seatPanel : this.state.activeSeat;
  }

  onClick(e) {
    const btn = e.target.closest('[data-action]');
    if (!btn) return;
    // Handoff console buttons live outside a seat panel; always act on the
    // currently projected (active) seat.
    const seatId = this.seatFrom(btn);
    const action = btn.dataset.action;
    const fieldId = btn.dataset.field;
    const groupId = btn.dataset.group;
    const nodeId = btn.dataset.node;

    switch (action) {
      case 'switch-seat':
        this.switchSeat(btn.dataset.seatTarget || otherSeat(seatId));
        break;
      case 'demo-on':
        this.toggleDemo(true);
        break;
      case 'demo-off':
        this.toggleDemo(false);
        break;
      case 'edit-jump':
        this.editJump(seatId, fieldId);
        break;
      case 'jump-error':
        this.jumpError(seatId, fieldId);
        break;
      case 'validate':
        this.validate(seatId);
        break;
      case 'submit':
        this.submit(seatId);
        break;
      case 'undo':
        this.undo(seatId);
        break;
      case 'enter-private':
        this.focusSeat(seatId, 'private', 'private.root', '进入个人辅助区');
        break;
      case 'leave-private':
        this.leavePrivate(seatId, this.lastPublicNode(seatId));
        break;
      case 'scan-start':
        this.startScan(seatId);
        break;
      case 'scan-stop':
        this.stopScan(seatId);
        break;
      case 'scan-step':
        this.scanStep(seatId);
        break;
      case 'scan-select':
        this.selectCurrent(seatId);
        break;
      case 'scan-skip':
        this.skipCurrentGroup(seatId, groupId);
        break;
      case 'save-draft':
        this.save(seatId);
        break;
      case 'resume-draft':
        this.resume(seatId);
        break;
      case 'focus-node':
        this.focusSeat(seatId, 'public', nodeId, '标题导航');
        break;
      case 'nav-up':
        this.navigateUp(seatId);
        break;
      default:
        break;
    }
  }

  onInput(e) {
    const el = e.target.closest('[data-field]');
    if (!el) return;
    const seatId = this.seatFrom(el);
    const fieldId = el.dataset.field;
    if (el.type === 'checkbox') {
      this.editField(seatId, fieldId, el.checked);
      return;
    }
    // Update value on every keystroke; errors are only revealed on submit/jump.
    setValue(this.state, seatId, fieldId, el.value, { label: `输入 ${el.dataset.label || fieldId}` });
    this.renderSeat(seatId, '输入');
    // Keep handoff projection current.
    if (this.state.demo.active) {
      renderHandoff(this.root, {
        state: this.state,
        activeSeat: this.state.activeSeat,
        handoff: publicHandoffAria(this.state, this.state.activeSeat, this.activeProjection()),
        demo: true,
      });
    }
  }

  onChange(e) {
    const el = e.target.closest('select[data-field]');
    if (!el) return;
    const seatId = this.seatFrom(el);
    this.editField(seatId, el.dataset.field, el.value);
  }

  onKeydown(e) {
    if (e.key !== 'Enter' && e.key !== 'Space') return;
    const card = e.target.closest('[data-action-card]');
    if (!card) return;
    // Keyboard activation for seat A's heading navigation focus targets.
    const seatId = this.seatFrom(card);
    const nodeId = card.dataset.node;
    if (!nodeId) return;
    e.preventDefault();
    this.focusSeat(seatId, 'public', nodeId, '标题导航激活');
  }

  lastPublicNode(seatId) {
    const node = this.lastFocused[seatId];
    return node && node.startsWith('public.') ? node : 'public.root';
  }

  editJump(seatId, fieldId) {
    // Jump the reader cursor to a public field then focus its control.
    setLogicalPosition(this.state, seatId, 'public', `public.field.${fieldId}`);
    this.lastFocused[seatId] = `public.field.${fieldId}`;
    this.renderAll('聚焦字段');
    const input = this.root.querySelector(
      `[data-seat-panel="${seatId}"] [data-field="${fieldId}"]`
    );
    if (input) input.focus();
  }
}

function otherSeat(seatId) {
  return seatId === 'A' ? 'B' : 'A';
}

function safeStorage() {
  try {
    return window.localStorage;
  } catch {
    // Fallback in-memory store for environments without localStorage.
    const map = new Map();
    return {
      getItem: (k) => (map.has(k) ? map.get(k) : null),
      setItem: (k, v) => map.set(k, v),
      removeItem: (k) => map.delete(k),
    };
  }
}
