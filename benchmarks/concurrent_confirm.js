import http from "k6/http";
import { check } from "k6";
import { Counter } from "k6/metrics";
import {
  BASE_URL,
  RUN_ID,
  WORKLOAD_PROFILE,
  buildSummary,
  consistencyViolations,
  parseJsonSafe,
  recordResult,
  userHeaders,
  verifyTargetServer,
} from "./common.js";

const VUS = Number(__ENV.VUS || 20);
const KEY_MODE = __ENV.KEY_MODE || "different";
const MAX_DURATION = __ENV.MAX_DURATION || "2m";
const MAX_DIAGNOSTICS_PER_VU = 5;

if (KEY_MODE !== "same" && KEY_MODE !== "different") {
  throw new Error(`Invalid KEY_MODE '${KEY_MODE}'; expected 'same' or 'different'`);
}
if (!Number.isInteger(VUS) || VUS < 1) {
  throw new Error(`Invalid VUS '${__ENV.VUS}'; expected a positive integer`);
}

const created201 = new Counter("me_confirm_201");
const fresh201 = new Counter("me_confirm_fresh_201");
const replayed201 = new Counter("me_confirm_replayed_201");
const conflict409Expected = new Counter("me_confirm_409_expected");
const conflict409Unexpected = new Counter("me_confirm_409_unexpected");
const otherErrors = new Counter("me_confirm_other_errors");

let diagnosticsLogged = 0;

function getHeaderCaseInsensitive(headers, name) {
  if (!headers) {
    return null;
  }
  const target = name.toLowerCase();
  for (const key of Object.keys(headers)) {
    if (key.toLowerCase() === target) {
      return headers[key];
    }
  }
  return null;
}

function logDiagnostic(status, code, message, detail) {
  if (diagnosticsLogged >= MAX_DIAGNOSTICS_PER_VU) {
    return;
  }
  diagnosticsLogged += 1;
  const safeMsg = String(message || "").slice(0, 120);
  const safeDetail = String(detail || "").slice(0, 120);
  console.error(
    JSON.stringify({
      event: "confirm_race_unexpected",
      vu: __VU,
      iter: __ITER,
      key_mode: KEY_MODE,
      status,
      code: code || null,
      message: safeMsg,
      detail: safeDetail,
    }),
  );
}

function buildEffectiveRunId() {
  return __ENV.RUN_ID || `run-${Date.now()}-${Math.floor(Math.random() * 1e9)}`;
}

export const options = {
  scenarios: {
    confirm_race: {
      executor: "per-vu-iterations",
      vus: VUS,
      iterations: 1,
      maxDuration: MAX_DURATION,
      gracefulStop: "30s",
    },
  },
  thresholds: {
    me_unexpected_error_rate: ["rate==0"],
    me_consistency_violations: ["count==0"],
    me_confirm_201: KEY_MODE === "same" ? [`count==${VUS}`] : ["count==1"],
    me_confirm_fresh_201: ["count==1"],
    me_confirm_replayed_201: KEY_MODE === "same" ? [`count==${VUS - 1}`] : ["count==0"],
    me_confirm_409_expected: KEY_MODE === "different" ? [`count==${VUS - 1}`] : ["count==0"],
    me_confirm_409_unexpected: ["count==0"],
    me_confirm_other_errors: ["count==0"],
    checks: ["rate==1"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const runId = buildEffectiveRunId();
  const userId =
    WORKLOAD_PROFILE === "hot_user"
      ? `${runId}-confirm-race-hot-user`
      : `${runId}-confirm-race-vu-0`;
  const headers = userHeaders(userId);
  const note = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers, tags: { endpoint: "setup_create_note" } },
  );
  if (note.status !== 201) {
    throw new Error(`Setup note failed (${note.status})`);
  }
  const noteId = note.json("id");
  const ext = http.post(
    `${BASE_URL}/notes/${noteId}/extract`,
    JSON.stringify({ mode: "rules" }),
    { headers, tags: { endpoint: "setup_extract" } },
  );
  const candidateId = ext.json("candidates.0.id");
  if (ext.status !== 200 || !candidateId) {
    throw new Error(`Setup extract failed (${ext.status})`);
  }
  const sharedKey = `${runId}-shared-key`;
  return { preflight, runId, userId, noteId, candidateId, sharedKey };
}

