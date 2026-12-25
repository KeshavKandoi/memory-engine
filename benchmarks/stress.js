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

const MAX_VUS = Number(__ENV.MAX_VUS || 200);
const STAGE_DURATION = __ENV.STAGE_DURATION || "30s";

const stageTargets = [25, 50, 100, 200, 500, 1000].filter((v) => v <= MAX_VUS);
if (stageTargets.length === 0) {
  stageTargets.push(MAX_VUS);
}

export const options = {
  systemTags: DEFAULT_SYSTEM_TAGS,
  summaryTrendStats: DEFAULT_TREND_STATS,
  stages: [
    ...stageTargets.map((target) => ({ duration: STAGE_DURATION, target })),
    { duration: "15s", target: 0 },
  ],
  thresholds: {
    me_unexpected_error_rate: [{ threshold: "rate<0.05", abortOnFail: true, delayAbortEval: "15s" }],
    me_consistency_violations: ["count==0"],
    checks: ["rate>0.95"],
    "http_req_duration{endpoint:brief}": ["p(95)<1000", "p(99)<2500"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const runId = generateRunId();
  return { preflight, runId };
}

export default function (data) {
  const headers = userHeaders(userIdFor(data.runId, "stress"));
  const res = http.get(`${BASE_URL}/brief`, { headers, tags: { endpoint: "brief" } });
  const body = parseJsonSafe(res);
  const ok = check(res, {
    "brief 200": (r) => r.status === 200,
    "brief body valid": () => body && Array.isArray(body.items),
  });
  recordResult(ok, res.status, false, res.timings.duration, { endpoint: "brief" });
}

export function handleSummary(data) {
  return buildSummary("stress", data, {
    max_vus: MAX_VUS,
    stage_duration: STAGE_DURATION,
    stages: stageTargets,
  });
}
