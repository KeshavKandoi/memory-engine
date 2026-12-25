import http from "k6/http";
import { check } from "k6";
import {
  BASE_URL,
  DEFAULT_SYSTEM_TAGS,
  DEFAULT_TREND_STATS,
  buildSummary,
  generateRunId,
  parseJsonSafe,
  recordResult,
  userHeaders,
  userIdFor,
  verifyTargetServer,
} from "./common.js";

const START_RATE = Number(__ENV.START_RATE || 20);
const MAX_RATE = Number(__ENV.MAX_RATE || 400);
const PREALLOCATED_VUS = Number(__ENV.PREALLOCATED_VUS || 50);
const MAX_VUS = Number(__ENV.MAX_VUS || 300);

export const options = {
  systemTags: DEFAULT_SYSTEM_TAGS,
  summaryTrendStats: DEFAULT_TREND_STATS,
  scenarios: {
    breakpoint: {
      executor: "ramping-arrival-rate",
      startRate: START_RATE,
      timeUnit: "1s",
      preAllocatedVUs: PREALLOCATED_VUS,
      maxVUs: MAX_VUS,
      stages: [
        { target: Math.min(MAX_RATE, Math.round(MAX_RATE * 0.25)), duration: "20s" },
        { target: Math.min(MAX_RATE, Math.round(MAX_RATE * 0.5)), duration: "20s" },
        { target: Math.min(MAX_RATE, Math.round(MAX_RATE * 0.75)), duration: "20s" },
        { target: MAX_RATE, duration: "20s" },
      ],
    },
  },
  thresholds: {
    me_unexpected_error_rate: [{ threshold: "rate<0.05", abortOnFail: true, delayAbortEval: "15s" }],
    me_consistency_violations: ["count==0"],
    checks: ["rate>0.95"],
    "http_req_duration{endpoint:brief}": ["p(95)<1500", "p(99)<3000"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const runId = generateRunId();
  return { preflight, runId };
}

export default function (data) {
  const res = http.get(`${BASE_URL}/brief`, {
    headers: userHeaders(userIdFor(data.runId, "bp")),
    tags: { endpoint: "brief" },
  });
  const body = parseJsonSafe(res);
  const ok = check(res, {
    "brief 200": (r) => r.status === 200,
    "brief valid": () => body && Array.isArray(body.items),
  });
  recordResult(ok, res.status, false, res.timings.duration, { endpoint: "brief" });
}

export function handleSummary(data) {
  return buildSummary("breakpoint", data, {
    start_rate: START_RATE,
    max_rate: MAX_RATE,
    preallocated_vus: PREALLOCATED_VUS,
    max_vus: MAX_VUS,
  });
}
