import { createWorkspaceState } from "../workspace-state.js";

/**
 * @typedef {ReturnType<typeof createWorkspaceState>} WorkspaceState
 * @typedef {(state: WorkspaceState) => void} StateListener
 */

/**
 * Create a small observable state boundary for feature modules. The current
 * application still mutates its legacy state object directly; this adapter is
 * deliberately optional so the browser entrypoint can migrate incrementally.
 *
 * @param {Partial<WorkspaceState>} [initialState]
 */
export function createWorkspaceStore(initialState = {}) {
  const current = Object.assign(createWorkspaceState(), initialState);
  const listeners = new Set();
  const notify = () => listeners.forEach((listener) => listener(current));
  return {
    /** @returns {WorkspaceState} */
    get() { return current; },
    /** @param {Partial<WorkspaceState>} patch */
    update(patch) {
      Object.assign(current, patch || {});
      notify();
      return current;
    },
    /** @param {WorkspaceState} next */
    replace(next) {
      Object.keys(current).forEach((key) => delete current[key]);
      Object.assign(current, next || createWorkspaceState());
      notify();
      return current;
    },
    /** @param {StateListener} listener @returns {() => void} */
    subscribe(listener) {
      if (typeof listener !== "function") return () => {};
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}

export { createWorkspaceState } from "../workspace-state.js";
