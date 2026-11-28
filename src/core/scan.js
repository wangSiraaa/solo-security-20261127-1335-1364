// Single-switch, group-wise scanning engine (seat B's modality).
//
// Group scanning granularity: each public category is a "group"; inside it the
// scan offers *option tokens* derived from the seat's OWN projection. For a
// select field, each option is one token; for a text field, each candidate from
// `scanOptions` is one token; a checkbox exposes a "勾选" token; an error link is
// one jump token. Selecting a token sets that seat's own value (or jumps its
// cursor). This lets one switch complete a public form end-to-end.
//
// Skipping a group lasts only for the CURRENT pass; skipped groups re-enter
// automatically on the next wrap, so the user can still complete a public
// positive example within their own scan budget
// ("仅让乙的开关临时跳过一组，仍能按自己的扫描预算完成一份公开正例").
//
// The engine only reads the seat's own projection and writes only that seat's
// own state through station.setValue/jumpToErrorField. Announcements are built
// as plain objects so a replaceable assistive client can consume them.

import { fieldById } from './fields.js';
import { getSeat, setValue, jumpToErrorField } from './station.js';

// Build the group list (categories) with option tokens for one seat.
export function scanCategories(projection) {
  const groups = [];
  const collectRoot = (root) => {
    if (!root) return;
    for (const child of root.children) {
      if (child.kind !== 'category' && child.kind !== 'errors') continue;
      const items = [];
      const walk = (n) => {
        if (n.kind === 'field') {
          items.push(...tokensForField(n));
        } else if (n.kind === 'errorlink') {
          items.push({
            kind: 'jump',
            id: n.id,
            name: n.name,
            role: 'link',
            fieldId: n.fieldId,
            targetId: n.targetId,
          });
        }
        n.children.forEach(walk);
      };
      walk(child);
      if (items.length) {
        groups.push({
          id: child.id,
          label: child.name,
          scope: child.scope,
          items,
        });
      }
    }
  };
  collectRoot(projection.public);
  collectRoot(projection.private);
  return groups;
}

function tokensForField(node) {
  const field = fieldById(node.fieldId);
  if (!field) return [];
  const tokens = [];
  if (field.kind === 'select') {
    for (const opt of field.options) {
      tokens.push({
        kind: 'option',
        id: `${node.id}::${opt.value}`,
        name: `${field.label}：${opt.label}`,
        role: 'option',
        fieldId: field.id,
        value: opt.value,
      });
    }
  } else if (field.kind === 'checkbox') {
    tokens.push({
      kind: 'option',
      id: `${node.id}::true`,
      name: `${field.label}：勾选`,
      role: 'option',
      fieldId: field.id,
      value: true,
    });
  } else {
    for (const candidate of field.scanOptions || [field.label]) {
      tokens.push({
        kind: 'option',
        id: `${node.id}::${candidate}`,
        name: `${field.label}：${candidate}`,
        role: 'option',
        fieldId: field.id,
        value: candidate,
      });
    }
  }
  return tokens;
}

function groupById(groups, id) {
  return groups.find((g) => g.id === id) || null;
}

function usableGroups(seat, groups) {
  const skip = seat.scan.skipped.map(String);
  const avail = groups.filter((g) => !skip.includes(String(g.id)));
  return avail.length ? avail : groups;
}

// Keep the scan pointer valid after the projection changed (e.g. a conditional
// branch added/removed a group or tokens). Never crosses into another seat.
function ensureCurrent(seat, groups) {
  if (!groups.length) {
    seat.scan.current = null;
    return;
  }
  const usable = usableGroups(seat, groups);
  const want = seat.scan.current;
  const wantGroup = want && groupById(usable, want.groupId);

  if (wantGroup && wantGroup.items.some((i) => i.id === want.itemId)) {
    return;
  }
  const group = wantGroup || usable[0];
  seat.scan.current = { groupId: group.id, itemId: group.items[0].id };
}

function currentItem(seat, groups) {
  ensureCurrent(seat, groups);
  if (!seat.scan.current) return null;
  const group = groupById(groups, seat.scan.current.groupId);
  const item = group?.items.find((i) => i.id === seat.scan.current.itemId);
  return item ? { group, item } : null;
}

export function announce(seat, groups) {
  const loc = currentItem(seat, groups);
  const total = usableGroups(seat, groups).reduce((n, g) => n + g.items.length, 0);
  return {
    running: seat.scan.running,
    group: loc?.group.label ?? null,
    groupId: loc?.group.id ?? null,
    item: loc?.item.name ?? null,
    itemId: loc?.item.id ?? null,
    skipped: seat.scan.skipped.slice(),
    passCompleted: seat.scan.passCompleted,
    budgetUsed: seat.scan.used,
    budget: seat.scan.budget,
    positionsInPass: total,
  };
}

