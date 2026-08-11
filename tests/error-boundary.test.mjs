import test from "node:test";
import assert from "node:assert/strict";
import { installErrorBoundary } from "../src/shared/error-boundary.js";

test("frontend error boundary reports bounded errors and cleans up listeners", () => {
  const listeners = new Map();
  const target = {
    addEventListener(name, callback) { listeners.set(name, callback); },
    removeEventListener(name, callback) { assert.equal(listeners.get(name), callback); listeners.delete(name); },
    dispatchEvent() { return true; },
  };
  const events = [];
  const cleanup = installErrorBoundary({ target, onError: (event) => events.push(event) });
  listeners.get("error")({ error: new Error("x".repeat(400)) });
  listeners.get("unhandledrejection")({ reason: new Error("rejected") });
  assert.equal(events.length, 2);
  assert.equal(events[0].message.length, 240);
  assert.equal(events[1].source, "unhandledrejection");
  cleanup();
  assert.equal(listeners.size, 0);
});
