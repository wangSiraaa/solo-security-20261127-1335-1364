// DOM renderer.
//
// This module is a thin, auditable translation of the pure aria contract
// (core/a11y.js) into real DOM. Rules:
//   * Accessible names come from aria-label and/or a real <label for>; values
//     are written to the actual control value.
//   * aria-describedby points at REAL elements (help + error) rendered with the
//     same ids used in the contract, so a browser's accessibility tree exposes
//     the description relationship.
//   * Error messages are separate focusable buttons (links) that jump the seat's
//     own cursor back to its draft field.
//   * Each seat panel is self-contained; it only renders that seat's projection.
//
// All text is inserted via textContent / attribute APIs (no innerHTML), so the
// free-text a person types can never become markup in another view.

import { flatten } from '../core/projection.js';
import { toAriaAttributes } from '../core/a11y.js';
import { scanCategories } from '../core/scan.js';
import { fieldById } from '../core/fields.js';

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = v;
    else if (v === true) node.setAttribute(k, '');
    else if (v === false || v == null) continue;
    else node.setAttribute(k, String(v));
  }
  for (const child of children) {
    if (child == null) continue;
    node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

function applyAria(node, ariaNode) {
  const attrs = toAriaAttributes(ariaNode);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'role') continue; // role set explicitly per element type
    node.setAttribute(k, v);
  }
}

function ariaNodeBy(aria, kind, fieldId) {
  return aria.nodes.find((n) => n.kind === kind && (fieldId === undefined || n.fieldId === fieldId));
}

function otherSeatId(seatId) {
  return seatId === 'A' ? 'B' : 'A';
}

// ---- live regions --------------------------------------------------------

export function announceRegion(root, text) {
  let region = root.querySelector('[data-live-global]');
  if (!region) {
    region = el('div', { class: 'sr-live', 'data-live-global': true, 'aria-live': 'polite', 'aria-atomic': 'true' });
    root.appendChild(region);
  }
  // Toggle a trailing space so repeated identical text re-announces.
  region.textContent = (region.textContent.endsWith(text) ? text + ' ' : text);
}

// ---- seat panel ----------------------------------------------------------

