// T3 v2 WebSocket commands through the private loopback tunnel.
import { randomUUID } from "node:crypto";
import { once } from "node:events";

export class PanelError extends Error {}

export async function connect({ port, ticket }) {
  if (!Number.isInteger(port) || port < 1 || port > 65535 || !ticket) throw new PanelError("Bad tunnel.");
  const ws = new WebSocket(
    "ws://127.0.0.1:" + port + "/ws?orchestrationProtocol=2&wsTicket=" + encodeURIComponent(ticket),
  );
  const pending = new Map();
  const failure = new PanelError("Lost the guest connection. Collect or cancel the job in the parent.");
  const disconnected = new AbortController();
  const stop = () => {
    disconnected.abort(failure);
    for (const p of pending.values()) p.fail();
    ws.close();
  };
  ws.onclose = stop;
  ws.onerror = stop;
  const write = (frame) => ws.send(JSON.stringify(frame));
  ws.onmessage = (event) => {
    try {
      for (const message of [JSON.parse(event.data)].flat()) {
        if (message._tag === "Ping") write({ _tag: "Pong" });
        const p = pending.get(message.requestId);
        if (message._tag === "Chunk") {
          write({ _tag: "Ack", requestId: message.requestId });
          p?.ok(message.values[0]);
        } else if (message._tag === "Exit") {
          if (message.exit._tag === "Success") p?.ok(message.exit.value);
          else p?.fail();
        }
      }
    } catch {
      stop();
    }
  };
  try {
    await once(ws, "open", { signal: AbortSignal.any([disconnected.signal, AbortSignal.timeout(15000)]) });
  } catch {
    stop();
    throw failure;
  }
  let next = 0;
  return {
    signal: disconnected.signal,
    close: stop,
    async uploadImage({ data, mimeType }, signal) {
      const body = Buffer.from(data, "base64");
      const name = randomUUID() + "." + mimeType.split("/")[1];
      const meta = { type: "image", mimeType, name, sizeBytes: body.length };
      const { attachmentId, relativeUrl } = await this.call("attachments.createUploadUrl", meta);
      if (!/^\/api\/attachments\/upload\/[\w.-]+$/.test(relativeUrl)) throw new PanelError("Invalid attachment URL.");
      const response = await fetch("http://127.0.0.1:" + port + relativeUrl, {
        method: "POST", body, headers: { "Content-Type": mimeType }, redirect: "error", signal,
      });
      if (!response.ok) throw new PanelError("T3 could not store the reference image.");
      return { ...meta, id: attachmentId };
    },
    async call(method, payload = {}, timeoutMs = 60000) {
      const tag = method === "attachments.createUploadUrl" || method.startsWith("server.") || method === "subscribeServerConfig"
        ? method : "orchestration." + method;
      disconnected.signal.throwIfAborted();
      const id = String(++next);
      let timeout;
      try {
        return await new Promise((resolve, reject) => {
          const fail = () =>
            reject(
              new PanelError("Guest T3 could not confirm " + method + ". Check the job before retrying."),
            );
          timeout = setTimeout(fail, timeoutMs);
          pending.set(id, { ok: resolve, fail });
          write({ _tag: "Request", id, tag, payload, headers: [] });
        });
      } finally {
        clearTimeout(timeout);
        pending.delete(id);
      }
    },
  };
}
