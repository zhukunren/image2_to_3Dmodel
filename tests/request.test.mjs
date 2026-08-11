import test from "node:test";
import assert from "node:assert/strict";

import {
  ApiAbortError,
  ApiNetworkError,
  ApiRequestError,
  request,
} from "../src/api/request.js";

test("request retries transient network failures for idempotent methods", async () => {
  let calls = 0;
  const response = await request("/health", {
    fetchImpl: async () => {
      calls += 1;
      if (calls === 1) throw new TypeError("offline");
      return { ok: true, json: async () => ({ status: "ok" }) };
    },
    retries: 1,
    retryDelayMs: 0,
  });
  assert.deepEqual(response, { status: "ok" });
  assert.equal(calls, 2);
});

test("request retries retryable HTTP statuses and preserves API error details", async () => {
  let calls = 0;
  const response = await request("/health", {
    fetchImpl: async () => {
      calls += 1;
      if (calls === 1) return { ok: false, status: 503, json: async () => ({ detail: { code: "warming_up" } }) };
      return { ok: true, json: async () => ({ status: "ready" }) };
    },
    retries: 1,
    retryDelayMs: 0,
  });
  assert.equal(response.status, "ready");
  assert.equal(calls, 2);

  await assert.rejects(
    request("/health", {
      fetchImpl: async () => ({ ok: false, status: 400, json: async () => ({ detail: { code: "bad_request", message: "invalid" } }) }),
      retries: 1,
      retryDelayMs: 0,
    }),
    (error) => error instanceof ApiRequestError && error.code === "bad_request" && error.status === 400,
  );
});

test("request exposes cancellation and network error classes", async () => {
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(
    request("/health", { signal: controller.signal, fetchImpl: async () => ({ ok: true, json: async () => ({}) }) }),
    (error) => error instanceof ApiAbortError && error.code === "request_aborted",
  );

  await assert.rejects(
    request("/health", { retries: 0, fetchImpl: async () => { throw new TypeError("offline"); } }),
    (error) => error instanceof ApiNetworkError && error.code === "network_error",
  );
});
