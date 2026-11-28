// Shared per-seat validation. Consumes ONLY the given seat, so a value entered
// by one person can never satisfy or violate another person's validation.
//
// Output entry shape:
//   { fieldId, field, message, scope }
// `scope` is 'public' or 'private'.

import { PERSONAL_FIELDS, relevantPublicFields, validateField } from './fields.js';

export function validateSeat(seat) {
  const byField = new Map();
  const list = [];

  for (const field of relevantPublicFields(seat.values)) {
    const message = validateField(field, seat.values);
    if (message) {
      const entry = { fieldId: field.id, field, message, scope: 'public' };
      byField.set(field.id, entry);
      list.push(entry);
    }
  }
  for (const field of PERSONAL_FIELDS) {
    if (seat.values[field.id] === undefined) continue;
    const message = validateField(field, seat.values);
    if (message) {
      const entry = { fieldId: field.id, field, message, scope: 'private' };
      byField.set(field.id, entry);
      list.push(entry);
    }
  }
  return { ok: list.length === 0, byField, list };
}
