import http from "k6/http";
import { check } from "k6";
import { Counter, Trend } from "k6/metrics";
import {
  BASE_URL,
  DEFAULT_SYSTEM_TAGS,
  DEFAULT_TREND_STATS,
  EXTRACTION_MODE,
  WORKLOAD_PROFILE,
  buildSummary,
  consistencyViolations,
  formatIsoDatePlusDays,
  generateRunId,
  getHeaderCaseInsensitive,
  parseJsonSafe,
  recordResult,
  seedConfirmedCommitment,
  userHeaders,
  userIdFor,
  verifyTargetServer,
} from "./common.js";

const VUS = Number(__ENV.VUS || 10);
const DURATION = __ENV.DURATION || "45s";

const WEIGHTS = {
  brief: Number(
    __ENV.W_BRIEF ||
      (WORKLOAD_PROFILE === "read_heavy" ? 70 : WORKLOAD_PROFILE === "write_heavy" ? 15 : 40),
  ),
  note: Number(
    __ENV.W_NOTE ||
      (WORKLOAD_PROFILE === "read_heavy" ? 10 : WORKLOAD_PROFILE === "write_heavy" ? 30 : 20),
  ),
  extract: Number(__ENV.W_EXTRACT || 15),
  confirm: Number(__ENV.W_CONFIRM || (WORKLOAD_PROFILE === "write_heavy" ? 20 : 10)),
  correct: Number(__ENV.W_CORRECT || 10),
  revoke: Number(__ENV.W_REVOKE || 5),
};

const MIN_BRIEF = Number(__ENV.MIN_BRIEF || 10);
const MIN_CHANGES = Number(__ENV.MIN_CHANGES || 10);
const MIN_NOTE = Number(__ENV.MIN_NOTE || 10);
const MIN_EXTRACT = Number(__ENV.MIN_EXTRACT || 10);
const MIN_CONFIRM = Number(__ENV.MIN_CONFIRM || 10);
const MIN_CORRECT = Number(__ENV.MIN_CORRECT || 10);
const MIN_REVOKE = Number(__ENV.MIN_REVOKE || 5);

const OPS = ["brief", "changes", "create_note", "extract", "confirm", "correction", "revoke"];
const VALID_CHANGE_SOURCES = new Set(["confirmation", "correction", "manual_edit", "revocation"]);
const VALID_CLAIM_STATUSES = new Set(["supported", "unknown", "unsupported"]);
const MAX_DIAGNOSTICS_PER_VU = 5;

const opMetrics = {};
for (const op of OPS) {
  opMetrics[op] = {
    attempted: new Counter(`me_op_${op}_attempted`),
    ok: new Counter(`me_op_${op}_ok`),
    expectedConflict: new Counter(`me_op_${op}_expected_conflict`),
    unexpectedFail: new Counter(`me_op_${op}_unexpected_fail`),
    skipped: new Counter(`me_op_${op}_skipped`),
    latency: new Trend(`me_op_${op}_latency_ms`, true),
  };
}

const KNOWN_ERROR_CODES = [
  "note_revoked",
  "candidate_already_confirmed",
  "idempotency_key_conflict",
  "commitment_unsupported",
  "version_conflict",
  "invalid_evidence",
  "invalid_200_body",
  "invalid_201_body",
  "other",
];
const errCodeCounters = {};
for (const code of KNOWN_ERROR_CODES) {
  errCodeCounters[code] = new Counter(`me_err_${code}`);
}

const stateByVu = {};
let diagnosticsLogged = 0;

function logDiagnostic(op, status, code, message, detail) {
  if (diagnosticsLogged >= MAX_DIAGNOSTICS_PER_VU) {
    return;
  }
  diagnosticsLogged += 1;
  console.error(
    JSON.stringify({
      event: "mixed_workload_issue",
      vu: __VU,
      iter: __ITER,
      op,
      status,
      code: code || null,
      message: String(message || "").slice(0, 120),
      detail: String(detail || "").slice(0, 120),
    }),
  );
}

function recordErrorCode(code) {
  const key = code && errCodeCounters[code] ? code : "other";
  errCodeCounters[key].add(1);
}