export function renderSeatPanel(panel, ctx) {
  const {
    seat, seatId, isActive, projection, aria, scan, groupAnnouncement, why, lastFocused,
  } = ctx;
  panel.replaceChildren();

  panel.className = `seat-panel ${isActive ? 'is-active' : 'is-inactive'}`;
  panel.dataset.seatPanel = seatId;

  // Header ----------------------------------------------------------------
  const header = el('header', { class: 'seat-header' });
  const badge = el('span', {
    class: `seat-badge ${isActive ? 'badge-active' : 'badge-inactive'}`,
    text: isActive ? '当前辅助席（个人字段送达席）' : '非当前席（公开步骤仍可独立操作）',
  });
  const h = el('h2', { text: `席 ${seatId} · ${seat.label}` });
  const mod = el('p', { class: 'seat-modality', text: `交互方式：${seat.modalityLabel}` });
  const switchBtn = el('button', {
    type: 'button', 'data-action': 'switch-seat', 'data-seat-target': seatId,
    class: 'btn',
    text: isActive ? '已是当前席位' : `切换到${seat.label}的席位`,
    disabled: isActive,
  });
  header.append(h, badge, mod, switchBtn);

  const toolbar = el('div', { class: 'seat-toolbar' });
  for (const [action, label, klass] of [
    ['validate', '检查错误', 'btn'],
    ['submit', '确认提交', 'btn btn-primary'],
    ['undo', '撤销上一步', 'btn'],
    ['save-draft', '暂存草稿', 'btn'],
    ['resume-draft', '恢复本人草稿', 'btn'],
  ]) {
    toolbar.appendChild(el('button', { type: 'button', 'data-action': action, class: klass, text: label }));
  }
  header.appendChild(toolbar);

  panel.appendChild(header);

  // Navigation tree (screen-reader heading navigation) ---------------------
  const navTree = el('div', { class: 'nav-tree' });
  navTree.appendChild(el('p', { class: 'section-cap', text: '标题导航（读屏可逐级跳转；Enter 激活）' }));
  navTree.appendChild(el('button', {
    type: 'button', 'data-action': 'nav-up', class: 'btn btn-small',
    text: '↑ 上一层（读出本席当前草稿）',
  }));
  const navHeadings = aria.headings.filter((hn) => !String(hn.nodeId).startsWith('private.'));
  for (const hn of navHeadings) {
    const levelCls = `h-level-${Math.min(hn.level || 1, 4)}`;
    const btn = el('button', {
      type: 'button',
      'data-action': 'edit-jump',
      'data-action-card': true,
      'data-node': hn.nodeId,
      class: `nav-heading ${levelCls} ${lastFocused === hn.nodeId ? 'is-focus' : ''}`,
      text: hn.name,
    });
    // Attach the field action if this heading maps to an public field.
    const fieldMatch = /^public\.(?:field|cat)\.([^.]+)$/.exec(hn.nodeId);
    if (fieldMatch && hn.nodeId.startsWith('public.field.')) {
      btn.dataset.action = 'edit-jump';
      btn.dataset.field = fieldMatch[1];
    } else {
      btn.dataset.action = 'focus-node';
    }
    navTree.appendChild(btn);
  }
  panel.appendChild(navTree);

  // Public form -----------------------------------------------------------
  panel.appendChild(renderPublicForm(projection.public, aria, seatId, ctx));

  // Private scope (restricted focus proxy) --------------------------------
  panel.appendChild(renderPrivateZone(projection, aria, seatId, ctx));

  // Scan controls (single-switch) -----------------------------------------
  panel.appendChild(renderScanControls(scan, groupAnnouncement, projection, seatId));

  // Receipt + undo history ------------------------------------------------
  panel.appendChild(renderReceiptAndHistory(projection.public, aria));

  // Per-seat live region + status.
  const live = el('div', { class: 'sr-live', 'data-seat-live': seatId, 'aria-live': 'polite', 'aria-atomic': 'true' });
  live.textContent = ctx.announcement || '';
  panel.appendChild(live);
  const statusText = statusLine(ctx);
  const status = el('p', { class: 'seat-status', text: statusText });
  panel.appendChild(status);
  if (ctx.announcement) {
    panel.appendChild(el('p', { class: 'seat-readout', 'aria-live': 'polite', text: ctx.announcement }));
  }

  // Accessible snapshot for replaceable clients / validators.
  panel.appendChild(renderSeatA11yView({ aria, why }));
}

function statusLine(ctx) {
  const { seat, scan, isActive } = ctx;
  const parts = [];
  parts.push(isActive ? '当前辅助席' : '非当前席');
  parts.push(`逻辑位置 ${seat.logical.scope === 'private' ? '个人辅助区' : seat.logical.nodeId}`);
  if (scan.running) {
    parts.push(`扫描：${scan.current ? scan.current.groupId : '—'} · 第${scan.passCompleted}轮 · 预算 ${scan.used}/${scan.budget}`);
  }
  if (seat.showErrors) parts.push('已显示错误提示');
  if (seat.receipt) parts.push('已生成回执');
  return parts.join(' ｜ ');
}

// ---- public form ---------------------------------------------------------

