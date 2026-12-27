#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline";
import { machines, maxJobs, readPlan, sizes } from "./boat_batch.mjs";
import { fleetTools, fleetTool, instructions } from "./boat_fleet.mjs";
import { modelCatalog } from "./boat_request.mjs";
import { PanelError } from "./boat_rpc.mjs";

const tools = [
  ...fleetTools,
  {
    name: "boat_options",
    description: "List Boat VM sizes, model choices and dispatch options from local T3. No VM, provider refresh or Boat call.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
  },
  {
    name: "boat_results",
    description: "Inspect a boat_fleet plan by ID and combine completed patches locally against their common base. Review any conflicts, integrate and run relevant tests yourself. Never changes the project checkout.",
    inputSchema: {
      type: "object", required: ["plan"], additionalProperties: false,
      properties: { plan: { type: "string", pattern: "^[a-f0-9]{64}$" } },
    },
  },
].map(tool => ({ ...tool, annotations: { readOnlyHint: tool.name === "boat_options", openWorldHint: false } }));

export async function tool(name, args, catalog = modelCatalog) {
  if (fleetTools.some(t => t.name === name)) return fleetTool(name, args);
  if (name === "boat_options") {
    const models = await catalog();
    const preferred = {
      claude: models.claudeAgent.find(m => m.startsWith("claude-sonnet-")) ?? models.claudeAgent[0],
      codex: models.codex[0],
    };
    return { instructions, sizes, machines, defaultSize: "default", defaults: preferred, models,
      batch: { maxJobs, maxHours: 24, workspace: "Choose empty or project. Optional sourceRoot and per-package paths. Use a new plan for each wave." },
      workspace: "Plain briefs use current working files. Use project for file inputs, empty for standalone tasks. Forward references as files or images on the child.",
      availability: "Local T3 model catalog. Boat checks size and included compute at launch. Model access depends on the guest subscription." };
  }
  if (name === "boat_results") {
    const plan = readPlan(args.plan);
    const script = fileURLToPath(new URL("./boat_results.py", import.meta.url));
    try {
      return JSON.parse(execFileSync("python3.13", ["-B", script, args.plan, String(plan.packages.length)], {
        timeout: 120000, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"],
      }));
    } catch { throw new PanelError("Cannot read the local Boat results. Check the plan and job receipts."); }
  }
  throw new PanelError("Unknown Boat tool.");
}

function answer(id, fields) {
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, ...fields }) + "\n");
}

async function handle(line) {
  let frame;
  try { frame = JSON.parse(line); } catch { return answer(null, { error: { code: -32700, message: "Invalid JSON" } }); }
  const { id, method, params = {} } = frame ?? {};
  if (id === undefined) return;
  if (method === "initialize") {
    return answer(id, { result: {
      protocolVersion: params.protocolVersion, capabilities: { tools: {} },
      serverInfo: { name: "boat", version: "1.0.0" }, instructions,
    } });
  }
  if (method === "ping") return answer(id, { result: {} });
  if (method === "tools/list") return answer(id, { result: { tools } });
  if (method !== "tools/call") return answer(id, { error: { code: -32601, message: "Unknown method" } });
  try {
    const result = await tool(params.name, params.arguments ?? {});
    answer(id, { result: { content: [{ type: "text", text: JSON.stringify(result) }], structuredContent: result } });
  } catch (error) {
    const text = error instanceof PanelError ? error.message : "Could not read the local T3 catalog.";
    answer(id, { result: { isError: true, content: [{ type: "text", text }] } });
  }
}

if (import.meta.main) {
  for await (const line of createInterface({ input: process.stdin })) await handle(line);
}
