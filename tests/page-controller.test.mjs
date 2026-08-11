import test from "node:test";
import assert from "node:assert/strict";

import {
  createPageController,
} from "../src/pages/page-controller.js";
import {
  createAccountsPageController,
  createStudioPageController,
} from "../src/pages/index.js";

test("page controller mounts once and disposes its error boundary", async () => {
  let loads = 0;
  let installed = 0;
  let cleaned = 0;
  const controller = createPageController({
    id: "fixture",
    load: async () => {
      loads += 1;
      return { ready: true };
    },
    installBoundary: () => {
      installed += 1;
      return () => { cleaned += 1; };
    },
  });

  const first = controller.mount();
  assert.equal(first, controller.mount());
  assert.deepEqual(await first, { id: "fixture", result: { ready: true } });
  assert.equal(loads, 1);
  assert.equal(installed, 1);
  assert.equal(controller.mounted, true);

  controller.dispose();
  assert.equal(cleaned, 1);
  assert.equal(controller.mounted, false);
  await controller.mount();
  assert.equal(loads, 2);
  assert.equal(installed, 2);
});

test("studio and accounts pages expose stable controller ids", () => {
  const studio = createStudioPageController({ load: () => ({}) });
  const accounts = createAccountsPageController({ load: () => ({}) });
  assert.equal(studio.id, "studio");
  assert.equal(accounts.id, "accounts");
});

