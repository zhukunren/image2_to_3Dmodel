import { createReadStream, existsSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, normalize, relative, resolve } from "node:path";

const root = resolve(process.cwd());
const host = process.env.HOST || "127.0.0.1";
const port = Number(process.env.PORT || 4173);
const frontendRoot = resolve(root, "src");
const threeBuildRoot = resolve(root, "node_modules/three/build");
const threeAddonsRoot = resolve(root, "node_modules/three/examples/jsm");

const mimeTypes = {
  ".css": "text/css; charset=utf-8",
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".webp": "image/webp",
};

function isWithin(parent, candidate) {
  const rel = relative(parent, candidate);
  return rel === "" || (rel !== ".." && !rel.startsWith(`..${process.platform === "win32" ? "\\" : "/"}`) && !rel.startsWith("/"));
}

createServer((request, response) => {
  let requestPath;
  try {
    requestPath = decodeURIComponent((request.url || "/").split("?")[0]);
  } catch {
    response.writeHead(400).end("Invalid URL");
    return;
  }
  let filePath = null;
  if (requestPath === "/" || requestPath === "/index.html") {
    filePath = resolve(root, "index.html");
  } else if (requestPath === "/accounts.html" || requestPath === "/styles.css") {
    filePath = resolve(root, requestPath.slice(1));
  } else if (requestPath.startsWith("/src/")) {
    filePath = normalize(join(frontendRoot, requestPath.slice("/src/".length)));
  } else if (requestPath === "/vendor/three/three.module.js") {
    filePath = resolve(threeBuildRoot, "three.module.js");
  } else if (requestPath.startsWith("/vendor/three/addons/")) {
    filePath = normalize(join(threeAddonsRoot, requestPath.slice("/vendor/three/addons/".length)));
  }

  const allowedRoot = requestPath.startsWith("/src/")
    ? frontendRoot
    : requestPath.startsWith("/vendor/three/addons/")
      ? threeAddonsRoot
      : requestPath.startsWith("/vendor/three/")
        ? threeBuildRoot
        : root;
  if (!filePath || !isWithin(allowedRoot, filePath)) {
    response.writeHead(403).end("Forbidden");
    return;
  }

  if (!existsSync(filePath) || !statSync(filePath).isFile()) {
    response.writeHead(404).end("Not found");
    return;
  }

  response.writeHead(200, {
    "Content-Type": mimeTypes[extname(filePath)] || "application/octet-stream",
    "Cache-Control": "no-store",
  });
  createReadStream(filePath).pipe(response);
}).listen(port, host, () => {
  console.log(`IMAGE2 Studio available at http://${host}:${port}`);
});