function renderPublicForm(publicRoot, aria, seatId, ctx) {
  const wrap = el('div', { class: 'public-form' });
  if (!publicRoot) return wrap;
  wrap.appendChild(el('p', { class: 'section-cap', text: '公开报名表（可示范、可共享）' }));

  const seat = ctx.seat;

  // Error link group first, when present.
  const errorsGroup = publicRoot.children.find((c) => c.kind === 'errors');
  if (errorsGroup) {
    const box = el('div', { class: 'error-links' });
    box.appendChild(el('h3', { text: '需要修正的问题（沿提示跳回草稿）' }));
    for (const child of errorsGroup.children) {
      const ariaErr = ariaNodeBy(aria, 'errorlink', child.fieldId);
      const link = el('button', {
        type: 'button',
        'data-action': 'jump-error',
        'data-field': child.fieldId,
        class: 'error-link',
        text: child.name,
      });
      if (ariaErr) applyAria(link, ariaErr);
      box.appendChild(link);
    }
    wrap.appendChild(box);
  }

  for (const cat of publicRoot.children.filter((c) => c.kind === 'category')) {
    const group = el('fieldset', { class: 'cat-group' });
    group.appendChild(el('legend', { text: cat.name }));
    // Render descriptions first so describedby targets exist.
    for (const d of cat.children.filter((c) => c.kind === 'help' || c.kind === 'error')) {
      const desc = el('div', {
        id: d.id,
        class: d.kind === 'error' ? 'desc-error' : 'desc-help',
        text: d.name,
      });
      if (d.kind === 'error') desc.setAttribute('role', 'note');
      group.appendChild(desc);
    }
    for (const f of cat.children.filter((c) => c.kind === 'field')) {
      group.appendChild(renderFieldControl(f, aria, seatId, ctx));
    }
    wrap.appendChild(group);
  }
  return wrap;
}

function renderFieldControl(fieldNode, aria, seatId, ctx) {
  const field = fieldById(fieldNode.fieldId);
  const ariaF = ariaNodeBy(aria, 'field', fieldNode.fieldId);
  const controlId = `ctl-${seatId}-${fieldNode.fieldId}`;
  const holder = el('div', { class: 'field-row' });
  if (!field) return holder;

  const label = el('label', { for: controlId, text: field.label });
  holder.appendChild(label);

  let control;
  const current = ctx.seat.values[fieldNode.fieldId];
  if (field.kind === 'select') {
    control = el('select', { id: controlId, 'data-field': fieldNode.fieldId, 'data-label': field.label });
    control.appendChild(el('option', { value: '', text: '请选择…' }));
    for (const opt of field.options) {
      const o = el('option', { value: opt.value, text: opt.label });
      if (current === opt.value) o.selected = true;
      control.appendChild(o);
    }
  } else if (field.kind === 'checkbox') {
    control = el('input', { id: controlId, type: 'checkbox', 'data-field': fieldNode.fieldId, 'data-label': field.label });
    if (current === true) control.checked = true;
  } else {
    control = el('input', {
      id: controlId,
      type: 'text',
      inputmode: field.inputMode || 'text',
      'data-field': fieldNode.fieldId,
      'data-label': field.label,
    });
    if (typeof current === 'string') control.value = current;
    if (field.secret) control.setAttribute('autocomplete', 'off');
  }
  if (ariaF) {
    applyAria(control, ariaF);
    // Ensure switching between text/select keeps value semantics.
    if (field.kind === 'select' && ariaF.ariaValueText) control.setAttribute('aria-valuetext', ariaF.ariaValueText);
  }
  holder.appendChild(control);
  return holder;
}

// ---- private scope -------------------------------------------------------