function recordOpOutcome(op, status, outcome, latency, errorCode = null) {
  const m = opMetrics[op];
  m.attempted.add(1);
  if (latency !== null) {
    m.latency.add(latency);
  }
  if (outcome === "ok") {
    m.ok.add(1);
    recordResult(true, status, false, latency, { endpoint: op });
  } else if (outcome === "expected_conflict") {
    m.expectedConflict.add(1);
    recordErrorCode(errorCode);
    recordResult(true, status, true, latency, { endpoint: op });
  } else {
    m.unexpectedFail.add(1);
    recordErrorCode(errorCode);
    recordResult(false, status, false, latency, { endpoint: op });
  }
}

function recordSkip(op) {
  opMetrics[op].skipped.add(1);
}

function buildNoteSamples(baseDate) {
  const d1 = formatIsoDatePlusDays(baseDate, 3);
  const d2 = formatIsoDatePlusDays(baseDate, 7);
  return [
    `I promised Priya the roadmap by ${baseDate}.`,
    `I promised Ram the budget by ${d1}.\nI promised Priya the spec by ${d2}.`,
    `I agreed to send Maya the summary by ${d1}.`,
    "Maybe I could send Elena the draft next week.",
    "I did not promise Kenji the contract by Friday.",
  ];
}

function validateBriefClaim(claim, revokedNoteIds, checkRevoked) {
  if (!claim || !VALID_CLAIM_STATUSES.has(claim.status)) {
    return false;
  }
  if (claim.status === "supported") {
    if (
      typeof claim.source_note_id !== "string" ||
      claim.source_note_id.length === 0 ||
      typeof claim.span_start !== "number" ||
      typeof claim.span_end !== "number" ||
      claim.span_start < 0 ||
      claim.span_end <= claim.span_start ||
      claim.value === null ||
      !VALID_CHANGE_SOURCES.has(claim.change_source)
    ) {
      return false;
    }
    if (checkRevoked && revokedNoteIds.has(claim.source_note_id)) {
      return false;
    }
    return true;
  }
  return claim.value === null;
}

function validateBriefItems(items, revokedNoteIds, revokedCommitmentIds, checkRevoked) {
  if (!Array.isArray(items)) {
    return false;
  }
  for (let i = 0; i < items.length; i += 1) {
    const item = items[i];
    if (
      !item ||
      typeof item.commitment_id !== "string" ||
      item.commitment_id.length === 0 ||
      item.status !== "confirmed" ||
      typeof item.origin_note_id !== "string" ||
      item.origin_note_id.length === 0 ||
      typeof item.origin_span_start !== "number" ||
      typeof item.origin_span_end !== "number" ||
      item.origin_span_start < 0 ||
      item.origin_span_end <= item.origin_span_start
    ) {
      return false;
    }
    if (checkRevoked) {
      if (revokedNoteIds.has(item.origin_note_id) || revokedCommitmentIds.has(item.commitment_id)) {
        return false;
      }
    }
    if (
      !validateBriefClaim(item.promisor, revokedNoteIds, checkRevoked) ||
      !validateBriefClaim(item.recipient, revokedNoteIds, checkRevoked) ||
      !validateBriefClaim(item.item, revokedNoteIds, checkRevoked) ||
      !validateBriefClaim(item.due_date, revokedNoteIds, checkRevoked)
    ) {
      return false;
    }
    if (i > 0) {
      const prev = items[i - 1];
      const prevDue = prev.due_date.value;
      const currDue = item.due_date.value;
      if (prevDue === null && currDue !== null) {
        return false;
      }
      if (prevDue !== null && currDue !== null && currDue < prevDue) {
        return false;
      }
      if (prevDue === currDue && item.commitment_id < prev.commitment_id) {
        return false;
      }
    }
  }
  return true;
}

