import { execSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(__dirname, "..");
const staticAssetsDir = path.resolve(frontendDir, "../static/assets");

function runBuild() {
  execSync("npm run build:raw", { cwd: frontendDir, stdio: "inherit" });
}

function clearCaches() {
  const dirs = [
    path.join(frontendDir, "node_modules", ".vite"),
    path.join(frontendDir, "node_modules", ".tmp"),
    staticAssetsDir,
  ];
  for (const dir of dirs) {
    if (fs.existsSync(dir)) {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }
}

try {
  runBuild();
} catch (err) {
  console.error(
    "\n[SYSTEM] Immune system activated: Clearing cache and retrying..."
  );
  clearCaches();
  try {
    runBuild();
  } catch (retryErr) {
    console.error("[ERROR] Resilient build failed after cache clear.");
    process.exit(1);
  }
}