function renderPrivateZone(projection, aria, seatId, ctx) {
  const zone = el('div', { class: 'private-zone' });
  zone.appendChild(el('p', { class: 'section-cap', text: '个人字段（仅当前本人辅助席，经受限焦点代理送达）' }));

  const seat = ctx.seat;
  const active = ctx.isActive;
  if (!active) {
    zone.appendChild(el('p', {
      class: 'private-note',
      text: '本席非当前席：个人字段不向本席送达，公开步骤不受影响。',
    }));
    return zone;
  }

  if (!projection.private) {
    zone.appendChild(el('button', {
      type: 'button', 'data-action': 'enter-private', class: 'btn',
      text: '经受限焦点代理进入个人辅助区',
    }));
    return zone;
  }

  const group = el('fieldset', { class: 'cat-group private-group' });
  group.appendChild(el('legend', { text: '个人辅助区（已送达当前席）' }));
  for (const n of flatten(projection.private)) {
    if (n.kind === 'help') {
      group.appendChild(el('div', { id: n.id, class: 'desc-help', text: n.name }));
    } else if (n.kind === 'field') {
      group.appendChild(renderFieldControl(n, aria, seatId, ctx));
    }
  }
  zone.appendChild(group);
  zone.appendChild(el('button', {
    type: 'button', 'data-action': 'leave-private', class: 'btn',
    text: '离开个人辅助区（交回公开读屏顺序与扫描机会）',
  }));
  return zone;
}

// ---- scan controls -------------------------------------------------------

function renderScanControls(scan, groupAnnouncement, projection, seatId) {
  const wrap = el('div', { class: 'scan-controls' });
  wrap.appendChild(el('p', { class: 'section-cap', text: '单开关分组扫描（选择、跳过仅本轮有效）' }));

  const row = el('div', { class: 'scan-buttons' });
  row.appendChild(el('button', {
    type: 'button', 'data-action': scan.running ? 'scan-stop' : 'scan-start',
    class: 'btn btn-primary',
    text: scan.running ? '停止扫描' : '开始扫描',
  }));
  const stepBtn = el('button', { type: 'button', 'data-action': 'scan-step', class: 'btn', text: '下一个' });
  const selBtn = el('button', { type: 'button', 'data-action': 'scan-select', class: 'btn', text: '选择当前项（单开关）' });
  const skipBtn = el('button', { type: 'button', 'data-action': 'scan-skip', class: 'btn', text: '跳过当前组（仅本轮）' });
  if (!scan.running) {
    stepBtn.disabled = true; selBtn.disabled = true; skipBtn.disabled = true;
  }
  row.append(stepBtn, selBtn, skipBtn);
  wrap.appendChild(row);

  const budget = el('p', {
    class: 'scan-budget',
    text: `本轮进度：第 ${scan.passCompleted} 轮 ｜ 已用 ${scan.used}/${scan.budget} 次选择 ｜ 跳过 ${scan.skipped.length} 组`,
  });
  wrap.appendChild(budget);

  // Group list with skip + current highlight.
  const groups = el('ul', { class: 'scan-groups' });
  const cats = scanCategories(projection);
  const currentGroupId = scan.current?.groupId;
  for (const g of groupAnnouncement.groups) {
    const li = el('li', {
      class: `scan-group ${g.skipped ? 'is-skipped' : ''} ${g.id === currentGroupId ? 'is-current' : ''}`,
    });
    li.appendChild(el('span', { class: 'scan-group-label', text: `${g.label}（${g.itemCount} 项）${g.skipped ? ' · 本轮已跳过' : ''}` }));
    const toks = cats.find((c) => c.id === g.id)?.items ?? [];
    if (g.id === currentGroupId && scan.current) {
      const current = toks.find((t) => t.id === scan.current.itemId);
      if (current) {
        li.appendChild(el('strong', { class: 'scan-current', text: `▶ 当前：${current.name}` }));
      }
    }
    li.appendChild(el('button', {
      type: 'button', 'data-action': 'scan-skip', 'data-group': g.id, class: 'btn btn-small',
      text: '跳过此组（本轮）',
    }));
    groups.appendChild(li);
  }
  wrap.appendChild(groups);
  return wrap;
}

// ---- receipt & history ---------------------------------------------------