export const options = {
  vus: VUS,
  duration: DURATION,
  systemTags: DEFAULT_SYSTEM_TAGS,
  summaryTrendStats: DEFAULT_TREND_STATS,
  thresholds: {
    me_unexpected_error_rate: ["rate<0.02"],
    me_business_failure_rate: ["rate<0.02"],
    me_consistency_violations: ["count==0"],
    checks: ["rate>0.98"],
    "http_req_duration{endpoint:brief}": ["p(95)<400", "p(99)<1000"],
    "http_req_duration{endpoint:create_note}": ["p(95)<300", "p(99)<800"],
    "http_req_duration{endpoint:confirm}": ["p(95)<500", "p(99)<1200"],
    "http_req_duration{endpoint:changes}": ["p(95)<300", "p(99)<800"],
    me_op_brief_ok: [`count>=${MIN_BRIEF}`],
    me_op_changes_ok: [`count>=${MIN_CHANGES}`],
    me_op_create_note_ok: [`count>=${MIN_NOTE}`],
    me_op_extract_ok: [`count>=${MIN_EXTRACT}`],
    me_op_confirm_ok: [`count>=${MIN_CONFIRM}`],
    me_op_correction_ok: [`count>=${MIN_CORRECT}`],
    me_op_revoke_ok: [`count>=${MIN_REVOKE}`],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const runId = generateRunId();
  const baseDate = new Date().toISOString().slice(0, 10);
  const seedCount = WORKLOAD_PROFILE === "hot_user" ? 1 : VUS;
  const seeds = [];
  for (let i = 0; i < seedCount; i += 1) {
    const uid = userIdFor(runId, "mixed", i + 1);
    const seeded = seedConfirmedCommitment(
      uid,
      `mixed-${i}`,
      `I promised Priya the roadmap by ${baseDate}.`,
      runId,
    );
    seeds.push({ userId: uid, ...seeded });
  }
  return { preflight, runId, baseDate, seeds };
}

function getVuState(userId, seeds) {
  if (!stateByVu[__VU]) {
    const matched = seeds.find((s) => s.userId === userId);
    stateByVu[__VU] = {
      activeNotes: matched ? [matched.noteId] : [],
      unextractedNotes: [],
      pendingCandidates: [],
      commitments: matched
        ? [
            {
              id: matched.commitmentId,
              version: matched.version,
              originNoteId: matched.noteId,
              fieldNoteIds: [],
              dueDate: matched.dueDate,
            },
          ]
        : [],
      revokedNoteIds: new Set(),
      revokedCommitmentIds: new Set(),
      cursor: null,
      lastSeenPosition: 0,
      corrCounter: 0,
      noteCounter: 0,
    };
  }
  return stateByVu[__VU];
}

function removeFromArray(arr, value) {
  const idx = arr.indexOf(value);
  if (idx !== -1) {
    arr.splice(idx, 1);
  }
}

function pickRevocableNote(st) {
  if (st.activeNotes.length === 0) {
    return null;
  }
  const primaryOrigin = st.commitments.length === 1 ? st.commitments[0].originNoteId : null;
  for (let i = 0; i < st.activeNotes.length; i += 1) {
    const candidateNoteId = st.activeNotes[i];
    if (candidateNoteId !== primaryOrigin) {
      return candidateNoteId;
    }
  }
  if (st.activeNotes.length > 1) {
    return st.activeNotes[0];
  }
  return null;
}

function pruneRevokedState(st, revokedNoteId, affectedCommitmentIds, invalidatedCandidateIds) {
  st.revokedNoteIds.add(revokedNoteId);
  removeFromArray(st.activeNotes, revokedNoteId);
  removeFromArray(st.unextractedNotes, revokedNoteId);

  const invalidatedSet = new Set(invalidatedCandidateIds || []);
  st.pendingCandidates = st.pendingCandidates.filter(
    (c) => c.noteId !== revokedNoteId && !invalidatedSet.has(c.id),
  );

  const affectedSet = new Set(affectedCommitmentIds || []);
  const remaining = [];
  for (const comm of st.commitments) {
    const isAffected =
      affectedSet.has(comm.id) ||
      comm.originNoteId === revokedNoteId ||
      comm.fieldNoteIds.includes(revokedNoteId);
    if (isAffected) {
      if (comm.originNoteId === revokedNoteId) {
        st.revokedCommitmentIds.add(comm.id);
      }
    } else {
      remaining.push(comm);
    }
  }
  st.commitments = remaining;
}

function pickOperation() {
  const total =
    WEIGHTS.brief +
    WEIGHTS.note +
    WEIGHTS.extract +
    WEIGHTS.confirm +
    WEIGHTS.correct +
    WEIGHTS.revoke;
  const roll = Math.random() * total;
  let acc = WEIGHTS.brief;
  if (roll < acc) return "brief";
  acc += WEIGHTS.note;
  if (roll < acc) return "note";
  acc += WEIGHTS.extract;
  if (roll < acc) return "extract";
  acc += WEIGHTS.confirm;
  if (roll < acc) return "confirm";
  acc += WEIGHTS.correct;
  if (roll < acc) return "correct";
  return "revoke";
}

function runCreateNote(data, headers, st) {
  const samples = buildNoteSamples(data.baseDate);
  const text = samples[st.noteCounter % samples.length];
  st.noteCounter += 1;
  const res = http.post(`${BASE_URL}/notes`, JSON.stringify({ content: text }), {
    headers,
    tags: { endpoint: "create_note" },
  });
  const note = parseJsonSafe(res);
  const ok = check(res, {
    "note 201": (r) => r.status === 201,
    "note id present": () => note !== null && typeof note.id === "string" && note.id.length > 0,
  });
  if (ok) {
    st.activeNotes.push(note.id);
    st.unextractedNotes.push(note.id);
    recordOpOutcome("create_note", 201, "ok", res.timings.duration);
  } else {
    const code = note && typeof note.code === "string" ? note.code : null;
    recordOpOutcome("create_note", res.status, "unexpected_fail", res.timings.duration, code);
    logDiagnostic("create_note", res.status, code, note && note.message, "create_note_failed");
  }
}

function runChangesCheck(headers, st) {
  const url = st.cursor
    ? `${BASE_URL}/changes?after=${encodeURIComponent(st.cursor)}&limit=50`
    : `${BASE_URL}/changes?limit=50`;
  const chRes = http.get(url, { headers, tags: { endpoint: "changes" } });
  const ch = parseJsonSafe(chRes);
  let orderedOk = false;
  if (chRes.status === 200 && ch && Array.isArray(ch.events)) {
    orderedOk = true;
    let prevPos = st.lastSeenPosition;
    for (let i = 0; i < ch.events.length; i += 1) {
      const ev = ch.events[i];
      if (
        !ev ||
        typeof ev.id !== "string" ||
        typeof ev.position !== "number" ||
        typeof ev.event_type !== "string" ||
        ev.position <= prevPos
      ) {
        orderedOk = false;
        break;
      }
      prevPos = ev.position;
    }
    if (orderedOk) {
      st.lastSeenPosition = prevPos;
      if (ch.next_cursor) {
        st.cursor = ch.next_cursor;
      }
    }
  }
  const chOk = check(chRes, {
    "changes 200": (r) => r.status === 200,
    "changes ordered across pages": () => orderedOk,
  });
  if (chOk) {
    recordOpOutcome("changes", 200, "ok", chRes.timings.duration);
  } else {
    const code = ch && typeof ch.code === "string" ? ch.code : null;
    consistencyViolations.add(1);
    recordOpOutcome("changes", chRes.status, "unexpected_fail", chRes.timings.duration, code);
    logDiagnostic("changes", chRes.status, code, ch && ch.message, `prev=${st.lastSeenPosition}`);
  }
}

function runBrief(headers, st) {
  const res = http.get(`${BASE_URL}/brief`, { headers, tags: { endpoint: "brief" } });
  const body = parseJsonSafe(res);
  const checkRevoked = true;
  const validItems =
    res.status === 200 &&
    body !== null &&
    validateBriefItems(body.items, st.revokedNoteIds, st.revokedCommitmentIds, checkRevoked);
  const ok = check(res, {
    "brief 200": (r) => r.status === 200,
    "brief provenance and ordering valid": () => validItems,
  });
  if (res.status === 200 && !validItems) {
    consistencyViolations.add(1);
  }
  if (ok) {
    recordOpOutcome("brief", 200, "ok", res.timings.duration);
  } else {
    const code = body && typeof body.code === "string" ? body.code : null;
    recordOpOutcome("brief", res.status, "unexpected_fail", res.timings.duration, code);
    logDiagnostic("brief", res.status, code, body && body.message, "brief_invalid");
  }
  if (__ITER % 5 === 0) {
    runChangesCheck(headers, st);
  }
}

function runExtract(headers, st) {
  let noteId = null;
  if (st.unextractedNotes.length > 0) {
    noteId = st.unextractedNotes.shift();
  } else if (st.activeNotes.length > 0) {
    noteId = st.activeNotes[st.activeNotes.length - 1];
  }
  if (!noteId) {
    recordSkip("extract");
    return;
  }
  const res = http.post(
    `${BASE_URL}/notes/${noteId}/extract`,
    JSON.stringify({ mode: EXTRACTION_MODE }),
    { headers, tags: { endpoint: "extract" } },
  );
  const ext = parseJsonSafe(res);
  if (res.status === 200) {
    const valid = ext !== null && Array.isArray(ext.candidates) && ext.note_id === noteId;
    const ok = check(res, { "extract 200 valid": () => valid });
    if (ok) {
      for (const c of ext.candidates) {
        if (c.status === "pending" && !st.pendingCandidates.some((p) => p.id === c.id)) {
          st.pendingCandidates.push({ id: c.id, noteId });
        }
      }
      recordOpOutcome("extract", 200, "ok", res.timings.duration);
    } else {
      consistencyViolations.add(1);
      recordOpOutcome("extract", 200, "unexpected_fail", res.timings.duration, "invalid_200_body");
      logDiagnostic("extract", 200, "invalid_200_body", "Invalid extract payload", "");
    }
    return;
  }
  const code = ext && typeof ext.code === "string" ? ext.code : null;
  if (res.status === 409 && code === "note_revoked" && WORKLOAD_PROFILE === "hot_user") {
    pruneRevokedState(st, noteId, [], []);
    check(res, { "extract expected hot_user note_revoked": () => true });
    recordOpOutcome("extract", 409, "expected_conflict", res.timings.duration, code);
    return;
  }
  check(res, { "extract valid outcome": () => false });
  recordOpOutcome("extract", res.status, "unexpected_fail", res.timings.duration, code);
  logDiagnostic("extract", res.status, code, ext && ext.message, "extract_failed");
}

function runConfirm(data, userId, st) {
  if (st.pendingCandidates.length === 0) {
    recordSkip("confirm");
    return;
  }
  const cand = st.pendingCandidates.shift();
  const idemKey = `${data.runId}-m-${__VU}-${__ITER}-${cand.id.slice(0, 8)}`;
  const res = http.post(`${BASE_URL}/candidates/${cand.id}/confirm`, JSON.stringify({}), {
    headers: userHeaders(userId, { "Idempotency-Key": idemKey }),
    tags: { endpoint: "confirm" },
  });
  const body = parseJsonSafe(res);
  const etag = getHeaderCaseInsensitive(res.headers, "ETag");
  if (res.status === 201) {
    const valid =
      body !== null &&
      body.commitment !== undefined &&
      body.commitment !== null &&
      typeof body.commitment.id === "string" &&
      body.commitment.version === 1 &&
      body.task !== undefined &&
      body.task !== null &&
      typeof body.task.id === "string" &&
      body.idempotency_replayed === false &&
      etag === '"1"';
    const ok = check(res, { "confirm 201 valid": () => valid });
    if (ok) {
      st.commitments.push({
        id: body.commitment.id,
        version: body.commitment.version,
        originNoteId: cand.noteId,
        fieldNoteIds: [],
        dueDate: body.commitment.due_date,
      });
      recordOpOutcome("confirm", 201, "ok", res.timings.duration);
    } else {
      consistencyViolations.add(1);
      recordOpOutcome("confirm", 201, "unexpected_fail", res.timings.duration, "invalid_201_body");
      logDiagnostic("confirm", 201, "invalid_201_body", "Invalid confirm payload", `etag=${etag}`);
    }
    return;
  }
  const code = body && typeof body.code === "string" ? body.code : null;
  if (
    res.status === 409 &&
    WORKLOAD_PROFILE === "hot_user" &&
    (code === "candidate_already_confirmed" || code === "note_revoked")
  ) {
    check(res, { "confirm expected hot_user 409": () => true });
    recordOpOutcome("confirm", 409, "expected_conflict", res.timings.duration, code);
    return;
  }
  check(res, { "confirm valid outcome": () => false });
  recordOpOutcome("confirm", res.status, "unexpected_fail", res.timings.duration, code);
  logDiagnostic("confirm", res.status, code, body && body.message, "confirm_failed");
}

function runCorrection(data, userId, headers, st) {
  if (st.commitments.length === 0) {
    recordSkip("correction");
    return;
  }
  const target = st.commitments[st.commitments.length - 1];
  st.corrCounter += 1;
  const targetDate = formatIsoDatePlusDays(data.baseDate, 3 + (st.corrCounter % 28));
  const prefix = "Deadline moved to ";
  const corrText = `${prefix}${targetDate}.`;
  const spanStart = prefix.length;
  const spanEnd = spanStart + targetDate.length;

  const noteRes = http.post(`${BASE_URL}/notes`, JSON.stringify({ content: corrText }), {
    headers,
    tags: { endpoint: "create_note" },
  });
  const noteBody = parseJsonSafe(noteRes);
  const noteOk = check(noteRes, {
    "correction note 201": (r) => r.status === 201,
    "correction note id present": () => noteBody !== null && typeof noteBody.id === "string",
  });
  if (!noteOk) {
    const code = noteBody && typeof noteBody.code === "string" ? noteBody.code : null;
    recordOpOutcome(
      "create_note",
      noteRes.status,
      "unexpected_fail",
      noteRes.timings.duration,
      code,
    );
    logDiagnostic("create_note", noteRes.status, code, noteBody && noteBody.message, "corr_note");
    return;
  }
  recordOpOutcome("create_note", 201, "ok", noteRes.timings.duration);
  const corrNoteId = noteBody.id;

  const res = http.post(
    `${BASE_URL}/commitments/${target.id}/corrections`,
    JSON.stringify({
      source_note_id: corrNoteId,
      expected_version: target.version,
      corrected_fields: [
        {
          field_name: "due_date",
          value: targetDate,
          span_start: spanStart,
          span_end: spanEnd,
        },
      ],
    }),
    {
      headers: userHeaders(userId, { "If-Match": `"${target.version}"` }),
      tags: { endpoint: "correction" },
    },
  );
  const body = parseJsonSafe(res);
  const etag = getHeaderCaseInsensitive(res.headers, "ETag");
  if (res.status === 200) {
    const expectedVersion = target.version + 1;
    const valid =
      body !== null &&
      body.id === target.id &&
      body.version === expectedVersion &&
      body.due_date === targetDate &&
      body.due_date_status === "known" &&
      etag === `"${expectedVersion}"`;
    const ok = check(res, { "correction 200 valid": () => valid });
    if (ok) {
      target.version = body.version;
      target.dueDate = targetDate;
      if (!target.fieldNoteIds.includes(corrNoteId)) {
        target.fieldNoteIds.push(corrNoteId);
      }
      recordOpOutcome("correction", 200, "ok", res.timings.duration);
    } else {
      consistencyViolations.add(1);
      recordOpOutcome(
        "correction",
        200,
        "unexpected_fail",
        res.timings.duration,
        "invalid_200_body",
      );
      logDiagnostic(
        "correction",
        200,
        "invalid_200_body",
        "Invalid correction payload",
        `etag=${etag}`,
      );
    }
    return;
  }
  const code = body && typeof body.code === "string" ? body.code : null;
  if (
    WORKLOAD_PROFILE === "hot_user" &&
    ((res.status === 412 && code === "version_conflict") ||
      (res.status === 409 && (code === "commitment_unsupported" || code === "note_revoked")))
  ) {
    check(res, { "correction expected hot_user conflict": () => true });
    recordOpOutcome("correction", res.status, "expected_conflict", res.timings.duration, code);
    return;
  }
  check(res, { "correction valid outcome": () => false });
  recordOpOutcome("correction", res.status, "unexpected_fail", res.timings.duration, code);
  logDiagnostic("correction", res.status, code, body && body.message, "correction_failed");
}

function runRevoke(headers, st) {
  const revokeId = pickRevocableNote(st);
  if (!revokeId) {
    recordSkip("revoke");
    return;
  }
  const res = http.post(
    `${BASE_URL}/notes/${revokeId}/revoke`,
    JSON.stringify({ reason: "benchmark_revocation" }),
    { headers, tags: { endpoint: "revoke" } },
  );
  const body = parseJsonSafe(res);
  if (res.status === 200) {
    const valid =
      body !== null &&
      body.note_id === revokeId &&
      Array.isArray(body.affected_commitment_ids) &&
      Array.isArray(body.invalidated_candidate_ids);
    const ok = check(res, { "revoke 200 valid": () => valid });
    if (ok) {
      pruneRevokedState(
        st,
        revokeId,
        body.affected_commitment_ids,
        body.invalidated_candidate_ids,
      );
      recordOpOutcome("revoke", 200, "ok", res.timings.duration);
    } else {
      consistencyViolations.add(1);
      recordOpOutcome("revoke", 200, "unexpected_fail", res.timings.duration, "invalid_200_body");
      logDiagnostic("revoke", 200, "invalid_200_body", "Invalid revoke payload", "");
    }
    return;
  }
  const code = body && typeof body.code === "string" ? body.code : null;
  check(res, { "revoke valid outcome": () => false });
  recordOpOutcome("revoke", res.status, "unexpected_fail", res.timings.duration, code);
  logDiagnostic("revoke", res.status, code, body && body.message, "revoke_failed");
}

export default function (data) {
  const userId = userIdFor(data.runId, "mixed");
  const headers = userHeaders(userId);
  const st = getVuState(userId, data.seeds);
  const op = pickOperation();

  if (op === "brief") {
    runBrief(headers, st);
    return;
  }
  if (op === "note") {
    runCreateNote(data, headers, st);
    return;
  }
  if (op === "extract") {
    runExtract(headers, st);
    return;
  }
  if (op === "confirm") {
    runConfirm(data, userId, st);
    return;
  }
  if (op === "correct") {
    runCorrection(data, userId, headers, st);
    return;
  }
  runRevoke(headers, st);
}

function metricCount(metrics, name) {
  return metrics[name] && metrics[name].values ? metrics[name].values.count || 0 : 0;
}

function metricTrend(metrics, name) {
  return metrics[name] && metrics[name].values ? metrics[name].values : null;
}

export function handleSummary(data) {
  const metrics = data.metrics || {};
  const operationSummary = {};
  for (const op of OPS) {
    const lat = metricTrend(metrics, `me_op_${op}_latency_ms`);
    operationSummary[op] = {
      attempted: metricCount(metrics, `me_op_${op}_attempted`),
      ok: metricCount(metrics, `me_op_${op}_ok`),
      expected_conflict: metricCount(metrics, `me_op_${op}_expected_conflict`),
      unexpected_fail: metricCount(metrics, `me_op_${op}_unexpected_fail`),
      skipped: metricCount(metrics, `me_op_${op}_skipped`),
      latency_ms: lat
        ? {
            min: lat.min,
            avg: lat.avg,
            p50: lat["p(50)"],
            p90: lat["p(90)"],
            p95: lat["p(95)"],
            p99: lat["p(99)"],
            max: lat.max,
          }
        : null,
    };
  }
  const errorCodes = {};
  for (const code of KNOWN_ERROR_CODES) {
    const cnt = metricCount(metrics, `me_err_${code}`);
    if (cnt > 0) {
      errorCodes[code] = cnt;
    }
  }
  return buildSummary("mixed_workload", data, {
    vus: VUS,
    duration: DURATION,
    weights: WEIGHTS,
    min_coverage: {
      brief: MIN_BRIEF,
      changes: MIN_CHANGES,
      create_note: MIN_NOTE,
      extract: MIN_EXTRACT,
      confirm: MIN_CONFIRM,
      correction: MIN_CORRECT,
      revoke: MIN_REVOKE,
    },
    base_date: (data.setup_data && data.setup_data.baseDate) || null,
    operation_summary: operationSummary,
    error_codes: errorCodes,
  });
}
