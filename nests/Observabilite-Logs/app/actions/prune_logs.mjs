import { execFileSync } from "node:child_process";

let raw = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) {
  raw += chunk;
}
let params = {};
try {
  params = raw.trim() ? JSON.parse(raw) : {};
} catch {
  params = {};
}
const keepLive = Number.isInteger(params.keep_live) ? params.keep_live : 12;
const mode = params.mode === "status" ? "status" : "prune";
const args = ["-B", "nests/Observabilite-Logs/content/log_maintenance.py", mode];
if (mode === "prune") {
  args.push("--keep-live", String(Math.max(3, keepLive)));
}

try {
  const out = execFileSync("python", args, {
    cwd: process.cwd(),
    encoding: "utf8",
    timeout: 25000,
  });
  process.stdout.write(out);
} catch (err) {
  process.exitCode = 1;
  process.stderr.write(String(err?.stderr || err?.message || err));
}
