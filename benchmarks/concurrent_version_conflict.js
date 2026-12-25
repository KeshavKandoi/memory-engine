import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";
import {
  BASE_URL,
  buildSummary,
  consistencyViolations,
  parseJsonSafe,
  recordResult,
  runUserId,
  seedConfirmedCommitment,
  userHeaders,
  verifyTargetServer,
} from "./common.js";

const VUS = Number(__ENV.VUS || 20);
const updated200 = new Counter("me_patch_200");
const conflict412 = new Counter("me_patch_412");

export const options = {
  vus: VUS,
  iterations: VUS,
  thresholds: {
    me_unexpected_error_rate: ["rate==0"],
    me_consistency_violations: ["count==0"],
    me_patch_200: ["count==1"],
    me_patch_412: [`count==${VUS - 1}`],
    checks: ["rate==1"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const userId = runUserId("ver-race", 0);
  const seeded = seedConfirmedCommitment(userId, "ver-race");
  return { preflight, userId, commitmentId: seeded.commitmentId };
}

export default function (data) {
  const res = http.patch(
    `${BASE_URL}/commitments/${data.commitmentId}`,
    JSON.stringify({ task_status: "completed" }),
    {
      headers: userHeaders(data.userId, { "If-Match": '"1"' }),
      tags: { endpoint: "patch_race" },
    },
  );
  const body = parseJsonSafe(res);
  if (res.status === 200 && body && body.version === 2) {
    updated200.add(1);
    recordResult(true, 200, false, res.timings.duration, { endpoint: "patch_race" });
  } else if (res.status === 412) {
    conflict412.add(1);
    recordResult(true, 412, true, res.timings.duration, { endpoint: "patch_race" });
  } else {
    consistencyViolations.add(1);
    recordResult(false, res.status, false, res.timings.duration, { endpoint: "patch_race" });
  }
  check(res, {
    "expected 200 or 412": () => res.status === 200 || res.status === 412,
  });
}

export function teardown(data) {
  const res = http.get(`${BASE_URL}/commitments/${data.commitmentId}`, {
    headers: userHeaders(data.userId),
    tags: { endpoint: "teardown_commitment" },
  });
  if (res.status !== 200 || res.json("version") !== 2) {
    throw new Error(`Teardown invariant violation: expected version 2, got ${res.status} / ${res.body}`);
  }
}

export function handleSummary(data) {
  return buildSummary("concurrent_version_conflict", data, { vus: VUS });
}
