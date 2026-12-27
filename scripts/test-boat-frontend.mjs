import { chromium } from "playwright";
import { createInterface } from "node:readline";
import assert from "node:assert/strict";

const input = createInterface({ input: process.stdin });
const lines = input[Symbol.asyncIterator]();
const { base, parent, primary, guest, token } = JSON.parse((await lines.next()).value);
const browser = await chromium.launch({ headless: true, executablePath: process.env.T3_TEST_CHROMIUM || undefined });
try {
  const page = await browser.newPage();
  page.setDefaultTimeout(20000);
  await page.route("**/*", (route) =>
    new URL(route.request().url()).hostname === "127.0.0.1" ? route.continue() : route.abort(),
  );
  await page.goto(base + "/pair#token=" + encodeURIComponent(token));
  await page.waitForURL((url) => url.pathname !== "/pair");
  await page.goto(base + "/" + primary + "/" + encodeURIComponent(parent));
  await page.getByRole("button", { name: /Previous agents/ }).click();
  await page.getByRole("button", { name: /Subagent|HELLO_FROM_GUEST/ })
    .filter({ hasText: /Subagent|HELLO_FROM_GUEST/ }).first().click();
  await page.waitForURL((url) => url.pathname.startsWith("/" + guest + "/"));
  await page.locator("[contenteditable=true]").first().waitFor();
  await page.goto(base + "/settings/connections");
  const entry = page.getByRole("button", { name: /^boat-t3-aaaaaaaa/ }).first();
  await entry.waitFor();
  console.log("paired");
  assert.equal((await lines.next()).value, "disconnected");
  await page.getByRole("button", {
    name: /^boat-t3-aaaaaaaa.*(Reconnecting|Offline|Disconnected|nreachable|onnection failed)/,
  }).first().waitFor();
  console.log("retained");
  assert.equal((await lines.next()).value, "closed");
  await page.getByText("1 machine, no links", { exact: true }).waitFor({ timeout: 36000 });
  await entry.waitFor({ state: "detached" });
  await page.getByRole("button", { name: /^Isolated controller/ }).first().waitFor();
  console.log("removed");
} finally {
  input.close();
  await browser.close();
  process.stdin.unref();
}
