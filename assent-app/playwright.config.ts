import { defineConfig, devices } from "@playwright/test";
import { mkdirSync, mkdtempSync, readFileSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";
import { fileURLToPath } from "url";

// One local run of the whole signing path: a throwaway Etch server (fresh SQLite file and
// ciphertext folder) behind the Vite dev server, driven by Chromium. Nothing leaves the machine.
const API_PORT = 8199;
const WEB_PORT = 5199;
const scratch = mkdtempSync(join(tmpdir(), "assent-e2e-"));
mkdirSync(join(scratch, "documents"));
const repo = fileURLToPath(new URL("..", import.meta.url));
const python = process.env.ETCH_PYTHON ?? "python";
// The pages run behind the same Content-Security-Policy Caddy sends in production.
const caddy = readFileSync(join(repo, "deploy", "Caddyfile.assent"), "utf8");
const csp = caddy.match(/\(assent_csp\) \{\s*header Content-Security-Policy "([^"]+)"/)?.[1];
if (!csp) throw new Error("no Content-Security-Policy in the (assent_csp) snippet of deploy/Caddyfile.assent");
process.env.ASSENT_CSP = csp; // for the header test in e2e/signing.spec.ts

export default defineConfig({
  testDir: "e2e",
  timeout: 90_000,
  // A stamp is a real write to the local chain; on a busy machine it can take a few seconds.
  expect: { timeout: 15_000 },
  retries: 0,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: `http://localhost:${WEB_PORT}`,
    ...devices["Desktop Chrome"],
    acceptDownloads: true,
  },
  webServer: [
    {
      command: `${python} -m uvicorn etch.server:app --port ${API_PORT} --workers 1`,
      cwd: repo,
      url: `http://localhost:${API_PORT}/health`,
      reuseExistingServer: false,
      env: {
        ETCH_DATABASE_URL: `sqlite+aiosqlite:///${join(scratch, "etch.db")}`,
        ETCH_ASSENT_DOC_DIR: join(scratch, "documents"),
        ETCH_LOG_LEVEL: "WARNING",
      },
    },
    {
      // The production bundle, not the dev server: Vite's first-load dependency reload would drop
      // the PDF that Home hands to Sign in memory. Base "/" so the SPA answers every route, as Caddy
      // does (/assent/*, /sign/*, /verify/*); built into the scratch folder, never ../site/assent.
      command:
        `npx vite build --base / --outDir ${join(scratch, "web")} --emptyOutDir --logLevel warn && ` +
        `npx vite preview --base / --outDir ${join(scratch, "web")} --port ${WEB_PORT} --strictPort`,
      url: `http://localhost:${WEB_PORT}/`,
      reuseExistingServer: false,
      timeout: 180_000,
      env: { ETCH_API_PROXY: `http://localhost:${API_PORT}`, ASSENT_CSP: csp },
    },
  ],
});
