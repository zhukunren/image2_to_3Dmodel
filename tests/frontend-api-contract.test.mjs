import test from "node:test";
import assert from "node:assert/strict";

// API clients are deliberately browser-oriented. A deterministic window/fetch
// shim lets this test assert the public wire contract without a live provider.
globalThis.window = {
  IMAGE2_STUDIO_CONFIG: {},
  image2Auth: { getAccessToken: () => "session-fixture" },
};

const { accountPoolClient } = await import("../src/api/account-pool-client.js");
const { sub2apiClient } = await import("../src/api/sub2api-client.js");
const { imageClient } = await import("../src/api/image-client.js");
const { threeDClient } = await import("../src/api/three-d-client.js");

const calls = [];
const responses = [];

function response(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => "application/json" },
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

globalThis.fetch = async (url, options = {}) => {
  calls.push({ url: String(url), options });
  const next = responses.shift();
  if (!next) throw new Error("missing response fixture");
  return response(next.body, next.status || 200);
};

function queue(body, status = 200) {
  responses.push({ body, status });
}

function lastCall() {
  return calls.at(-1);
}

test("account and Sub2API clients preserve their HTTP contracts", async () => {
  window.IMAGE2_STUDIO_CONFIG = {
    accountPoolBaseUrl: "https://studio.example.test",
    getAccessToken: () => "session-fixture",
  };

  queue({ items: [{ id: "account-1", email: "operator@example.test", quota: 4 }] });
  const accounts = await accountPoolClient.list();
  assert.equal(accounts.source, "remote");
  assert.equal(accounts.items[0].id, "account-1");
  assert.equal(lastCall().url, "https://studio.example.test/api/accounts");
  assert.equal(lastCall().options.headers.Authorization, "Bearer session-fixture");

  queue({ items: [], added: 1, skipped: 0 });
  await accountPoolClient.create("fixture-token");
  assert.equal(lastCall().options.method, "POST");
  assert.deepEqual(JSON.parse(lastCall().options.body), { tokens: ["fixture-token"] });

  window.IMAGE2_STUDIO_CONFIG.sub2apiAdapterBaseUrl = "https://studio.example.test";
  queue({ servers: [{ id: "server-1", name: "staging", base_url: "https://sub2api.example.test", has_api_key: true }] });
  const servers = await sub2apiClient.listServers();
  assert.equal(servers.servers[0].id, "server-1");
  assert.equal(servers.servers[0].has_api_key, true);

  queue({ groups: [{ id: "group-1", name: "default", account_count: 2 }] });
  const groups = await sub2apiClient.listGroups("server-1");
  assert.equal(groups.groups[0].account_count, 2);
  assert.equal(lastCall().url, "https://studio.example.test/api/sub2api/servers/server-1/groups");

  queue({ import_job: { job_id: "import-1", status: "running", total: 2, completed: 1 } });
  const job = await sub2apiClient.startImport("server-1", ["remote-account-1"]);
  assert.equal(job.import_job.status, "running");
  assert.deepEqual(JSON.parse(lastCall().options.body), { account_ids: ["remote-account-1"] });
});

test("image and 3D clients normalize provider payloads and send bounded options", async () => {
  window.IMAGE2_STUDIO_CONFIG = {
    imageBaseUrl: "https://studio.example.test",
    threeDBaseUrl: "https://studio.example.test",
    getAccessToken: () => "session-fixture",
  };

  queue({ data: [{ b64_json: "ZmFrZS1pbWFnZQ==", mime_type: "image/png" }] });
  const generated = await imageClient.generate({ prompt: "fixture", count: 99, quality: "high", outputFormat: "png" });
  assert.equal(generated.items.length, 1);
  assert.equal(generated.items[0].src, "data:image/png;base64,ZmFrZS1pbWFnZQ==");
  const imageRequest = lastCall();
  assert.deepEqual(JSON.parse(imageRequest.options.body), {
    prompt: "fixture",
    model: "gpt-image-2",
    n: 4,
    response_format: "b64_json",
    quality: "high",
    output_format: "png",
  });

  queue({ enabled: true, supported_formats: ["glb"] });
  const capabilities = await threeDClient.getCapabilities();
  assert.deepEqual(capabilities.supportedFormats, ["glb"]);

  queue({ id: "job-1", status: "queued" });
  const created = await threeDClient.createJob({ sourceAssetId: "asset-1", precision: "high", formats: ["glb"] });
  assert.equal(created.id, "job-1");
  assert.equal(lastCall().options.headers["Idempotency-Key"].length > 10, true);
  const payload = JSON.parse(lastCall().options.body);
  assert.equal(payload.source_asset_id, "asset-1");
  assert.deepEqual(payload.options, { quality: "high", formats: ["glb"] });
});
