// T3 owns the remote conversation. The controller owns the machine and transport.
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { readFileSync, realpathSync } from "node:fs";
import { extname } from "node:path";
import { fileURLToPath } from "node:url";
import { effortLevels, makeBatch, maxJobs, readPlan, sizes, slotCeiling } from "./boat_batch.mjs";
import { localT3, runtimeModes } from "./boat_request.mjs";
import { connect, PanelError } from "./boat_rpc.mjs";

export const instructions = "For new Boat delegates use boat_fleet, then boat_fleet_status. Dispatch each returned delegate_task once from the original parent. Keep the plan for follow-ups. Wait for provisioning with boat_fleet_status and follow T3 completion instructions after dispatch. Use the linked environmentId and threadId with t3_thread_send or t3_thread_configure. Use boat_image for references. Leave VMs up across turns. When finished call boat_finish, confirm closed and use boat_results. Only send authorized files, never secrets.";

function describeTools() {
  const plan = { type: "string", pattern: "^[a-f0-9]{64}$" };
  // Existing batches must remain addressable after lowering the launch limit.
  const slot = { type: "integer", minimum: 1, maximum: slotCeiling };
  const slots = { type: "array", items: slot, minItems: 1, uniqueItems: true };
  const spec = (name, description, properties, required = ["plan"]) => ({
    name, description, inputSchema: { type: "object", additionalProperties: false, required, properties },
  });
  return [
    spec("boat_fleet", instructions + " Provisions one private VM per package immediately. Supply the current parentThreadId from orchestrator_capabilities. Select sourceRoot for a prepared folder, otherwise the parent project is used. Use empty for standalone tasks.", {
      parentThreadId: { type: "string" },
      sourceRoot: { type: "string", description: "Absolute folder for package files." },
      size: { type: "string", enum: sizes }, model: { type: "string" },
      effort: { type: "string", enum: effortLevels },
      workspace: { type: "string", enum: ["empty", "project"] },
      packages: { type: "array", minItems: 1, maxItems: maxJobs, items: {
        type: "object", required: ["task"], additionalProperties: false,
        properties: { task: { type: "string" }, paths: { type: "array", minItems: 1, items: { type: "string" } } },
      } },
    }, ["parentThreadId", "model", "packages"]),
    spec("boat_fleet_status", "List the plan's environments, thread IDs, exports and pending launches. Dispatch each returned entry once. Reuse the plan while machines start.", { plan, slots }),
    spec("boat_image", "Deliver local images directly to an existing guest conversation. Queue behind current work by default or steer the active run. No new VM.", {
      plan, slot, paths: { type: "array", minItems: 1, items: { type: "string", description: "Absolute image file path on the controller" } },
      message: { type: "string" }, delivery: { enum: ["queue", "steer"] },
    }, ["plan", "slot", "paths"]),
    spec("boat_finish", "Export and release completed slots. Omit slots to finish all. Active turns stay alive. Set cancel only to abandon work and discard unsaved changes on the selected machines.", {
      plan, slots, cancel: { type: "boolean" },
    }),
  ];
}

export const fleetTools = describeTools();

function controller(action, plan, args) {
  const script = fileURLToPath(new URL("./boat_fleet.py", import.meta.url));
  return new Promise((resolve, reject) => {
    const child = execFile("python3.13", ["-B", script, action, plan], { timeout: 180000 }, (error, stdout) => {
      try {
        if (error) throw error;
        const result = JSON.parse(stdout);
        if (result.error) reject(new PanelError(result.error));
        else resolve(result);
      } catch { reject(new PanelError("Check boat_fleet_status before retrying. Plan " + plan)); }
    });
    child.stdin.end(JSON.stringify(args));
  });
}

