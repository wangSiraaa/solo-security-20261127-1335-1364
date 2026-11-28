// Accessible projection: ONE public semantic entry, per-seat scopes.
//
// The public form has a single shared semantic tree shape. Each seat gets its
// own *projection* of that shape, derived exclusively from that seat's own
// values, logical cursor and scan state. There is no cross-seat read path:
// `buildSeatProjection(state, seatId)` only reads `state.seats[seatId]`.
//
// Personal controls live in a separate `private` scope that is exposed ONLY to
// the currently active seat, and only when that seat has been admitted through
// the restricted focus proxy (`enterPrivate`). The public demo/handoff
// projection (`buildPublicHandoff`) contains shareable public steps only and
// never any personal field.

import { PERSONAL_FIELDS, fieldById, optionLabel } from './fields.js';
import { deriveOrder } from './ordering.js';
import { getSeat, isActive } from './station.js';
import { validateSeat } from './validate.js';

const CATEGORY_LABELS = {
  subject: '事项与身份',
  contact: '联系与备注',
  hold: '暂存与确认',
  status: '提醒与回执',
};

// ---- node factory -------------------------------------------------------

function node(partial) {
  return {
    id: partial.id,
    role: partial.role,
    level: partial.level ?? 0,
    name: partial.name ?? '',
    value: partial.value,
    description: partial.description ?? '',
    describedBy: partial.describedBy ?? [],
    scope: partial.scope ?? 'public',
    seatId: partial.seatId ?? null,
    kind: partial.kind ?? 'node',
    fieldId: partial.fieldId ?? null,
    targetId: partial.targetId ?? null,
    required: partial.required ?? false,
    invalid: partial.invalid ?? false,
    disabled: partial.disabled ?? false,
    children: partial.children ?? [],
  };
}

function valueForField(field, seat) {
  const raw = seat.values[field.id];
  if (field.kind === 'checkbox') return raw === true ? '已勾选' : '未勾选';
  if (raw === undefined || raw === null || raw === '') return '';
  if (field.kind === 'select') return optionLabel(field, raw);
  return String(raw);
}

function privateNodesAllowed(state, seatId) {
  return isActive(state, seatId);
}

// ---- public (shareable) scope ------------------------------------------

// Builds the public portion of a seat's accessible tree. `forDemo` projects
// only shareable steps (still public-only) for the guide's demonstration.
export function buildPublicScope(state, seatId) {
  const seat = getSeat(state, seatId);
  const order = deriveOrder(seat.values);
  const errors = seat.showErrors
    ? validateSeat(seat)
    : { byField: new Map(), list: [] };

  const root = node({
    id: 'public.root',
    role: 'region',
    level: 1,
    name: '公开报名表',
    description: '公开、可示范的报名步骤；个人字段不在此投影中。',
    seatId,
    kind: 'root',
  });

  // Error links ("沿说明跳转的错误链接"): each error is a link that jumps the
  // seat's logical cursor back to the corresponding field (the draft).
  if (errors.list.length) {
    const errGroup = node({
      id: 'public.errors',
      role: 'group',
      level: 2,
      name: '需要修正的问题',
      description: `${errors.list.length} 项需要修正。`,
      seatId,
      kind: 'errors',
    });
    for (const err of errors.list) {
      errGroup.children.push(
        node({
          id: `public.errorlink.${err.fieldId}`,
          role: 'link',
          name: err.message,
          description: `跳转到“${err.field.label}”继续修改。`,
          seatId,
          kind: 'errorlink',
          fieldId: err.fieldId,
          targetId: `public.field.${err.fieldId}`,
        })
      );
    }
    root.children.push(errGroup);
  }

  // Group fields by category, preserving derived order.
  const groups = new Map();
  for (const fieldId of order) {
    const field = fieldById(fieldId);
    const cat = field.category;
    if (!groups.has(cat)) {
      const catGroup = node({
        id: `public.cat.${cat}`,
        role: 'group',
        level: 2,
        name: CATEGORY_LABELS[cat] ?? cat,
        seatId,
        kind: 'category',
      });
      groups.set(cat, catGroup);
      root.children.push(catGroup);
    }
    const catGroup = groups.get(cat);

    const helpId = `public.desc.${field.id}.help`;
    const helpNode = node({
      id: helpId,
      role: 'description',
      name: field.help,
      seatId,
      kind: 'help',
      fieldId: field.id,
    });
    catGroup.children.push(helpNode);

    const describedBy = [helpId];
    let description = field.help;
    if (errors.byField.has(field.id)) {
      const err = errors.byField.get(field.id);
      const errId = `public.desc.${field.id}.error`;
      catGroup.children.push(
        node({
          id: errId,
          role: 'description',
          name: err.message,
          seatId,
          kind: 'error',
          fieldId: field.id,
        })
      );
      describedBy.push(errId);
      description = `${field.help} ${err.message}`;
    }

    const role =
      field.kind === 'select'
        ? 'combobox'
        : field.kind === 'checkbox'
        ? 'checkbox'
        : 'textbox';

    catGroup.children.push(
      node({
        id: `public.field.${field.id}`,
        role,
        level: 3,
        name: field.label,
        value: valueForField(field, seat),
        description,
        describedBy,
        seatId,
        kind: 'field',
        fieldId: field.id,
        required: field.required,
      })
    );
  }

  // Receipt / status region (per seat, only that seat's receipt).
  if (seat.receipt) {
    root.children.push(
      node({
        id: 'public.receipt',
        role: 'status',
        level: 2,
        name: '公开回执',
        value: seat.receipt.label,
        description: `确认编号 ${seat.receipt.id}`,
        seatId,
        kind: 'receipt',
      })
    );
  }

  // Undo record ("撤销记录 ... 属于可见材料").
  const history = seat.history || [];
  if (history.length) {
    const log = node({
      id: 'public.history',
      role: 'log',
      level: 2,
      name: '撤销与操作记录',
      description: `${history.length} 条记录，最新在后。`,
      seatId,
      kind: 'history',
    });
    const recent = history.slice(-8);
    recent.forEach((entry, i) => {
      log.children.push(
        node({
          id: `public.history.entry.${i}`,
          role: 'listitem',
          name: `${entry.label}`,
          value: entry.kind === 'undo' ? '撤销' : '操作',
          seatId,
          kind: 'historyEntry',
        })
      );
    });
    root.children.push(log);
  }

  return root;
}

