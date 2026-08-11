import test from "node:test";
import assert from "node:assert/strict";

import { artworkTypeForPrompt, imageSizeForRatio } from "../src/features/create/presentation.js";
import { escapeMarkup, threeDStatusLabel } from "../src/features/three-d/presentation.js";

test("create presentation helpers preserve ratio and prompt mapping", () => {
  assert.equal(imageSizeForRatio("9:16"), "9:16");
  assert.equal(imageSizeForRatio("unsupported"), "16:9");
  assert.equal(artworkTypeForPrompt("雨后未来城市街道"), "city");
  assert.equal(artworkTypeForPrompt("product device concept"), "product");
  assert.equal(artworkTypeForPrompt("unclassified prompt"), "vehicle");
});

test("3D presentation helpers keep status labels and safe markup", () => {
  assert.equal(threeDStatusLabel("running"), "生成中");
  assert.equal(threeDStatusLabel("unknown"), "等待服务端响应");
  assert.equal(escapeMarkup(`<model data-x="1">&`), "&lt;model data-x=&quot;1&quot;&gt;&amp;");
});

