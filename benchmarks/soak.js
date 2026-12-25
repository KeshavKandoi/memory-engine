import http from "k6/http";
import { check, sleep } from "k6";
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

const VUS = Number(__ENV.VUS || 10);
const DURATION = __ENV.DURATION || "30m";
const SLEEP_SECONDS = Number(__ENV.SLEEP_SECONDS || 0.2);

export const options = {
  vus: VUS,
  duration: DURATION,
  systemTags: DEFAULT_SYSTEM_TAGS,
  summaryTrendStats: DEFAULT_TREND_STATS,
  thresholds: {
    me_unexpected_error_rate: ["rate<0.005"],
    me_business_failure_rate: ["rate<0.005"],
    me_consistency_violations: ["count==0"],
    checks: ["rate>0.995"],
    "http_req_duration{endpoint:create_note}": ["p(95)<300", "p(99)<800"],
    "http_req_duration{endpoint:brief}": ["p(95)<300", "p(99)<800"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const runId = generateRunId();
  return { preflight, runId };
}

export default function (data) {
  const headers = userHeaders(userIdFor(data.runId, "soak"));
  const res = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers, tags: { endpoint: "create_note" } },
  );
  const note = parseJsonSafe(res);
  const okNote = check(res, {
    "note 201": (r) => r.status === 201,
    "note has id": () => note && typeof note.id === "string",
  });
  recordResult(okNote, res.status, false, res.timings.duration, { endpoint: "create_note" });

  const brief = http.get(`${BASE_URL}/brief`, { headers, tags: { endpoint: "brief" } });
  const bBody = parseJsonSafe(brief);
  const okBrief = check(brief, {
    "brief 200": (r) => r.status === 200,
    "brief valid": () => bBody && Array.isArray(bBody.items),
  });
  recordResult(okBrief, brief.status, false, brief.timings.duration, { endpoint: "brief" });
  sleep(SLEEP_SECONDS);
}

export function handleSummary(data) {
  return buildSummary("soak", data, {
    vus: VUS,
    duration: DURATION,
    sleep_seconds: SLEEP_SECONDS,
  });
}
