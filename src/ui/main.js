import { Controller } from './controller.js';

const root = document.getElementById('station');
const controller = new Controller(root);

// Expose for external validators / replaceable assistive clients to inspect
// the same contract the DOM renders. This is read-only inspection only.
window.__station = {
  controller,
  snapshot(seatId) {
    const projection = controller.projection(seatId);
    return import('../core/a11y.js').then((m) =>
      m.ariaSnapshot(controller.state, seatId, projection)
    );
  },
  handoff() {
    return import('../core/a11y.js').then((m) =>
      m.publicHandoffAria(controller.state, controller.state.activeSeat, controller.activeProjection())
    );
  },
};
