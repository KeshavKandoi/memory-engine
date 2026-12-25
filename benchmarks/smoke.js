import http from "k6/http";
import { check } from "k6";
import {
  BASE_URL,
  DEFAULT_SYSTEM_TAGS,
  DEFAULT_TREND_STATS,
  EXTRACTION_MODE,
  buildSummary,
  consistencyViolations,
  generateRunId,
  parseJsonSafe,
  recordResult,
  userHeaders,
  userIdFor,
  verifyTargetServer,
} from "./common.js";

const VUS = Number(__ENV.VUS || 1);
const DURATION = __ENV.DURATION || "15s";

export const options = {
  vus: VUS,
  duration: DURATION,
  systemTags: DEFAULT_SYSTEM_TAGS,
  summaryTrendStats: DEFAULT_TREND_STATS,
  thresholds: {
    me_unexpected_error_rate: ["rate==0"],
    me_business_failure_rate: ["rate==0"],
    me_consistency_violations: ["count==0"],
    checks: ["rate==1"],
    "http_req_duration{endpoint:health}": ["p(95)<50", "p(99)<150"],
    "http_req_duration{endpoint:create_note}": ["p(95)<150", "p(99)<400"],
    "http_req_duration{endpoint:brief}": ["p(95)<150", "p(99)<400"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const runId = generateRunId();
  return { preflight, runId };
}

export default function (data) {
  const user = userIdFor(data.runId, "smoke");
  const headers = userHeaders(user);

  const health = http.get(`${BASE_URL}/health`, { tags: { endpoint: "health" } });
  const hBody = parseJsonSafe(health);
  const hOk = check(health, {
    "health 200": (r) => r.status === 200,
    "health body ok": () => hBody && hBody.status === "ok" && hBody.database === "ok",
  });
  recordResult(hOk, health.status, false, health.timings.duration, { endpoint: "health" });

  const noteRes = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers, tags: { endpoint: "create_note" } },
  );
  const note = parseJsonSafe(noteRes);
  const noteOk = check(noteRes, {
    "note 201": (r) => r.status === 201,
    "note has id": () => note && typeof note.id === "string",
  });
  recordResult(noteOk, noteRes.status, false, noteRes.timings.duration, {
    endpoint: "create_note",
  });
  if (!noteOk) {
    return;
  }

  const extRes = http.post(
    `${BASE_URL}/notes/${note.id}/extract`,
    JSON.stringify({ mode: EXTRACTION_MODE }),
    { headers, tags: { endpoint: "extract" } },
  );
  const ext = parseJsonSafe(extRes);
  const extOk = check(extRes, {
    "extract 200": (r) => r.status === 200,
    "extract returns candidate": () =>
      ext && Array.isArray(ext.candidates) && ext.candidates.length === 1,
  });
  recordResult(extOk, extRes.status, false, extRes.timings.duration, { endpoint: "extract" });
  if (!extOk) {
    return;
  }

  const candId = ext.candidates[0].id;
  const confRes = http.post(`${BASE_URL}/candidates/${candId}/confirm`, JSON.stringify({}), {
    headers: userHeaders(user, { "Idempotency-Key": `${data.runId}-smoke-${__VU}-${__ITER}` }),
    tags: { endpoint: "confirm" },
  });
  const conf = parseJsonSafe(confRes);
  const confOk = check(confRes, {
    "confirm 201": (r) => r.status === 201,
    "confirm creates commitment and task": () => conf && conf.commitment && conf.task,
  });
  recordResult(confOk, confRes.status, false, confRes.timings.duration, { endpoint: "confirm" });

  const briefRes = http.get(`${BASE_URL}/brief`, { headers, tags: { endpoint: "brief" } });
  const brief = parseJsonSafe(briefRes);
  const briefOk = check(briefRes, {
    "brief 200": (r) => r.status === 200,
    "brief items valid": () => brief && Array.isArray(brief.items),
  });
  if (briefOk && brief.items.some((i) => !i.item || !i.item.source_note_id)) {
    consistencyViolations.add(1);
  }
  recordResult(briefOk, briefRes.status, false, briefRes.timings.duration, { endpoint: "brief" });
}

export function handleSummary(data) {
  return buildSummary("smoke", data, { vus: VUS, duration: DURATION });
}
