import { createHash, randomUUID } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";
import { PanelError } from "./boat_rpc.mjs";

export const slotCeiling = 50;
const limit = process.env.T3_BOAT_MAX_JOBS ?? "15";
if (!/^[1-9][0-9]?$/.test(limit) || Number(limit) > slotCeiling)
  throw new Error("T3_BOAT_MAX_JOBS must be an integer from 1 to 50.");
export const maxJobs = Number(limit);
export const machines = {
  small: { vCPUs: 2, memoryGB: 4 },
  default: { vCPUs: 4, memoryGB: 8 },
  large: { vCPUs: 8, memoryGB: 16 },
};
export const sizes = Object.keys(machines);
const digest = (value) => createHash("sha256").update(value).digest("hex");
const plans = () => join(homedir(), ".local/state/t3-boat/plans");
export const effortLevels = ["low", "medium", "high", "xhigh", "max"];
function check(ok, reason) {
  if (!ok) throw new PanelError(reason);
}

export function makeBatch({ packages, model, size, effort, workspace, sourceRoot }, native) {
  check(Array.isArray(packages) && packages.length >= 1 && packages.length <= maxJobs,
    `Choose between 1 and ${maxJobs} Boat packages.`);
  check(sizes.includes(size), "Use small, default or large.");
  check(effort === undefined || effortLevels.includes(effort), "Unknown effort.");
  check(["empty", "project"].includes(workspace), "Choose empty or project.");
  if (sourceRoot !== undefined) {
    check(workspace === "project" && typeof sourceRoot === "string" && isAbsolute(sourceRoot),
      "Provide an absolute source folder for a project workspace.");
  }
  const plan = { nonce: randomUUID(), model, size, effort, workspace, sourceRoot, native };
  plan.packages = packages.map(({ task, paths }) => {
    check(typeof task === "string" && task.trim() && !task.includes("\0"), "Each package needs a brief.");
    if (paths !== undefined) {
      check(workspace === "project" && Array.isArray(paths) && paths.length && paths.every(path =>
        typeof path === "string" && !/[\0\r\n\\]/.test(path) && !path.split("/").some(p => !p || [".", "..", ".git"].includes(p))),
        "Use literal, project-relative paths.");
    }
    return { paths, task: task.trim() };
  });
  const data = JSON.stringify(plan);
  const id = digest(data);
  mkdirSync(plans(), { mode: 0o700, recursive: true });
  writeFileSync(join(plans(), id), data, { mode: 0o600, flag: "wx" });
  return id;
}

export function readPlan(id) {
  check(/^[a-f0-9]{64}$/.test(id), "Invalid Boat plan.");
  let data;
  try { data = readFileSync(join(plans(), id), "utf8"); }
  catch { throw new PanelError("Missing Boat plan."); }
  check(digest(data) === id, "Boat plan changed.");
  return JSON.parse(data);
}
