import http from "k6/http";
import { Counter, Rate, Trend } from "k6/metrics";

export const BASE_URL = (__ENV.BASE_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
export const RUN_ID = __ENV.RUN_ID || `run-${Date.now()}`;
export const EXTRACTION_MODE = __ENV.EXTRACTION_MODE || "rules";
export const WORKLOAD_PROFILE = __ENV.WORKLOAD_PROFILE || "mixed";
export const RESULTS_DIR = __ENV.RESULTS_DIR || "results/raw";

export const REQUIRED_PATHS = [
  "/health",
  "/notes",
  "/notes/{note_id}",
  "/notes/{note_id}/extract",
  "/notes/{note_id}/candidates",
  "/candidates/{candidate_id}",
  "/candidates/{candidate_id}/confirm",
  "/commitments/{commitment_id}",
  "/commitments/{commitment_id}/corrections",
  "/notes/{note_id}/revoke",
  "/brief",
  "/changes",
];

export const unexpectedErrors = new Counter("me_unexpected_errors");
export const expectedConflicts = new Counter("me_expected_conflicts");
export const businessOpsOk = new Counter("me_business_ops_ok");
export const businessOpsFailed = new Counter("me_business_ops_failed");
export const consistencyViolations = new Counter("me_consistency_violations");
export const unexpectedErrorRate = new Rate("me_unexpected_error_rate");
export const businessFailureRate = new Rate("me_business_failure_rate");
export const opLatencyMs = new Trend("me_op_latency_ms", true);

export function userHeaders(userId, extra = {}) {
  return {
    "Content-Type": "application/json",
    "X-User-ID": userId,
    ...extra,
  };
}

export function runUserId(prefix, vuId = __VU) {
  if (WORKLOAD_PROFILE === "hot_user") {
    return `${RUN_ID}-${prefix}-hot-user`;
  }
  return `${RUN_ID}-${prefix}-vu-${vuId}`;
}

export function verifyTargetServer() {
  const res = http.get(`${BASE_URL}/openapi.json`, {
    tags: { endpoint: "preflight_openapi" },
  });
  if (res.status !== 200) {
    throw new Error(`Preflight failed: GET /openapi.json returned HTTP ${res.status}`);
  }
  let spec;
  try {
    spec = res.json();
  } catch (err) {
    throw new Error(`Preflight failed: invalid OpenAPI JSON: ${err}`);
  }
  if (!spec || !spec.info || spec.info.title !== "Memory Engine") {
    throw new Error(
      `Preflight aborted: target title '${spec && spec.info ? spec.info.title : "unknown"}' is not 'Memory Engine'`,
    );
  }
  const paths = spec.paths || {};
  for (const reqPath of REQUIRED_PATHS) {
    if (!paths[reqPath]) {
      throw new Error(`Preflight aborted: missing required OpenAPI route '${reqPath}'`);
    }
  }
  return {
    targetTitle: spec.info.title,
    targetVersion: spec.info.version,
    baseUrl: BASE_URL,
    runId: RUN_ID,
    extractionMode: EXTRACTION_MODE,
    workloadProfile: WORKLOAD_PROFILE,
  };
}

export function parseJsonSafe(res) {
  try {
    return res.json();
  } catch (_err) {
    return null;
  }
}

export function recordResult(ok, status, expectedConflict = false, latency = null, tags = {}) {
  if (latency !== null) {
    opLatencyMs.add(latency, tags);
  }
  if (expectedConflict) {
    expectedConflicts.add(1, tags);
    unexpectedErrorRate.add(0, tags);
    businessFailureRate.add(0, tags);
    return;
  }
  if (ok) {
    businessOpsOk.add(1, tags);
    unexpectedErrorRate.add(0, tags);
    businessFailureRate.add(0, tags);
  } else {
    unexpectedErrors.add(1, { ...tags, status: String(status) });
    businessOpsFailed.add(1, tags);
    unexpectedErrorRate.add(1, tags);
    businessFailureRate.add(1, tags);
  }
}

export function seedConfirmedCommitment(userId, seedTag, noteText = "I promised Priya the roadmap by today.") {
  const headers = userHeaders(userId);
  const noteRes = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: noteText }),
    { headers, tags: { endpoint: "setup_create_note" } },
  );
  if (noteRes.status !== 201) {
    throw new Error(`Setup note failed (${noteRes.status}): ${noteRes.body}`);
  }
  const noteId = noteRes.json("id");
  if (!noteId) {
    throw new Error("Setup note missing id");
  }
  const extRes = http.post(
    `${BASE_URL}/notes/${noteId}/extract`,
    JSON.stringify({ mode: "rules" }),
    { headers, tags: { endpoint: "setup_extract" } },
  );
  if (extRes.status !== 200) {
    throw new Error(`Setup extract failed (${extRes.status}): ${extRes.body}`);
  }
  const candId = extRes.json("candidates.0.id");
  if (!candId) {
    throw new Error("Setup extract returned no candidates");
  }
  const confRes = http.post(
    `${BASE_URL}/candidates/${candId}/confirm`,
    JSON.stringify({}),
    {
      headers: userHeaders(userId, { "Idempotency-Key": `${RUN_ID}-seed-${seedTag}` }),
      tags: { endpoint: "setup_confirm" },
    },
  );
  if (confRes.status !== 201) {
    throw new Error(`Setup confirm failed (${confRes.status}): ${confRes.body}`);
  }
  const commId = confRes.json("commitment.id");
  const version = confRes.json("commitment.version");
  if (!commId || !version) {
    throw new Error("Setup confirm missing commitment id/version");
  }
  return { noteId, candidateId: candId, commitmentId: commId, version };
}

export function buildSummary(benchmarkName, data, extra = {}) {
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  const outPath = __ENV.SUMMARY_OUT || `${RESULTS_DIR}/${benchmarkName}-${RUN_ID}-${stamp}.json`;
  const payload = {
    benchmark_name: benchmarkName,
    run_id: RUN_ID,
    timestamp: new Date().toISOString(),
    config: {
      base_url: BASE_URL,
      extraction_mode: EXTRACTION_MODE,
      workload_profile: WORKLOAD_PROFILE,
      ...extra,
    },
    metrics: data.metrics,
    root_group: data.root_group,
  };
  return {
    [outPath]: JSON.stringify(payload, null, 2),
    stdout: `\nSummary exported to ${outPath}\n`,
  };
}
