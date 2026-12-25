import http from "k6/http";
import { check } from "k6";
import {
  BASE_URL,
  DEFAULT_SYSTEM_TAGS,
  DEFAULT_TREND_STATS,
  buildSummary,
  consistencyViolations,
  generateRunId,
  parseJsonSafe,
  recordResult,
  seedConfirmedCommitment,
  userHeaders,
  userIdFor,
  verifyTargetServer,
} from "./common.js";

const VUS = Number(__ENV.VUS || 25);
const RAMP_UP = __ENV.RAMP_UP || "15s";
const STEADY = __ENV.DURATION || "45s";
const RAMP_DOWN = __ENV.RAMP_DOWN || "15s";
const EXECUTOR = __ENV.EXECUTOR || "ramping-vus";
const RATE = Number(__ENV.RATE || 50);

const scenario =
  EXECUTOR === "constant-arrival-rate"
    ? {
        executor: "constant-arrival-rate",
        rate: RATE,
        timeUnit: "1s",
        duration: STEADY,
        preAllocatedVUs: VUS,
        maxVUs: Math.max(VUS * 2, 50),
      }
    : {
        executor: "ramping-vus",
        stages: [
          { duration: RAMP_UP, target: Math.max(1, Math.floor(VUS / 2)) },
          { duration: STEADY, target: VUS },
          { duration: RAMP_DOWN, target: 0 },
        ],
      };

export const options = {
  scenarios: { load: scenario },
  systemTags: DEFAULT_SYSTEM_TAGS,
  summaryTrendStats: DEFAULT_TREND_STATS,
  thresholds: {
    me_unexpected_error_rate: ["rate<0.01"],
    me_business_failure_rate: ["rate<0.01"],
    me_consistency_violations: ["count==0"],
    checks: ["rate>0.99"],
    "http_req_duration{endpoint:create_note}": ["p(95)<250", "p(99)<600"],
    "http_req_duration{endpoint:brief}": ["p(95)<250", "p(99)<600"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const runId = generateRunId();
  const seeded = seedConfirmedCommitment(
    userIdFor(runId, "load-seed", 0),
    "load-0",
    "I promised Priya the roadmap by today.",
    runId,
  );
  return { preflight, runId, seeded };
}

export default function (data) {
  const user = userIdFor(data.runId, "load");
  const headers = userHeaders(user);
  const noteRes = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers, tags: { endpoint: "create_note" } },
  );
  const note = parseJsonSafe(noteRes);
  const noteOk = check(noteRes, {
    "note 201": (r) => r.status === 201,
    "note id present": () => note && typeof note.id === "string",
  });
  recordResult(noteOk, noteRes.status, false, noteRes.timings.duration, { endpoint: "create_note" });

  const briefRes = http.get(`${BASE_URL}/brief`, { headers, tags: { endpoint: "brief" } });
  const brief = parseJsonSafe(briefRes);
  const briefOk = check(briefRes, {
    "brief 200": (r) => r.status === 200,
    "brief valid array": () => brief && Array.isArray(brief.items),
  });
  if (briefOk && brief.items.some((i) => !i.item || !i.item.source_note_id)) {
    consistencyViolations.add(1);
  }
  recordResult(briefOk, briefRes.status, false, briefRes.timings.duration, { endpoint: "brief" });
}

export function handleSummary(data) {
  return buildSummary("load", data, {
    executor: EXECUTOR,
    vus: VUS,
    rate: EXECUTOR === "constant-arrival-rate" ? RATE : null,
    ramp_up: RAMP_UP,
    steady: STEADY,
    ramp_down: RAMP_DOWN,
  });
}
