#!/usr/bin/env node
// Runs Novex through uv, so `npx github:OTE22/Novex` works like other agent CLIs. uv keeps a cached copy,
// so later runs start quickly. Set NOVEX_SOURCE to run another fork, tag or a local checkout.
"use strict";
const { spawnSync } = require("node:child_process");

const source = process.env.NOVEX_SOURCE || "git+https://github.com/OTE22/Novex.git";
const found = spawnSync("uv", ["--version"], { stdio: "ignore" });
if (found.error || found.status !== 0) {
  console.error("Novex needs uv (the Python package runner). Install it, open a new terminal and run this again:");
  console.error(process.platform === "win32"
    ? '  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"'
    : "  curl -LsSf https://astral.sh/uv/install.sh | sh");
  process.exit(1);
}
const result = spawnSync("uv", ["tool", "run", "--python", "3.12", "--from", source, "novex", ...process.argv.slice(2)],
                         { stdio: "inherit" });
process.exit(result.status === null ? 1 : result.status);
