import { defineConfig } from "vite";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const root = dirname(fileURLToPath(import.meta.url));

// Optional Vite path for deployments that install Vite. The default browser
// path still uses the existing import map and the dependency-free build script.
export default defineConfig({
  root,
  publicDir: false,
  resolve: {
    // Keep the longer prefix first. Otherwise Vite resolves
    // `three/addons/*` as a child of `three.module.js` on Windows.
    alias: [
      { find: /^three\/addons/, replacement: resolve(root, "node_modules/three/examples/jsm") },
      { find: /^three$/, replacement: resolve(root, "node_modules/three/build/three.module.js") },
    ],
  },
  build: {
    outDir: resolve(root, "dist"),
    emptyOutDir: true,
    rollupOptions: {
      input: {
        studio: resolve(root, "index.html"),
        accounts: resolve(root, "accounts.html"),
      },
      output: {
        // Three.js is loaded only by the lazy 3D viewer. Keep its core in a
        // separately cacheable vendor chunk so the viewer adapter remains
        // small and unrelated Studio routes do not redownload it.
        manualChunks(id) {
          const normalized = String(id).replaceAll("\\", "/");
          return normalized.endsWith("/node_modules/three/build/three.module.js")
            ? "three-runtime"
            : undefined;
        },
      },
    },
  },
});
