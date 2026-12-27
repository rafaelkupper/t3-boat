// Deterministic ACP actors for two isolated loopback T3 servers. No model or Boat account.
import { randomUUID } from "node:crypto";
import { writeFileSync, existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { createInterface } from "node:readline";
const home = process.env.HOME;
const side = process.argv[2];
if (!existsSync(join(home, ".boat-test-home"))) throw new Error("Missing disposable home.");
const models = { currentModelId: "fixture", availableModels: [{ modelId: "fixture", name: "Fixture" }] };
if (side === "native-guest") models.availableModels.push({ modelId: "second", name: "Second" });
const send = (msg) => process.stdout.write(JSON.stringify({ jsonrpc: "2.0", ...msg }) + "\n");

async function delegate() {
  const endpoint = new URL(process.env.T3_ACP_MCP_ENDPOINT);
  if (endpoint.hostname !== "127.0.0.1" || endpoint.port !== process.env.BOAT_TEST_PORT)
    throw new Error("Unexpected MCP host.");
  let session;
  let next = 0;
  async function call(method, params) {
    const response = await fetch(endpoint, {
      method: "POST",
      redirect: "error",
      headers: {
        authorization: process.env.T3_ACP_MCP_AUTHORIZATION,
        accept: "application/json, text/event-stream",
        "content-type": "application/json",
        ...(session ? { "mcp-session-id": session } : {}),
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        method,
        params,
        ...(method.startsWith("notifications/") ? {} : { id: ++next }),
      }),
    });
    if (!response.ok) throw new Error("Fixture MCP failed");
    session = response.headers.get("mcp-session-id") ?? session;
    const body = await response.text();
    if (!body) return;
    const json = body.startsWith("{")
      ? body
      : body
          .split(/\r?\n/)
          .find((line) => line.startsWith("data:"))
          .slice(5);
    const { result } = JSON.parse(json);
    if (!result || result.isError) throw new Error(result?.content?.[0]?.text || "Fixture request failed");
    if (method !== "tools/call") return result;
    return result.structuredContent ?? JSON.parse(result.content[0].text);
  }
  await call("initialize", {
    protocolVersion: "2025-06-18",
    capabilities: {},
    clientInfo: { name: "fixture", version: "1" },
  });
  await call("notifications/initialized", {});
  const request = JSON.parse(readFileSync(join(home, "request"), "utf8"));
  const result = await call("tools/call", request);
  writeFileSync(join(home, "response"), JSON.stringify(result));
}

for await (const line of createInterface({ input: process.stdin })) {
  const { id, method, params } = JSON.parse(line);
  if (!method) continue;
  const respond = (answer) => send({ id, result: answer });
  const sessionId = params?.sessionId;
  const reply = (text) => {
    send({
      method: "session/update",
      params: {
        sessionId,
        update: {
          sessionUpdate: "agent_message_chunk",
          content: { type: "text", text },
        },
      },
    });
    respond({ stopReason: "end_turn" });
  };
  if (method === "initialize") {
    respond({
      protocolVersion: 1,
      agentCapabilities: { loadSession: true, ...(side === "native-guest" && { promptCapabilities: { image: true } }) },
      authMethods: [],
      agentInfo: { name: "Fixture", version: "1" },
    });
  } else if (method === "session/new") {
    const created = randomUUID();
    respond({ sessionId: created, models });
    send({
      method: "session/update",
      params: {
        sessionId: created,
        update: { sessionUpdate: "available_commands_update", availableCommands: [] },
      },
    });
    if (!process.env.T3CODE_THREAD_ID) writeFileSync(join(home, "models-ready"), "ok");
  } else if (method === "session/load" || method === "session/resume") {
    respond({ models });
  } else if (method === "session/prompt") {
    const input = params.prompt.map((p) => p.text).join("");
    if (side === "native") {
      if (input.includes("NATIVE_CALL") && existsSync(join(home, "request")) && !existsSync(join(home, "response"))) {
        try { await delegate(); }
        catch (error) { writeFileSync(join(home, "response"), JSON.stringify({ failure: error.message })); }
      }
      reply("Ready.");
      continue;
    }
    if (side === "native-guest" && params.prompt.some(p => p.type === "image" && p.data === "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")) {
      reply("GUEST_IMAGE_BYTES_VERIFIED");
      continue;
    }
    if (input.includes("LIVE_CORRECTION")) { reply("STEER_RECEIVED"); continue; }
    if (input.includes("BUSY_FIXTURE")) { setTimeout(() => reply("Ended"), 12000); continue; }
    if (input.includes("CHECK_GUEST")) {
      reply("HELLO_FROM_GUEST");
    } else {
      reply("FOLLOW_UP_RECEIVED");
    }
  } else if (id !== undefined) {
    respond({});
  }
}
