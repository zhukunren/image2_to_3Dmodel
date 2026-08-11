import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

try {
  const { build } = await import("vite");
  const { default: config } = await import("../vite.config.js");
  await build(config);
  console.log("Vite frontend build completed.");
} catch (error) {
  // Vite is intentionally optional for the standalone import-map runtime.
  // Keep the documented command useful in minimal/offline installs.
  if (error?.code !== "ERR_MODULE_NOT_FOUND" && !String(error?.message || "").includes("Cannot find package 'vite'")) {
    throw error;
  }
  console.warn("Vite is not installed; running the dependency-free frontend build.");
  await new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [fileURLToPath(new URL("./build-frontend.mjs", import.meta.url))], { stdio: "inherit" });
    child.on("error", reject);
    child.on("exit", (code) => code === 0 ? resolve() : reject(new Error(`frontend fallback exited with ${code}`)));
  });
}