export function remoteTask(plan, data, item) {
  const { slot, environmentId, projectId } = item;
  const claude = data.model.startsWith("claude-");
  const options = claude ? {} : { serviceTier: "default" };
  if (data.effort) options[claude ? "effort" : "reasoningEffort"] = data.effort;
  return {
    clientRequestId: "native-boat-" + plan + "-" + slot,
    title: "Boat " + slot + "/" + data.packages.length,
    task: data.packages[slot - 1].task,
    interactionMode: "default", runtimeMode: "inherit", isolation: "shared", mode: "async",
    target: { environmentId, projectId, providerInstanceId: claude ? "claudeAgent" : "codex", model: data.model, options },
  };
}

export async function prepareFleet(args) {
  const { parentThreadId, model } = args;
  if (typeof model !== "string" || !/^(claude|gpt)-[a-z0-9.-]+$/.test(model))
    throw new PanelError("Use the guest model ID from boat_options or the linked T3 catalog.");
  const settings = { size: "default", workspace: "project", ...args };
  const runtimeMode = await localT3(async client => {
    const { thread } = await client.call("getThreadProjection", { threadId: parentThreadId, fields: [] });
    if (!runtimeModes.includes(thread.runtimeMode)) throw new PanelError("Unknown T3 runtime mode.");
    if (settings.workspace === "project") {
      const root = settings.sourceRoot || thread.worktreePath ||
        (await client.call("subscribeShell")).snapshot.projects.find(p => p.id === thread.projectId)?.workspaceRoot;
      if (!root) throw new PanelError("Provide the project sourceRoot.");
      settings.sourceRoot = realpathSync(root);
    }
    return thread.runtimeMode;
  });
  return makeBatch(settings, { parentThreadId, runtimeMode });
}

export async function fleetTool(name, args) {
  if (name === "boat_fleet") {
    const id = await prepareFleet(args);
    return { ...await controller("start", id, {}), next: "Use boat_fleet_status with this plan for native delegate_task arguments. Do not start another plan for the same wave." };
  }
  const data = readPlan(args.plan);
  if (!data.native) throw new PanelError("Expected a native fleet plan.");
  if (name === "boat_image") return controller("image", args.plan, { ...args, slots: [args.slot] });
  if (name === "boat_finish") {
    return { ...await controller(args.cancel ? "cancel" : "finish", args.plan, args),
      next: "Check boat_fleet_status for closure and notices. Then use boat_results." };
  }
  const status = await controller("status", args.plan, args);
  const ready = status.packages.filter(p => p.phase === "linked" && !p.threadId && !p.error);
  return { ...status, delegate_tasks: ready.map(item => remoteTask(args.plan, data, item)), next: instructions };
}

async function guest({ action, name, threadId, paths, message, delivery, ...connection }) {
  const client = await connect(connection);
  try {
    if (action === "project") {
      const { snapshot } = await client.call("subscribeShell");
      const project = snapshot.projects.find(p => p.title === name);
      if (!project) throw new PanelError("Guest workspace missing.");
      return { projectId: project.id };
    }
    const types = { ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif" };
    const attachments = [];
    for (const path of paths) {
      const mimeType = types[extname(path).toLowerCase()];
      if (!mimeType) throw new PanelError("Use PNG, JPEG, GIF or WebP images.");
      const data = readFileSync(path).toString("base64");
      attachments.push(await client.uploadImage({ data, mimeType }, AbortSignal.timeout(60000)));
    }
    const { thread } = await client.call("getThreadProjection", { threadId, fields: [] });
    const dispatchMode = !thread.activeRunId ? { type: "start_immediately" } :
      delivery === "steer" ? { type: "steer_active", targetRunId: thread.activeRunId } : { type: "queue_after_active" };
    const messageId = randomUUID();
    await client.call("dispatchCommand", {
      type: "message.dispatch", commandId: randomUUID(), threadId, messageId, text: message,
      createdBy: "agent", creationSource: "mcp", dispatchMode, attachments,
    });
    return { threadId, messageId, delivery: dispatchMode.type, images: attachments.length };
  } finally { client.close(); }
}

if (process.argv[2] === "guest") {
  try { console.log(JSON.stringify(await guest(JSON.parse(readFileSync(0, "utf8"))))); }
  catch (error) { console.log(JSON.stringify({error: error instanceof PanelError ? error.message : "Check guest and local image paths."})); }
}
