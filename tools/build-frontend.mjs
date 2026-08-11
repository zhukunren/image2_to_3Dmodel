import { cp, mkdir, rm } from "node:fs/promises";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const output = join(root, "dist");

// This is a dependency-free, allowlisted build for environments where Vite is
// not installed. It preserves the import-map runtime contract and never
// exposes the project root as a static directory.
await rm(output, { recursive: true, force: true });
await mkdir(output, { recursive: true });
for (const file of ["index.html", "accounts.html", "styles.css"]) {
  await cp(join(root, file), join(output, file));
}
await cp(join(root, "src"), join(output, "src"), { recursive: true });
await mkdir(join(output, "vendor", "three"), { recursive: true });
await cp(join(root, "node_modules", "three", "build"), join(output, "vendor", "three"), { recursive: true });
await cp(join(root, "node_modules", "three", "examples", "jsm"), join(output, "vendor", "three", "addons"), { recursive: true });
console.log(`Frontend build written to ${output}`);
