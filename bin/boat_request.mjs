import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { connect, PanelError } from "./boat_rpc.mjs";

export const runtimeModes = ["approval-required", "auto-accept-edits", "auto", "full-access"];
function requireThat(condition, message) {
  if (!condition) throw new PanelError(message);
}

export async function localT3(action) {
  const home = process.env.T3CODE_HOME || join(homedir(), ".t3");
  const { port } = JSON.parse(readFileSync(join(home, "userdata/server-runtime.json"), "utf8"));
  requireThat(Number.isInteger(port) && port > 0 && port <= 65535, "Invalid local T3 port.");
  const session = (...args) => execFileSync("t3", ["auth", "session", ...args], {
    encoding: "utf8", timeout: 15000, stdio: ["ignore", "pipe", "ignore"],
  });
  const auth = JSON.parse(session("issue", "--scope", "orchestration:read", "--ttl", "90s", "--json"));
  let client;
  try {
    const response = await fetch("http://127.0.0.1:" + port + "/api/auth/websocket-ticket", {
      method: "POST", redirect: "error", signal: AbortSignal.timeout(10000),
      headers: { Authorization: "Bearer " + auth.token },
    });
    if (!response.ok) throw new PanelError("T3 refused the local read-only ticket.");
    client = await connect({ port, ticket: (await response.json()).ticket });
    return await action(client);
  } finally {
    client?.close();
    session("revoke", auth.sessionId);
  }
}

export function advertisedModels(config) {
  const models = { codex: [], claudeAgent: [] };
  for (const p of config.providers) {
    if (!p.enabled || !Object.hasOwn(models, p.driver)) continue;
    for (const { slug } of p.models) {
      if (typeof slug !== "string" || !/^(gpt|claude)-[a-z0-9][a-z0-9.-]*$/.test(slug)) continue;
      if (slug.startsWith("claude-") !== (p.driver === "claudeAgent")) continue;
      if (!models[p.driver].includes(slug)) models[p.driver].push(slug);
    }
  }
  return models;
}

// The full configuration can exceed the client's message limit after many
// workspace scans. Read the first compact snapshot, then close the session.
async function cachedModels(client) {
  const { config } = await client.call("subscribeServerConfig", {
    workspaceSnapshotsOnDemand: true, providerCatalogsOnDemand: true, providerCatalogDigests: true,
    omitKeybindings: true, modelCapabilityProfiles: true,
  });
  return advertisedModels(config);
}

export const modelCatalog = () => localT3(cachedModels);
