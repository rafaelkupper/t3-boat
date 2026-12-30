import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { remoteTask } from "../bin/boat_fleet.mjs";

test("native tasks carry the real remote model and the unchanged brief", () => {
  const packages = Array.from({length:50}, (_, i) => ({task: "package " + (i + 1)}));
  const data = {model:"claude-opus-5-6", effort:"xhigh", packages};
  const calls = packages.map((_,i) => remoteTask("a".repeat(64), data,
    {slot:i+1, environmentId:"guest"+i, projectId:"work"}));
  assert.equal(new Set(calls.map(c => c.clientRequestId)).size,50);
  assert.equal(calls[11].runtimeMode,"inherit");
  assert.equal(calls[11].task,"package 12");
  assert.deepEqual(calls[11].target,{environmentId:"guest11", projectId:"work",
    providerInstanceId:"claudeAgent", model:data.model, options:{effort:"xhigh"}});
  const codex = remoteTask("a".repeat(64), {...data, model:"gpt-6.2-sol"},
    {slot:1, environmentId:"guest0", projectId:"work"});
  assert.equal(codex.target.providerInstanceId,"codex");
  assert.deepEqual(codex.target.options,{serviceTier:"default",reasoningEffort:"xhigh"});
  assert.equal(codex.clientRequestId,calls[0].clientRequestId);
});

test("the public MCP entry point reads native receipts through the Python controller", () => {
  const home = mkdtempSync(join(tmpdir(), "boat-status-"));
  const digest = raw => createHash("sha256").update(raw).digest("hex");
  try {
    const root = join(home, ".local/state/t3-boat");
    const raw = JSON.stringify({model: "gpt-6.2-sol", packages: [{task:"fixture"}], native:{runtimeMode:"full-access"}});
    const plan = digest(raw);
    mkdirSync(join(root,"plans"), {recursive:true});
    writeFileSync(join(root,"plans",plan),raw);
    const key = digest("fleet:" + plan + ":1").slice(0,32);
    const dir = join(root,"jobs",key);
    mkdirSync(dir, {recursive:true});
    writeFileSync(join(dir,"job.json"),JSON.stringify({
      key, mode:"fleet", model:"gpt-6.2-sol", ttl:86400, phase:"closed", outcome:"completed",
      profile:{name:"fixture",id:"fake",version:2,credential:"chatgpt-subscription",provider:"codex"},
    }));
    const request = {jsonrpc:"2.0",id:1,method:"tools/call",params:{name:"boat_fleet_status",arguments:{plan}}};
    const result = spawnSync(process.execPath, [fileURLToPath(new URL("../bin/boat-mcp.mjs",import.meta.url))], {
      env:{HOME:home,PATH:process.env.PATH}, encoding:"utf8", input:JSON.stringify(request)+"\n", timeout:10000,
    });
    assert.equal(result.status,0,result.stderr);
    const value = JSON.parse(result.stdout).result.structuredContent;
    assert.equal(value.packages[0].phase,"closed");
    assert.equal(value.packages[0].outcome,"completed");
    assert.deepEqual(value.delegate_tasks,[]);
  } finally { rmSync(home,{recursive:true,force:true}); }
});
