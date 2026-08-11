import test from "node:test";
import assert from "node:assert/strict";

import { imageClient } from "../src/api/image-client.js";

test("image generation forwards advanced settings to the compatible endpoint", async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  let request;
  globalThis.window = {
    IMAGE2_STUDIO_CONFIG: {
      imageBaseUrl: "https://image.example.test",
      getAccessToken: () => "session-token",
    },
  };
  globalThis.fetch = async (url, options) => {
    request = { url, options };
    return { ok: true, json: async () => ({ data: [{ b64_json: "aGVsbG8=" }] }) };
  };
  try {
    const response = await imageClient.generate({
      prompt: "a product",
      count: 2,
      size: "1:1",
      quality: "high",
      background: "transparent",
      outputFormat: "webp",
    });
    const body = JSON.parse(request.options.body);
    assert.equal(request.url, "https://image.example.test/v1/images/generations");
    assert.equal(request.options.headers.Authorization, "Bearer session-token");
    assert.deepEqual(
      { n: body.n, size: body.size, quality: body.quality, background: body.background, output_format: body.output_format },
      { n: 2, size: "1:1", quality: "high", background: "transparent", output_format: "webp" },
    );
    assert.equal(response.items.length, 1);
    assert.match(response.items[0].src, /^data:image\/png;base64,/);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test("image edit sends mask and advanced multipart fields", async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  let request;
  globalThis.window = { IMAGE2_STUDIO_CONFIG: { imageBaseUrl: "https://image.example.test", getAccessToken: () => "token" } };
  globalThis.fetch = async (url, options) => {
    request = { url, options };
    return { ok: true, json: async () => ({ data: [{ url: "https://image.example.test/result.png" }] }) };
  };
  try {
    const image = new Blob(["image"], { type: "image/png" });
    const mask = new Blob(["mask"], { type: "image/png" });
    await imageClient.inpaint({ image, mask, prompt: "replace area", outputFormat: "jpeg" });
    assert.equal(request.url, "https://image.example.test/v1/images/edits");
    assert.equal(request.options.body.get("output_format"), "jpeg");
    assert.equal(request.options.body.get("prompt"), "replace area");
    assert.equal(request.options.body.get("mask").type, "image/png");
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test("cutout reuses image edit with transparent PNG output", async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  let request;
  globalThis.window = { IMAGE2_STUDIO_CONFIG: { imageBaseUrl: "https://image.example.test", getAccessToken: () => "token" } };
  globalThis.fetch = async (url, options) => {
    request = { url, options };
    return { ok: true, json: async () => ({ data: [{ b64_json: "aGVsbG8=", mime_type: "image/png" }] }) };
  };
  try {
    const image = new Blob(["image"], { type: "image/png" });
    const response = await imageClient.cutout({ image, prompt: "product photo", count: 1, quality: "high" });
    assert.equal(request.url, "https://image.example.test/v1/images/edits");
    assert.equal(request.options.body.get("background"), "transparent");
    assert.equal(request.options.body.get("output_format"), "png");
    assert.equal(request.options.body.get("n"), "1");
    assert.equal(request.options.body.get("image").type, "image/png");
    assert.match(request.options.body.get("prompt"), /product photo/);
    assert.match(request.options.body.get("prompt"), /透明背景 PNG/);
    assert.equal(response.items.length, 1);
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});

test("image responses can use download_url as the display source", async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = globalThis.window;
  globalThis.window = { IMAGE2_STUDIO_CONFIG: { imageBaseUrl: "https://image.example.test" } };
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ data: [{ download_url: "https://image.example.test/result.png" }] }) });
  try {
    const response = await imageClient.generate({ prompt: "download url result" });
    assert.equal(response.items.length, 1);
    assert.equal(response.items[0].src, "https://image.example.test/result.png");
    assert.equal(response.items[0].downloadUrl, "https://image.example.test/result.png");
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});
