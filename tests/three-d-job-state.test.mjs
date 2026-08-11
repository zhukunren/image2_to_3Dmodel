import test from "node:test";
import assert from "node:assert/strict";

import {
  forgetRememberedThreeDJob,
  readRememberedThreeDJob,
  rememberThreeDJob,
  THREE_D_JOB_STORAGE_KEY,
} from "../src/state/three-d-job.js";

function storage() {
  const values = new Map();
  return {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: (key) => values.delete(key),
  };
}

test("3D job state caches only an opaque id and tolerates invalid storage", () => {
  const target = storage();
  assert.equal(rememberThreeDJob({ id: "job-1", status: "running", token: "must-not-persist" }, target), true);
  assert.deepEqual(readRememberedThreeDJob(target), { id: "job-1" });
  assert.equal(target.getItem(THREE_D_JOB_STORAGE_KEY).includes("token"), false);
  assert.equal(rememberThreeDJob({ id: "" }, target), false);

  target.setItem(THREE_D_JOB_STORAGE_KEY, "not-json");
  assert.equal(readRememberedThreeDJob(target), null);
  target.setItem(THREE_D_JOB_STORAGE_KEY, JSON.stringify({ id: "job-2", extra: "ignored" }));
  assert.deepEqual(readRememberedThreeDJob(target), { id: "job-2" });
  assert.equal(forgetRememberedThreeDJob(target), true);
  assert.equal(readRememberedThreeDJob(target), null);
});

test("3D job state treats storage failures as a cache miss", () => {
  const broken = {
    getItem: () => { throw new Error("blocked"); },
    setItem: () => { throw new Error("blocked"); },
    removeItem: () => { throw new Error("blocked"); },
  };
  assert.equal(rememberThreeDJob({ id: "job-1" }, broken), false);
  assert.equal(readRememberedThreeDJob(broken), null);
  assert.equal(forgetRememberedThreeDJob(broken), false);
});
