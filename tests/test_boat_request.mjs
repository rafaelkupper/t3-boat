import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { tool } from "../bin/boat-mcp.mjs";
import { advertisedModels } from "../bin/boat_request.mjs";
import { makeBatch, readPlan, sizes } from "../bin/boat_batch.mjs";

const configuredJobs = Number(process.env.T3_BOAT_MAX_JOBS ?? 15);

test("discovery, invalid commands and help cannot launch any executable", () => {
  const root = mkdtempSync(join(tmpdir(), "boat-readonly-"));
  try {
    const input = [
      { id: 1, method: "initialize", params: { protocolVersion: "2025-06-18" } },
      { method: "notifications/initialized" },
      { id: 2, method: "tools/list" },
      { id: 3, method: "tools/call", params: { name: "boat_delegate", arguments: { request: "Discuss Boat" } } },
      { id: 4, method: "tools/call", params: { name: "boat_batch", arguments: {} } },
    ].map((m) => JSON.stringify({ jsonrpc: "2.0", ...m })).join("\n") + "\n";
    const result = spawnSync(process.execPath, [fileURLToPath(new URL("../bin/boat-mcp.mjs", import.meta.url))],
      { cwd: root, env: { HOME: root, PATH: root }, input, encoding: "utf8", timeout: 8000 });
    assert.equal(result.status, 0, result.stderr);
    const replies = result.stdout.trim().split("\n").map((s) => JSON.parse(s).result);
    assert.equal(replies[0].serverInfo.name, "boat");
    assert.deepEqual(replies[1].tools.map((t) => t.name), ["boat_fleet", "boat_fleet_status", "boat_image", "boat_finish",
      "boat_options", "boat_results"]);
    for (const result of replies.slice(2)) {
      assert.equal(result.isError, true);
      assert.equal(result.content[0].text, "Unknown Boat tool.");
    }
    assert.equal(replies.length, 4);
    assert.equal(replies[1].tools[0].inputSchema.properties.packages.maxItems, 15);
    assert.equal(replies[1].tools[1].inputSchema.properties.slots.items.maximum, 50);
    for (const limit of ["50", "3", "0", "51", "1.5", "03"]) {
      const child = spawnSync(process.execPath, [fileURLToPath(new URL("../bin/boat-mcp.mjs", import.meta.url))],
        {env: {HOME:root, PATH:root, T3_BOAT_MAX_JOBS:limit}, input, encoding:"utf8", timeout:8000});
      if (limit === "50" || limit === "3") {
        assert.equal(child.status, 0, child.stderr);
        assert.equal(JSON.parse(child.stdout.split("\n")[1]).result.tools[0].inputSchema.properties.packages.maxItems, Number(limit));
      } else assert.match(child.stderr, /T3_BOAT_MAX_JOBS/);
    }
    assert.deepEqual(readdirSync(root), []);
  } finally { rmSync(root, { recursive: true }); }
});

test("the catalog excludes unrelated providers, disabled entries, aliases and duplicate models", () => {
  const entry = (driver, slug, enabled = true) => ({ driver, enabled, models: [{slug}] });
  const models = advertisedModels({ providers: [
    entry("codex", "gpt-6.2-sol"), entry("codex", "gpt-6.2-sol"), entry("codex", "gpt-other", false),
    entry("claudeAgent", "claude-sonnet-4-6"), entry("acpRegistry", "gpt-other"),
    entry("claudeAgent", "gpt-wrong"), entry("codex", "default"),
  ] });
  assert.deepEqual(models, { codex: ["gpt-6.2-sol"], claudeAgent: ["claude-sonnet-4-6"] });
});

test("options describe only the native workflow", async () => {
  const models = { claudeAgent: ["claude-sonnet-5-6"], codex: ["gpt-6.3-astra"] };
  const result = await tool("boat_options", {}, async () => models);
  assert.equal(result.defaultSize, "default");
  assert.deepEqual(result.sizes, ["small", "default", "large"]);
  assert.equal(result.batch.maxHours, 24);
  assert.equal(result.batch.maxJobs, configuredJobs);
  assert.equal(result.legacy, undefined);
  assert.match(result.instructions, /boat_fleet/);
  assert.doesNotMatch(result.instructions, /:collect|boat_delegate|boat_batch/);
});

test("native plans preserve per-slot briefs, paths, limits and independent waves", async t => {
  const home = mkdtempSync(join(tmpdir(), "boat-native-"));
  const saved = process.env.HOME;
  t.after(() => {
    if (saved === undefined) delete process.env.HOME;
    else process.env.HOME = saved;
    rmSync(home, { recursive: true });
  });
  process.env.HOME = home;
  const packages = Array.from({length: configuredJobs}, (_, i) => ({task: "part " + i, paths: ["new.png"]}));
  const native = { parentThreadId: "parent", runtimeMode: "full-access" };
  const settings = { model: "claude-opus-5-6", workspace: "project", size: "default", effort: "xhigh", packages };
  for (const change of [
    { packages: [] }, { packages: [...packages, packages[0]] }, { packages: [{ task: " " }] },
    { size: "xlarge" }, { effort: "invalid" }, { sourceRoot: "relative" },
    { packages: [{ task: "hello", paths: ["../outside"] }] },
    { packages: [{ task: "hello", paths: [".git"] }] },
  ]) assert.throws(() => makeBatch({...settings, ...change}, native));
  for (const size of sizes) {
    const id = makeBatch({...settings, size}, native);
    assert.deepEqual(readPlan(id).packages, packages);
    assert.deepEqual(readPlan(id).native, native);
    assert.notEqual(id, makeBatch({...settings, size}, native));
  }
  const plan = makeBatch({...settings, workspace: "empty", packages: [{task:"Think"}]}, native);
  const results = await tool("boat_results", { plan });
  assert.equal(results.ready, false);
  assert.equal(results.packages[0].phase, "missing");
});
