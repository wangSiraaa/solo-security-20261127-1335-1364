// Derived rendering order for public fields.
//
// The canonical FIELDS list is never mutated. `deriveOrder` returns the ordered
// list of *currently relevant* public fields. Supplemental items anchored via
// `after` are inserted directly after their anchor when relevant. Because the
// result is a pure function of the seat's own values, a reorder caused by
// changing a branch (e.g. 身份 代理人 -> 个人) automatically removes the
// supplemental step and leaves the cursor on a still-meaningful position
// (handled in station.js by clampLogicalPosition).

import { FIELDS, isRelevant } from './fields.js';

export function deriveOrder(values) {
  const base = FIELDS.filter((f) => f.public && !f.after);
  const anchored = FIELDS.filter((f) => f.public && f.after);

  const ordered = [];
  for (const field of base) {
    // A base field only appears when it is itself relevant.
    if (isRelevant(field, values)) ordered.push(field.id);
    for (const extra of anchored) {
      if (extra.after === field.id && isRelevant(extra, values)) {
        ordered.push(extra.id);
      }
    }
  }
  // Anchored fields whose anchor is filtered out but which remain relevant
  // still need a home (they hold their own relevance check), append last.
  for (const extra of anchored) {
    if (!ordered.includes(extra.id) && isRelevant(extra, values)) {
      ordered.push(extra.id);
    }
  }
  return ordered;
}

export function previousRelevantId(values, fieldId) {
  const order = deriveOrder(values);
  const idx = order.indexOf(fieldId);
  if (idx <= 0) return null;
  return order[idx - 1];
}

export function nextRelevantId(values, fieldId) {
  const order = deriveOrder(values);
  const idx = order.indexOf(fieldId);
  if (idx === -1 || idx >= order.length - 1) return null;
  return order[idx + 1];
}
