import test from "node:test";
import assert from "node:assert/strict";

import { createConfiguredRequest } from "../src/api/client-request.js";

test("configured request applies endpoint config and stable error metadata", async () => {
  const calls = [];
  const client = createConfiguredRequest({
    getConfiguration: () => ({ baseUrl: "https://api.example.test/", getAccessToken: () => "session" }),
    errorCode: "fixture_failed",
    errorMessage: "fixture failed",
    requestImpl: async (path, options) => {
      calls.push({ path, options });
      return { ok: true };
    },
  });

  assert.deepEqual(await client("/api/fixture", { method: "POST", body: "{}" }), { ok: true });
  assert.equal(calls[0].path, "/api/fixture");
  assert.equal(calls[0].options.baseUrl, "https://api.example.test");
  assert.equal(calls[0].options.errorCode, "fixture_failed");
  assert.equal(calls[0].options.errorMessage, "fixture failed");
  assert.equal(calls[0].options.method, "POST");
});

test("configured request preserves domain-specific missing endpoint behavior", async () => {
  class MissingEndpointError extends Error {}
  const unavailable = createConfiguredRequest({
    getConfiguration: () => ({ baseUrl: "" }),
    unavailableError: MissingEndpointError,
  });
  await assert.rejects(unavailable("/health"), MissingEndpointError);

  const optional = createConfiguredRequest({
    getConfiguration: () => ({ baseUrl: "" }),
    onMissing: (path) => ({ skipped: path }),
  });
  assert.deepEqual(await optional("/optional"), { skipped: "/optional" });
});

