import { execFileSync } from "node:child_process";

const ALLOWED_MODES = new Set(["status", "clean-tests", "clean-runtime", "prune"]);

function fail(message) {
  process.exitCode = 1;
  process.stderr.write(JSON.stringify({ ok: false, error: message }) + "\n");
}

let raw = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) {
  raw += chunk;
}

if (!raw.trim()) {
  fail("Entree JSON vide : un objet avec un champ 'mode' explicite est requis.");
} else {
  let params;
  try {
    params = JSON.parse(raw);
  } catch (err) {
    fail(`Entree JSON invalide : ${err?.message || err}`);
    params = null;
  }

  if (params !== null) {
    if (typeof params !== "object" || Array.isArray(params)) {
      fail("Entree JSON invalide : un objet JSON est attendu.");
    } else if (typeof params.mode !== "string" || !ALLOWED_MODES.has(params.mode)) {
      fail(
        `Mode refuse (${String(params.mode)}). Modes autorises : ${Array.from(ALLOWED_MODES).join(", ")}.`
      );
    } else {
      const mode = params.mode;
      const args = ["-B", "nests/Observabilite-Logs/content/log_maintenance.py", mode];

      if (mode === "prune") {
        const keepLive = Number.isInteger(params.keep_live) ? params.keep_live : 12;
        args.push("--keep-live", String(Math.max(10, keepLive)));
      }
      if (params.dry_run === true && mode !== "status") {
        args.push("--dry-run");
      }

      try {
        const out = execFileSync("python", args, {
          cwd: process.cwd(),
          encoding: "utf8",
          timeout: 25000,
        });
        process.stdout.write(out);
      } catch (err) {
        fail(String(err?.stderr || err?.message || err));
      }
    }
  }
}
