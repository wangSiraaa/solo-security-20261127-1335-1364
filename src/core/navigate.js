// Level navigation ("读屏光标回到上一层") over a seat's own projection tree.
//
// When a seat moves its reading cursor UP a level, what gets read out is
// derived exclusively from THAT seat's own projection: its own category name and
// its own field values/descriptions. After a person switch (switchActiveSeat),
// "up a level" therefore reads the CURRENT occupant's draft — never the
// previous person's. This is the answer the isolation design must guarantee.
//
// navigate.js sits above projection (needs the tree) and station (needs state),
// keeping the core dependency graph acyclic.

import { buildSeatProjection } from './projection.js';
import { buildA11yProjection } from './a11y.js';
import { getSeat, setLogicalPosition } from './station.js';

// Walk a root, tracking parent, returning { node, parent } for a target id.
function locate(root, id) {
  if (!root) return null;
  let found = null;
  const walk = (node, parent) => {
    if (node.id === id) found = { node, parent };
    for (const child of node.children) walk(child, node);
  };
  walk(root, null);
  return found;
}

function rootForSeat(scope, projection) {
  if (scope === 'private') return projection.private;
  return projection.public;
}

// Return the accessible "reading" at a node: name + this seat's own value and
// description, plus (for a group) each child field's own value. Everything is
// taken from the already-built per-seat aria contract, so it cannot carry the
// other seat's material.
export function readAtNode(projection, aria, nodeId) {
  const target = aria.nodes.find((n) => n.nodeId === nodeId);
  if (!target) return null;
  const childValues = aria.nodes
    .filter((n) => n.kind === 'field' && n.scope === target.scope)
    .filter((n) => {
      // Include only fields whose nodeId sits under this nodeId in the tree.
      const tree = target.scope === 'private' ? projection.private : projection.public;
      return isDescendant(tree, nodeId, n.nodeId);
    })
    .map((n) => ({ fieldId: n.fieldId, name: n.ariaLabel, value: n.ariaValueText }));

  return {
    scope: target.scope,
    nodeId: target.nodeId,
    role: target.role,
    name: target.ariaLabel || target.name,
    value: target.value ?? '',
    description: target.descriptionText.join(' '),
    childValues,
  };
}

function isDescendant(root, ancestorId, nodeId) {
  if (!root) return false;
  const a = locate(root, ancestorId);
  if (!a) return false;
  let found = false;
  const walk = (n) => {
    if (n.id === nodeId) found = true;
    n.children.forEach(walk);
  };
  walk(a.node);
  return found;
}

// Move the seat's cursor up one tree level and return what would be read out.
export function navigateUp(state, seatId) {
  const seat = getSeat(state, seatId);
  const projection = buildSeatProjection(state, seatId);
  const aria = buildA11yProjection(state, seatId, projection);
  const root = rootForSeat(seat.logical.scope, projection);
  if (!root) {
    // Private scope not available (seat demoted): fall back to public root.
    setLogicalPosition(state, seatId, 'public', 'public.root');
    const proj2 = buildSeatProjection(state, seatId);
    const aria2 = buildA11yProjection(state, seatId, proj2);
    return readAtNode(proj2, aria2, 'public.root');
  }

  const here = locate(root, seat.logical.nodeId);
  if (!here) {
    // Cursor not in tree (e.g. root already): read the root.
    return readAtNode(projection, aria, root.id);
  }
  if (!here.parent) {
    // Already at the root; nothing above.
    return readAtNode(projection, aria, here.node.id);
  }

  setLogicalPosition(state, seatId, seat.logical.scope, here.parent.id);
  return readAtNode(projection, aria, here.parent.id);
}

// Read the current cursor position (no movement).
export function readCurrent(state, seatId) {
  const seat = getSeat(state, seatId);
  const projection = buildSeatProjection(state, seatId);
  const aria = buildA11yProjection(state, seatId, projection);
  const root = rootForSeat(seat.logical.scope, projection);
  if (!root) {
    return readAtNode(projection, aria, 'public.root');
  }
  const here = locate(root, seat.logical.nodeId);
  return readAtNode(projection, aria, here ? here.node.id : root.id);
}
