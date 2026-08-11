import { readdir } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const ignored = new Set(["node_modules", "dist", ".git", ".image2-data", ".cutout-data"]);

async function collect(directory) {
  const entries = await readdir(directory, { withFileTypes: true });
  const files = [];
  for (const entry of entries) {
    if (entry.isDirectory()) {
      if (!ignored.has(entry.name)) files.push(...await collect(join(directory, entry.name)));
    } else if (entry.isFile() && entry.name.endsWith(".js")) {
      files.push(join(directory, entry.name));
    }
  }
  return files;
}

const files = (await collect(join(root, "src"))).sort();
let failed = false;
for (const file of files) {
  const result = spawnSync(process.execPath, ["--check", file], { stdio: "inherit" });
  if (result.status !== 0) {
    failed = true;
    console.error(`JavaScript syntax check failed: ${relative(root, file)}`);
  }
}
if (failed) process.exitCode = 1;
else console.log(`Checked ${files.length} frontend modules.`);
