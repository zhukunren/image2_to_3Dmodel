import test from "node:test";
import assert from "node:assert/strict";

import {
  escapeHtml,
  formatLastUsed,
  formatQuota,
  formatRelativeTime,
  maskToken,
  normalizeApiEndpoint,
  statusClass,
} from "../src/features/accounts/presentation.js";

test("account presentation helpers escape metadata and mask credentials", () => {
  assert.equal(escapeHtml(`<script>alert('x')</script>&`), "&lt;script&gt;alert(&#039;x&#039;)&lt;/script&gt;&amp;");
  assert.equal(maskToken("short"), "••••••••");
  assert.equal(maskToken("abcdef1234567890"), "abcdef••••••7890");
  assert.equal(formatQuota({ imageQuotaUnknown: true, quota: 10 }), "未知");
  assert.equal(formatQuota({ type: "Pro", quota: 10 }), "无限");
  assert.equal(formatQuota({ type: "Free", quota: -2 }), "0");
});

test("account presentation helpers preserve time, status, and endpoint contracts", () => {
  const now = Date.parse("2026-08-04T00:00:00Z");
  assert.equal(formatRelativeTime("2026-08-03T23:59:00Z", now), "可用");
  assert.equal(formatRelativeTime("2026-08-04T00:31:00Z", now), "31 分钟后");
  assert.equal(formatRelativeTime("not-a-date", now), "--");
  assert.equal(formatLastUsed("not-a-date"), "--");
  assert.equal(statusClass("正常"), "status-ok");
  assert.equal(statusClass("unknown"), "status-disabled");
  assert.equal(normalizeApiEndpoint("https://admin.example.test/"), "https://admin.example.test");
  assert.equal(normalizeApiEndpoint("http://user:pass@example.test"), "");
  assert.equal(normalizeApiEndpoint("javascript:alert(1)"), "");
});