export default function (data) {
  const key = KEY_MODE === "same" ? data.sharedKey : `${data.runId}-diff-key-${__VU}`;
  const res = http.post(
    `${BASE_URL}/candidates/${data.candidateId}/confirm`,
    JSON.stringify({}),
    {
      headers: userHeaders(data.userId, { "Idempotency-Key": key }),
      tags: { endpoint: "confirm_race" },
    },
  );
  const body = parseJsonSafe(res);
  const etag = getHeaderCaseInsensitive(res.headers, "ETag");
  let validResponse = false;

  if (res.status === 201) {
    const validShape =
      body !== null &&
      body.commitment !== undefined &&
      body.commitment !== null &&
      typeof body.commitment.id === "string" &&
      body.commitment.id.length > 0 &&
      body.commitment.version === 1 &&
      body.task !== undefined &&
      body.task !== null &&
      typeof body.task.id === "string" &&
      body.task.id.length > 0 &&
      typeof body.idempotency_replayed === "boolean" &&
      etag === '"1"';

    if (validShape) {
      validResponse = true;
      created201.add(1);
      if (body.idempotency_replayed === false) {
        fresh201.add(1);
      } else {
        replayed201.add(1);
      }
      recordResult(true, 201, false, res.timings.duration, { endpoint: "confirm_race" });
    } else {
      otherErrors.add(1);
      consistencyViolations.add(1);
      recordResult(false, res.status, false, res.timings.duration, { endpoint: "confirm_race" });
      logDiagnostic(res.status, "invalid_201_body", "Unexpected 201 response shape", `etag=${etag}`);
    }
  } else if (res.status === 409) {
    const errCode = body && typeof body.code === "string" ? body.code : null;
    const errMsg = body && typeof body.message === "string" ? body.message : null;
    if (KEY_MODE === "different" && errCode === "candidate_already_confirmed") {
      validResponse = true;
      conflict409Expected.add(1);
      recordResult(true, 409, true, res.timings.duration, { endpoint: "confirm_race" });
    } else {
      conflict409Unexpected.add(1);
      consistencyViolations.add(1);
      recordResult(false, 409, false, res.timings.duration, { endpoint: "confirm_race" });
      logDiagnostic(409, errCode, errMsg, `key_mode=${KEY_MODE}`);
    }
  } else {
    const errCode = body && typeof body.code === "string" ? body.code : null;
    const errMsg = body && typeof body.message === "string" ? body.message : null;
    otherErrors.add(1);
    consistencyViolations.add(1);
    recordResult(false, res.status, false, res.timings.duration, { endpoint: "confirm_race" });
    logDiagnostic(res.status, errCode, errMsg, "unexpected_status");
  }

  check(res, {
    "valid confirm race outcome": () => validResponse,
  });
}

export function teardown(data) {
  const headers = userHeaders(data.userId);
  const candRes = http.get(`${BASE_URL}/candidates/${data.candidateId}`, {
    headers,
    tags: { endpoint: "teardown_candidate" },
  });
  if (candRes.status !== 200 || candRes.json("status") !== "confirmed") {
    throw new Error(
      `Teardown candidate invariant violation: status=${candRes.status} state=${candRes.json("status")}`,
    );
  }

  const briefRes = http.get(`${BASE_URL}/brief`, {
    headers,
    tags: { endpoint: "teardown_brief" },
  });
  if (briefRes.status !== 200) {
    throw new Error(`Teardown brief check failed: ${briefRes.status}`);
  }
  const items = briefRes.json("items") || [];
  if (items.length !== 1) {
    throw new Error(`Teardown invariant violation: expected 1 commitment, found ${items.length}`);
  }
  const commitmentId = items[0].commitment_id;
  const taskId = items[0].task_id;
  if (!commitmentId || !taskId) {
    throw new Error("Teardown invariant violation: missing commitment_id or task_id in brief");
  }

  const changesRes = http.get(`${BASE_URL}/changes?limit=100`, {
    headers,
    tags: { endpoint: "teardown_changes" },
  });
  if (changesRes.status !== 200) {
    throw new Error(`Teardown changes check failed: ${changesRes.status}`);
  }
  const events = changesRes.json("events") || [];
  if (events.length !== 2) {
    throw new Error(`Teardown invariant violation: expected 2 change events, found ${events.length}`);
  }
  if (
    events[0].position !== 1 ||
    events[0].event_type !== "note_created" ||
    events[0].entity_id !== data.noteId
  ) {
    throw new Error("Teardown invariant violation: unexpected note_created event");
  }
  if (
    events[1].position !== 2 ||
    events[1].event_type !== "commitment_confirmed" ||
    events[1].entity_id !== commitmentId ||
    !events[1].payload ||
    events[1].payload.candidate_id !== data.candidateId ||
    events[1].payload.task_id !== taskId
  ) {
    throw new Error("Teardown invariant violation: unexpected commitment_confirmed event");
  }

  if (KEY_MODE === "same") {
    const replayRes = http.post(
      `${BASE_URL}/candidates/${data.candidateId}/confirm`,
      JSON.stringify({}),
      {
        headers: userHeaders(data.userId, { "Idempotency-Key": data.sharedKey }),
        tags: { endpoint: "teardown_replay" },
      },
    );
    const replayBody = parseJsonSafe(replayRes);
    const replayEtag = getHeaderCaseInsensitive(replayRes.headers, "ETag");
    if (
      replayRes.status !== 201 ||
      !replayBody ||
      replayBody.idempotency_replayed !== true ||
      !replayBody.commitment ||
      replayBody.commitment.id !== commitmentId ||
      !replayBody.task ||
      replayBody.task.id !== taskId ||
      replayEtag !== '"1"'
    ) {
      throw new Error(
        `Teardown replay invariant violation: status=${replayRes.status} replayed=${replayBody && replayBody.idempotency_replayed}`,
      );
    }
  }
}

export function handleSummary(data) {
  const effectiveRunId = (data.setup_data && data.setup_data.runId) || RUN_ID;
  return buildSummary("concurrent_confirm", data, {
    effective_run_id: effectiveRunId,
    scenario: "per-vu-iterations",
    vus: VUS,
    key_mode: KEY_MODE,
  });
}