function renderReceiptAndHistory(publicRoot, aria) {
  const wrap = el('div', { class: 'receipt-history' });
  const receipt = publicRoot?.children.find((c) => c.kind === 'receipt');
  if (receipt) {
    const box = el('div', { class: 'receipt' });
    const ariaR = aria.nodes.find((n) => n.kind === 'receipt');
    box.appendChild(el('p', { text: `${receipt.name}：${receipt.value}` }));
    if (receipt.description) box.appendChild(el('p', { text: receipt.description }));
    if (ariaR) {
      box.setAttribute('role', 'status');
      box.setAttribute('aria-live', 'polite');
    }
    wrap.appendChild(box);
  }
  const history = publicRoot?.children.find((c) => c.kind === 'history');
  if (history) {
    const box = el('div', { class: 'history' });
    box.appendChild(el('h3', { text: history.name }));
    const ul = el('ul');
    for (const entry of history.children) {
      ul.appendChild(el('li', { text: `${entry.name}（${entry.value}）` }));
    }
    box.appendChild(ul);
    wrap.appendChild(box);
  }
  return wrap;
}

// ---- accessible snapshot view -------------------------------------------

export function renderSeatA11yView({ aria, why }) {
  const wrap = el('details', { class: 'a11y-snapshot' });
  wrap.appendChild(el('summary', { text: '辅助客户端快照（可替换客户端读取的同一材料）' }));
  const list = el('ul');
  for (const n of aria.nodes) {
    if (!['field', 'errorlink', 'error', 'receipt'].includes(n.kind)) continue;
    const bits = [`[${n.role}] ${n.ariaLabel || n.name}`];
    if (n.value) bits.push(`值=${n.value}`);
    if (n.ariaInvalid) bits.push('无效');
    if (n.ariaRequired) bits.push('必填');
    if (n.descriptionText && n.descriptionText.length) bits.push(`说明=${n.descriptionText.join(' / ')}`);
    if (n.targetId) bits.push(`跳到=${n.targetId}`);
    list.appendChild(el('li', { text: bits.join('；') }));
  }
  wrap.appendChild(list);
  if (why) wrap.appendChild(el('p', { class: 'snap-why', text: `最近更新原因：${why}` }));
  return wrap;
}

// ---- handoff console -----------------------------------------------------

export function renderHandoff(root, { state, activeSeat, handoff, demo }) {
  let box = root.querySelector('[data-handoff]');
  if (!box) {
    box = el('section', { 'data-handoff': true, class: 'handoff-console' });
    root.appendChild(box);
  }
  box.replaceChildren();
  box.appendChild(el('h2', { text: '导办公开交接台' }));

  const seat = state.seats[activeSeat];
  box.appendChild(el('p', {
    class: 'handoff-meta',
    text: `当前投影席位：${activeSeat}（${seat.label}）｜示范：${demo ? '开启' : '关闭'}`,
  }));

  const demoRow = el('div', { class: 'handoff-actions' });
  demoRow.appendChild(el('button', {
    type: 'button', 'data-action': demo ? 'demo-off' : 'demo-on', class: 'btn',
    text: demo ? '关闭导办示范' : '开启导办示范（仅公开步骤）',
  }));
  box.appendChild(demoRow);

  if (!demo) {
    box.appendChild(el('p', {
      class: 'handoff-note',
      text: '未开启示范。开启后此台仅投影可共享的公开步骤，个人字段永不出现在此处。',
    }));
    return;
  }

  const ul = el('ol', { class: 'handoff-steps' });
  for (const step of handoff || []) {
    const li = el('li', { class: `handoff-step role-${step.role}` });
    li.appendChild(el('span', { class: 'step-name', text: step.name }));
    if (step.value) li.appendChild(el('span', { class: 'step-value', text: `：${step.value}` }));
    if (step.description) li.appendChild(el('span', { class: 'step-desc', text: `（${step.description}）` }));
    ul.appendChild(li);
  }
  box.appendChild(ul);
  box.appendChild(el('p', {
    class: 'handoff-footnote',
    text: '说明：此投影只含公开、可示范步骤；它不是任何席位的读屏树，也不含个人字段。',
  }));
}
