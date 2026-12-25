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

const BASELINE_VUS = Number(__ENV.BASELINE_VUS || 5);
const SPIKE_VUS = Number(__ENV.SPIKE_VUS || 100);
const SPIKE_DURATION = __ENV.SPIKE_DURATION || "20s";

export const options = {
  systemTags: DEFAULT_SYSTEM_TAGS,
  summaryTrendStats: DEFAULT_TREND_STATS,
  stages: [
    { duration: "15s", target: BASELINE_VUS },
    { duration: "5s", target: SPIKE_VUS },
    { duration: SPIKE_DURATION, target: SPIKE_VUS },
    { duration: "5s", target: BASELINE_VUS },
    { duration: "20s", target: BASELINE_VUS },
    { duration: "5s", target: 0 },
  ],
  thresholds: {
    me_unexpected_error_rate: ["rate<0.05"],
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
  const headers = userHeaders(userIdFor(data.runId, "spike"));
  const res = http.get(`${BASE_URL}/brief`, { headers, tags: { endpoint: "brief" } });
  const body = parseJsonSafe(res);
  const ok = check(res, {
    "brief 200": (r) => r.status === 200,
    "brief valid": () => body && Array.isArray(body.items),
  });
  recordResult(ok, res.status, false, res.timings.duration, { endpoint: "brief" });
}

export function handleSummary(data) {
  return buildSummary("spike", data, {
    baseline_vus: BASELINE_VUS,
    spike_vus: SPIKE_VUS,
    spike_duration: SPIKE_DURATION,
  });
}
