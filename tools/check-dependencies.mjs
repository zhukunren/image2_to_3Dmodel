import { readFile } from "node:fs/promises";

const packageJson = JSON.parse(await readFile(new URL("../package.json", import.meta.url), "utf8"));
const lockJson = JSON.parse(await readFile(new URL("../package-lock.json", import.meta.url), "utf8"));
const expected = packageJson.devDependencies?.vite;
const lockedRoot = lockJson.packages?.[""]?.devDependencies?.vite;
const lockedPackage = lockJson.packages?.["node_modules/vite"];

if (!expected || expected.startsWith("^") || expected.startsWith("~")) {
  throw new Error("Vite must use an exact pinned version in package.json");
}
if (lockedRoot !== expected || lockedPackage?.version !== expected) {
  throw new Error(`package-lock.json does not pin Vite to ${expected}`);
}

console.log(`Dependency lock verified: Vite ${expected}`);