// ---- private scope (restricted focus proxy) ----------------------------

export function buildPrivateScope(state, seatId) {
  const seat = getSeat(state, seatId);
  if (!privateNodesAllowed(state, seatId)) {
    // Not the active seat: the proxy exposes nothing personal.
    return null;
  }
  if (seat.logical.scope !== 'private') {
    // Active seat has not been admitted into the private scope yet.
    return null;
  }

  const root = node({
    id: 'private.root',
    role: 'region',
    level: 1,
    name: '个人辅助区',
    description: '仅当前席位可见；离开后读屏顺序与扫描机会将交回公开步骤。',
    scope: 'private',
    seatId,
    kind: 'root',
  });

  for (const field of PERSONAL_FIELDS) {
    const helpId = `private.desc.${field.id}.help`;
    root.children.push(
      node({
        id: helpId,
        role: 'description',
        name: field.help,
        scope: 'private',
        seatId,
        kind: 'help',
        fieldId: field.id,
      })
    );
    root.children.push(
      node({
        id: `private.field.${field.id}`,
        role: 'textbox',
        level: 2,
        name: field.label,
        value: seat.values[field.id] !== undefined ? String(seat.values[field.id]) : '',
        description: field.help,
        describedBy: [helpId],
        scope: 'private',
        seatId,
        kind: 'field',
        fieldId: field.id,
      })
    );
  }
  return root;
}

export function buildSeatProjection(state, seatId) {
  const publicRoot = buildPublicScope(state, seatId);
  const privateRoot = buildPrivateScope(state, seatId);
  return {
    seatId,
    modality: getSeat(state, seatId).modality,
    public: publicRoot,
    private: privateRoot,
  };
}

// Public handoff point: shareable public steps only (used by the guide's
// demonstration). Derived from the active seat, but structurally public-only.
export function buildPublicHandoff(state) {
  const seatId = state.activeSeat;
  const publicRoot = buildPublicScope(state, seatId);
  return {
    demo: true,
    projectorSeat: seatId,
    steps: flatten(publicRoot)
      .filter((n) => n.kind === 'field' || n.kind === 'errorlink')
      .map((n) => ({
        id: n.id,
        role: n.role,
        name: n.name,
        value: n.value,
        description: n.description,
        describedBy: n.describedBy,
        targetId: n.targetId,
      })),
  };
}

// ---- flattening & lookup -----------------------------------------------

export function flatten(root) {
  if (!root) return [];
  const out = [];
  const walk = (n) => {
    out.push(n);
    n.children.forEach(walk);
  };
  walk(root);
  return out;
}

export function findNode(root, id) {
  const hit = flatten(root).find((n) => n.id === id);
  return hit || null;
}

// The screen-reader reading order for a seat (public then private if admitted).
export function readingOrder(projection) {
  const out = [];
  if (projection.public) out.push(...flatten(projection.public));
  if (projection.private) out.push(...flatten(projection.private));
  return out;
}

// Only headings, for heading-navigation traversal (seat A's modality).
export function headingOrder(projection) {
  return readingOrder(projection).filter((n) => n.level > 0 || n.kind === 'field');
}

