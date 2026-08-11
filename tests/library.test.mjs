import test from "node:test";
import assert from "node:assert/strict";

import {
  filterLibraryItems,
  isLibraryItemOwnedBy,
  libraryOwnerKey,
  mergeLibraryItems,
  normalizeRemoteWork,
} from "../src/library.js";

test("library data is tenant scoped and remote works normalize to local entries", () => {
  assert.equal(libraryOwnerKey({ id: "user-a" }), "user:user-a");
  assert.equal(libraryOwnerKey({ email: "Owner@Example.test" }), "email:owner@example.test");
  const remote = normalizeRemoteWork({
    id: "work-1",
    asset_id: "asset-1",
    title: "Remote work",
    favorite: true,
    created_at: "2026-08-01T00:00:00Z",
    metadata: { downloaded_at: "2026-08-01T01:00:00Z" },
  }, "user:user-a");
  assert.equal(remote.src, "/api/assets/asset-1/content");
  assert.equal(remote.ownerKey, "user:user-a");
  assert.equal(remote.favorite, true);
  assert.equal(remote.downloadedAt, "2026-08-01T01:00:00Z");
  assert.equal(isLibraryItemOwnedBy(remote, "user:user-a"), true);
  assert.equal(isLibraryItemOwnedBy(remote, "user:user-b"), false);
});

test("library merge preserves local download state and view filters", () => {
  const remote = normalizeRemoteWork({ id: "work-1", title: "Updated title", created_at: "2026-08-02T00:00:00Z" }, "anonymous");
  const merged = mergeLibraryItems(
    [{ id: "work-1", serverWorkId: "work-1", label: "Local title", downloadedAt: "2026-08-02T01:00:00Z" }],
    [remote],
  );
  assert.equal(merged.length, 1);
  assert.equal(merged[0].label, "Local title");
  assert.equal(merged[0].downloadedAt, "2026-08-02T01:00:00Z");
  assert.equal(filterLibraryItems([{ favorite: true }, { favorite: false }], "favorites").length, 1);
  assert.equal(filterLibraryItems([{ downloadedAt: "" }, { downloadedAt: "2026-08-02T01:00:00Z" }], "downloads").length, 1);
});
