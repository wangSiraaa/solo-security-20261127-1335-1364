// Pure accessibility-contract layer.
//
// Turns a seat's projection into an explicit ARIA contract: role, accessible
// name, value, description relations (describedby ids + their text), required /
// invalid / error-message state, heading level, and scan selection state.
//
// Why this exists: an external valid checker may inspect either the *rendered*
// browser accessibility tree or a *replaceable* assistive client. Both consume
// this same contract, so the semantic guarantees (isolation, error links,
// descriptions) are verifiable without a browser. The DOM renderer
// (ui/render.js) is a thin, auditable apply() of these attributes.
//
// Invariant: every string here is derived from the given seat's own state.

import { flatten, readingOrder } from './projection.js';

function describedText(node, byId) {
  return node.describedBy
    .map((id) => byId.get(id)?.name)
    .filter((s) => typeof s === 'string' && s.length);
}

// Build a map of all description-bearing nodes so describedby resolves to text.
function collect(projection) {
  const nodes = readingOrder(projection);
  const byId = new Map();
  for (const n of nodes) byId.set(n.id, n);
  return { nodes, byId };
}

function ariaFor(node, byId) {
  const base = {
    nodeId: node.id,
    role: node.role,
    name: node.name,
    value: node.value,
    scope: node.scope,
    kind: node.kind,
    fieldId: node.fieldId,
    level: node.level,
    describedBy: node.describedBy.slice(),
    descriptionText: describedText(node, byId),
  };

  switch (node.kind) {
    case 'field': {
      const required = node.required === true;
      const invalid = node.describedBy.some((id) => id.endsWith('.error'));
      return {
        ...base,
        ariaLabel: node.name,
        ariaRequired: required,
        ariaInvalid: invalid,
        ariaValueText: node.value ?? '',
        // Description relation is expressed by ids + resolved text; the DOM
        // renderer sets aria-describedby to these ids.
        ariaDescribedby: node.describedBy.slice(),
      };
    }
    case 'errorlink':
      return {
        ...base,
        ariaLabel: node.name,
        ariaDescription: `跳转到“${node.name.replace(/[。.]$/, '')}”`,
        targetId: node.targetId,
      };
    case 'error':
      return { ...base, ariaLabel: node.name, liveRole: 'alert' };
    case 'receipt':
      return { ...base, ariaLabel: node.name, liveRole: 'status' };
    case 'history':
    case 'historyEntry':
      return { ...base, ariaLabel: node.name };
    case 'category':
    case 'root':
      return { ...base, ariaLabel: node.name, headingLevel: node.level };
    case 'help':
      return { ...base, ariaLabel: node.name };
    default:
      return base;
  }
}

// Full aria projection for one seat (public + private if admitted).
export function buildA11yProjection(state, seatId, projection) {
  const { nodes, byId } = collect(projection);
  const aria = nodes.map((n) => ariaFor(n, byId));
  return {
    seatId,
    modality: projection.modality,
    nodes: aria,
    // Reading order of node ids, for screen-reader traversal.
    readingOrder: aria.map((a) => a.nodeId),
    // Headings (and field labels treated as heading-level items) for A's
    // heading navigation.
    headings: aria
      .filter((a) => a.headingLevel > 0 || a.kind === 'field')
      .map((a) => ({ nodeId: a.nodeId, level: a.headingLevel || a.level, name: a.name })),
  };
}

// A compact, fully serialisable snapshot an external client can diff. Contains
// ONLY this seat's accessible material.
export function ariaSnapshot(state, seatId, projection) {
  const { nodes } = collect(projection);
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const out = [];
  for (const n of nodes) {
    const a = ariaFor(n, byId);
    out.push({
      nodeId: a.nodeId,
      role: a.role,
      name: a.name,
      value: a.value ?? null,
      description: a.descriptionText.join(' ') || null,
      scope: a.scope,
      kind: a.kind,
      fieldId: a.fieldId ?? null,
      invalid: a.ariaInvalid ?? false,
      required: a.ariaRequired ?? false,
      liveRole: a.liveRole ?? null,
    });
  }
  return out;
}

// Public handoff aria projection: shareable public steps only, never private.
export function publicHandoffAria(state, seatId, projection) {
  const publicRoot = projection.public;
  const nodes = publicRoot ? flatten(publicRoot) : [];
  const byId = new Map(nodes.map((n) => [n.id, n]));
  return nodes
    .filter((n) => n.kind === 'field' || n.kind === 'errorlink')
    .map((n) => {
      const a = ariaFor(n, byId);
      return {
        nodeId: a.nodeId,
        role: a.role,
        name: a.name,
        value: a.value ?? null,
        description: a.descriptionText.join(' ') || null,
        scope: 'public',
        targetId: a.targetId ?? null,
      };
    });
}

// Serialise an ARIA contract node into the attribute bag the DOM renderer sets.
// Kept pure and tested so the renderer stays trivial.
export function toAriaAttributes(a) {
  const attrs = { role: a.role };
  if (a.ariaLabel) attrs['aria-label'] = a.ariaLabel;
  if (a.headingLevel) attrs['aria-level'] = String(a.headingLevel);
  if (a.kind === 'field') {
    if (a.ariaRequired) attrs['aria-required'] = 'true';
    if (a.ariaInvalid) attrs['aria-invalid'] = 'true';
    if (a.ariaDescribedby && a.ariaDescribedby.length) {
      attrs['aria-describedby'] = a.ariaDescribedby.join(' ');
    }
    if (a.ariaValueText !== undefined && a.ariaValueText !== '') {
      attrs['aria-valuetext'] = a.ariaValueText;
    }
  }
  if (a.liveRole === 'alert') {
    attrs['aria-live'] = 'assertive';
    attrs['aria-atomic'] = 'true';
  } else if (a.liveRole === 'status') {
    attrs['aria-live'] = 'polite';
    attrs['aria-atomic'] = 'true';
  }
  if (a.kind === 'errorlink' && a.targetId) attrs['data-target'] = a.targetId;
  return attrs;
}