export function startScan(state, seatId, projection) {
  const seat = getSeat(state, seatId);
  const groups = scanCategories(projection);
  if (!groups.length) return { ok: false, reason: 'no_groups' };
  seat.scan.running = true;
  seat.scan.skipped = [];
  seat.scan.current = { groupId: groups[0].id, itemId: groups[0].items[0].id };
  return { ok: true, announcement: announce(seat, groups) };
}

// Move the highlight one token forward. Crossing a group boundary advances to
// the next available group; wrapping the available set completes a pass and
// re-admits previously skipped groups.
export function scanAdvance(state, seatId, projection) {
  const seat = getSeat(state, seatId);
  if (!seat.scan.running) return { ok: false, reason: 'scan_not_running' };
  const groups = scanCategories(projection);
  if (!groups.length) return { ok: false, reason: 'no_groups' };

  ensureCurrent(seat, groups);
  const usable = usableGroups(seat, groups);
  let gIdx = usable.findIndex((g) => g.id === seat.scan.current.groupId);
  if (gIdx === -1) gIdx = 0;
  const group = usable[gIdx];
  const iIdx = group.items.findIndex((i) => i.id === seat.scan.current.itemId);

  if (iIdx + 1 < group.items.length) {
    seat.scan.current = {
      groupId: group.id,
      itemId: group.items[iIdx + 1].id,
    };
    return { ok: true, passEnd: false, announcement: announce(seat, groups) };
  }

  const wrapped = gIdx === usable.length - 1;
  const nextGroup = usable[(gIdx + 1) % usable.length];
  seat.scan.current = { groupId: nextGroup.id, itemId: nextGroup.items[0].id };

  if (wrapped) {
    seat.scan.passCompleted += 1;
    seat.scan.skipped = []; // skipped groups re-enter the next pass
  }
  return {
    ok: true,
    passEnd: wrapped,
    passCompleted: seat.scan.passCompleted,
    announcement: announce(seat, groups),
  };
}

// Select the highlighted token ("single switch pressed"). Consumes one unit of
// this seat's own scan budget. Applies the token to this seat's own state.
export function scanSelect(state, seatId, projection) {
  const seat = getSeat(state, seatId);
  const groups = scanCategories(projection);
  const loc = currentItem(seat, groups);
  if (!loc) return { ok: false, reason: 'no_current' };
  if (seat.scan.used >= seat.scan.budget) return { ok: false, reason: 'budget_exhausted' };

  seat.scan.used += 1;
  const { item } = loc;

  if (item.kind === 'jump') {
    jumpToErrorField(state, seatId, item.fieldId);
    return {
      ok: true,
      kind: 'jump',
      item,
      budgetUsed: seat.scan.used,
      budget: seat.scan.budget,
      announcement: announce(seat, groups),
    };
  }

  const res = setValue(state, seatId, item.fieldId, item.value, {
    label: `扫描选择 ${item.name}`,
  });
  return {
    ok: res.ok,
    reason: res.reason,
    kind: 'option',
    item,
    value: item.value,
    budgetUsed: seat.scan.used,
    budget: seat.scan.budget,
    announcement: announce(seat, scanCategories(projection)),
  };
}

// Skip a group for THIS pass only. It re-enters automatically on the next wrap.
export function skipGroup(state, seatId, projection, groupId) {
  const seat = getSeat(state, seatId);
  const groups = scanCategories(projection);
  const target = groupId || seat.scan.current?.groupId;
  const targetGroup = groupById(groups, target);
  if (!targetGroup) return { ok: false, reason: 'unknown_group' };
  if (!seat.scan.skipped.includes(target)) seat.scan.skipped.push(target);

  const usable = usableGroups(seat, groups);
  const gIdx = usable.findIndex((g) => g.id === target);
  const nextGroup = usable[(gIdx + 1) % usable.length];
  seat.scan.current = { groupId: nextGroup.id, itemId: nextGroup.items[0].id };

  return { ok: true, skipped: seat.scan.skipped.slice(), announcement: announce(seat, groups) };
}

export function scanStatus(state, seatId, projection) {
  const seat = getSeat(state, seatId);
  const groups = scanCategories(projection);
  const total = groups.reduce((n, g) => n + g.items.length, 0);
  return {
    running: seat.scan.running,
    current: seat.scan.current,
    skipped: seat.scan.skipped.slice(),
    passCompleted: seat.scan.passCompleted,
    used: seat.scan.used,
    budget: seat.scan.budget,
    groups: groups.map((g) => ({
      id: g.id,
      label: g.label,
      scope: g.scope,
      itemCount: g.items.length,
      skipped: seat.scan.skipped.includes(g.id),
    })),
    totalTokens: total,
  };
}

export function groupAnnouncement(state, seatId, projection) {
  const seat = getSeat(state, seatId);
  const groups = scanCategories(projection);
  return {
    passCompleted: seat.scan.passCompleted,
    budgetUsed: seat.scan.used,
    budget: seat.scan.budget,
    groups: groups.map((g) => ({
      id: g.id,
      label: g.label,
      scope: g.scope,
      itemCount: g.items.length,
      skipped: seat.scan.skipped.includes(g.id),
    })),
  };
}
