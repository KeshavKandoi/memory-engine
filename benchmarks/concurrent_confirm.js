import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";
import {
  BASE_URL,
  RUN_ID,
  buildSummary,
  consistencyViolations,
  parseJsonSafe,
  recordResult,
  runUserId,
  userHeaders,
  verifyTargetServer,
} from "./common.js";

const VUS = Number(__ENV.VUS || 20);
const KEY_MODE = __ENV.KEY_MODE || "different";
const created201 = new Counter("me_confirm_201");
const conflict409 = new Counter("me_confirm_409");

export const options = {
  vus: VUS,
  iterations: VUS,
  thresholds: {
    me_unexpected_error_rate: ["rate==0"],
    me_consistency_violations: ["count==0"],
    me_confirm_201: KEY_MODE === "same" ? [`count==${VUS}`] : ["count==1"],
    checks: ["rate==1"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const userId = runUserId("confirm-race", 0);
  const headers = userHeaders(userId);
  const note = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers, tags: { endpoint: "setup_create_note" } },
  );
  if (note.status !== 201) {
    throw new Error(`Setup note failed (${note.status}): ${note.body}`);
  }
  const ext = http.post(
    `${BASE_URL}/notes/${note.json("id")}/extract`,
    JSON.stringify({ mode: "rules" }),
    { headers, tags: { endpoint: "setup_extract" } },
  );
  if (ext.status !== 200 || !ext.json("candidates.0.id")) {
    throw new Error(`Setup extract failed (${ext.status}): ${ext.body}`);
  }
  return { preflight, userId, candidateId: ext.json("candidates.0.id") };
}

export default function (data) {
  const key = KEY_MODE === "same" ? `${RUN_ID}-shared-key` : `${RUN_ID}-diff-key-${__VU}`;
  const res = http.post(
    `${BASE_URL}/candidates/${data.candidateId}/confirm`,
    JSON.stringify({}),
    {
      headers: userHeaders(data.userId, { "Idempotency-Key": key }),
      tags: { endpoint: "confirm_race" },
    },
  );
  const body = parseJsonSafe(res);
  if (res.status === 201 && body && body.commitment && body.task) {
    created201.add(1);
    recordResult(true, 201, false, res.timings.duration, { endpoint: "confirm_race" });
  } else if (KEY_MODE === "different" && res.status === 409) {
    conflict409.add(1);
    recordResult(true, 409, true, res.timings.duration, { endpoint: "confirm_race" });
  } else {
    consistencyViolations.add(1);
    recordResult(false, res.status, false, res.timings.duration, { endpoint: "confirm_race" });
  }
  check(res, {
    "valid confirm race status": () =>
      res.status === 201 || (KEY_MODE === "different" && res.status === 409),
  });
}

export function teardown(data) {
  const briefRes = http.get(`${BASE_URL}/brief`, {
    headers: userHeaders(data.userId),
    tags: { endpoint: "teardown_brief" },
  });
  if (briefRes.status !== 200) {
    throw new Error(`Teardown brief check failed: ${briefRes.status}`);
  }
  const items = briefRes.json("items") || [];
  if (items.length !== 1) {
    throw new Error(`Teardown invariant violation: expected 1 commitment, found ${items.length}`);
  }
}

export function handleSummary(data) {
  return buildSummary("concurrent_confirm", data, { vus: VUS, key_mode: KEY_MODE });
}
