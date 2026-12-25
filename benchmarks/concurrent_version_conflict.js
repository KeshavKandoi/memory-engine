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
  seedConfirmedCommitment,
  userHeaders,
  verifyTargetServer,
} from "./common.js";

const VUS = Number(__ENV.VUS || 20);
const MAX_DURATION = __ENV.MAX_DURATION || "2m";
const MAX_DIAGNOSTICS_PER_VU = 5;

if (!Number.isInteger(VUS) || VUS < 1) {
  throw new Error(`Invalid VUS '${__ENV.VUS}'; expected a positive integer`);
}

const updated200 = new Counter("me_patch_200");
const conflict412Expected = new Counter("me_patch_412_expected");
const conflict412Unexpected = new Counter("me_patch_412_unexpected");
const otherErrors = new Counter("me_patch_other_errors");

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
  console.error(
    JSON.stringify({
      event: "version_conflict_unexpected",
      vu: __VU,
      iter: __ITER,
      status,
      code: code || null,
      message: String(message || "").slice(0, 120),
      detail: String(detail || "").slice(0, 120),
    }),
  );
}

function buildEffectiveRunId() {
  return __ENV.RUN_ID || `run-${Date.now()}-${Math.floor(Math.random() * 1e9)}`;
}

export const options = {
  scenarios: {
    version_conflict_race: {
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
    me_patch_200: ["count==1"],
    me_patch_412_expected: [`count==${VUS - 1}`],
    me_patch_412_unexpected: ["count==0"],
    me_patch_other_errors: ["count==0"],
    checks: ["rate==1"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const runId = buildEffectiveRunId();
  const userId =
    WORKLOAD_PROFILE === "hot_user" ? `${runId}-ver-race-hot-user` : `${runId}-ver-race-vu-0`;
  const seeded = seedConfirmedCommitment(userId, `${runId}-ver-race`);
  return {
    preflight,
    runId,
    userId,
    noteId: seeded.noteId,
    candidateId: seeded.candidateId,
    commitmentId: seeded.commitmentId,
  };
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
  const etag = getHeaderCaseInsensitive(res.headers, "ETag");
  let validResponse = false;

  if (res.status === 200) {
    const validShape =
      body !== null &&
      body.id === data.commitmentId &&
      body.version === 2 &&
      body.task !== undefined &&
      body.task !== null &&
      body.task.status === "completed" &&
      etag === '"2"';
    if (validShape) {
      validResponse = true;
      updated200.add(1);
      recordResult(true, 200, false, res.timings.duration, { endpoint: "patch_race" });
    } else {
      otherErrors.add(1);
      consistencyViolations.add(1);
      recordResult(false, 200, false, res.timings.duration, { endpoint: "patch_race" });
      logDiagnostic(200, "invalid_200_body", "Unexpected 200 response shape", `etag=${etag}`);
    }
  } else if (res.status === 412) {
    const errCode = body && typeof body.code === "string" ? body.code : null;
    const errMsg = body && typeof body.message === "string" ? body.message : null;
    if (errCode === "version_conflict") {
      validResponse = true;
      conflict412Expected.add(1);
      recordResult(true, 412, true, res.timings.duration, { endpoint: "patch_race" });
    } else {
      conflict412Unexpected.add(1);
      consistencyViolations.add(1);
      recordResult(false, 412, false, res.timings.duration, { endpoint: "patch_race" });
      logDiagnostic(412, errCode, errMsg, "unexpected_412_code");
    }
  } else {
    const errCode = body && typeof body.code === "string" ? body.code : null;
    const errMsg = body && typeof body.message === "string" ? body.message : null;
    otherErrors.add(1);
    consistencyViolations.add(1);
    recordResult(false, res.status, false, res.timings.duration, { endpoint: "patch_race" });
    logDiagnostic(res.status, errCode, errMsg, "unexpected_status");
  }

  check(res, {
    "expected 200 or 412 version_conflict": () => validResponse,
  });
}

export function teardown(data) {
  const headers = userHeaders(data.userId);
  const res = http.get(`${BASE_URL}/commitments/${data.commitmentId}`, {
    headers,
    tags: { endpoint: "teardown_commitment" },
  });
  const etag = getHeaderCaseInsensitive(res.headers, "ETag");
  if (
    res.status !== 200 ||
    res.json("version") !== 2 ||
    res.json("task.status") !== "completed" ||
    etag !== '"2"'
  ) {
    throw new Error(
      `Teardown invariant violation: status=${res.status} version=${res.json("version")} etag=${etag}`,
    );
  }

  const changesRes = http.get(`${BASE_URL}/changes?limit=100`, {
    headers,
    tags: { endpoint: "teardown_changes" },
  });
  if (changesRes.status !== 200) {
    throw new Error(`Teardown changes check failed: ${changesRes.status}`);
  }
  const events = changesRes.json("events") || [];
  if (events.length !== 3) {
    throw new Error(`Teardown invariant violation: expected 3 change events, found ${events.length}`);
  }
  if (
    events[0].position !== 1 ||
    events[0].event_type !== "note_created" ||
    events[1].position !== 2 ||
    events[1].event_type !== "commitment_confirmed" ||
    events[2].position !== 3 ||
    events[2].event_type !== "commitment_updated" ||
    events[2].entity_id !== data.commitmentId ||
    events[2].entity_version !== 2
  ) {
    throw new Error("Teardown invariant violation: unexpected change event ordering or metadata");
  }
}

export function handleSummary(data) {
  const effectiveRunId = (data.setup_data && data.setup_data.runId) || RUN_ID;
  return buildSummary("concurrent_version_conflict", data, {
    effective_run_id: effectiveRunId,
    scenario: "per-vu-iterations",
    vus: VUS,
  });
}
