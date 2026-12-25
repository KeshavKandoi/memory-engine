import http from "k6/http";
import { check } from "k6";
import {
  BASE_URL,
  EXTRACTION_MODE,
  RUN_ID,
  WORKLOAD_PROFILE,
  buildSummary,
  consistencyViolations,
  parseJsonSafe,
  recordResult,
  runUserId,
  seedConfirmedCommitment,
  userHeaders,
  verifyTargetServer,
} from "./common.js";

const VUS = Number(__ENV.VUS || 10);
const DURATION = __ENV.DURATION || "45s";

const WEIGHTS = {
  brief: Number(__ENV.W_BRIEF || (WORKLOAD_PROFILE === "read_heavy" ? 70 : WORKLOAD_PROFILE === "write_heavy" ? 15 : 40)),
  note: Number(__ENV.W_NOTE || (WORKLOAD_PROFILE === "read_heavy" ? 10 : WORKLOAD_PROFILE === "write_heavy" ? 30 : 20)),
  extract: Number(__ENV.W_EXTRACT || 15),
  confirm: Number(__ENV.W_CONFIRM || (WORKLOAD_PROFILE === "write_heavy" ? 20 : 10)),
  correct: Number(__ENV.W_CORRECT || 10),
  revoke: Number(__ENV.W_REVOKE || 5),
};

const NOTE_SAMPLES = [
  "I promised Priya the roadmap by today.",
  "I promised Ram the budget by 24 December.\nI promised Priya the spec by 28 December.",
  "Maybe I could send Elena the draft next week.",
  "I did not promise Kenji the contract by Friday.",
];

const stateByVu = {};

export const options = {
  vus: VUS,
  duration: DURATION,
  thresholds: {
    me_unexpected_error_rate: ["rate<0.02"],
    me_business_failure_rate: ["rate<0.02"],
    me_consistency_violations: ["count==0"],
    checks: ["rate>0.98"],
    "http_req_duration{endpoint:brief}": ["p(95)<400", "p(99)<1000"],
    "http_req_duration{endpoint:create_note}": ["p(95)<300", "p(99)<800"],
    "http_req_duration{endpoint:confirm}": ["p(95)<500", "p(99)<1200"],
    "http_req_duration{endpoint:changes}": ["p(95)<300", "p(99)<800"],
  },
};

export function setup() {
  const preflight = verifyTargetServer();
  const seeds = [];
  const seedCount = Math.min(VUS, 20);
  for (let i = 0; i < seedCount; i += 1) {
    const uid = runUserId("mixed", i + 1);
    seeds.push({ userId: uid, ...seedConfirmedCommitment(uid, `mixed-${i}`) });
  }
  return { preflight, seeds };
}

function getVuState(userId, seeds) {
  if (!stateByVu[__VU]) {
    const matched = seeds.find((s) => s.userId === userId);
    stateByVu[__VU] = {
      noteIds: matched ? [matched.noteId] : [],
      candidateIds: [],
      commitments: matched ? [{ id: matched.commitmentId, version: matched.version }] : [],
      cursor: null,
    };
  }
  return stateByVu[__VU];
}

function pickOperation() {
  const total =
    WEIGHTS.brief + WEIGHTS.note + WEIGHTS.extract + WEIGHTS.confirm + WEIGHTS.correct + WEIGHTS.revoke;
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

export default function (data) {
  const userId = runUserId("mixed");
  const headers = userHeaders(userId);
  const st = getVuState(userId, data.seeds);
  const op = pickOperation();

  if (op === "brief") {
    const res = http.get(`${BASE_URL}/brief`, { headers, tags: { endpoint: "brief" } });
    const body = parseJsonSafe(res);
    const ok = check(res, {
      "brief 200": (r) => r.status === 200,
      "brief valid": () => body && Array.isArray(body.items),
    });
    if (ok && body.items.some((i) => !i.item || !i.item.source_note_id)) {
      consistencyViolations.add(1);
    }
    recordResult(ok, res.status, false, res.timings.duration, { endpoint: "brief" });
    if (__ITER % 5 === 0) {
      const url = st.cursor
        ? `${BASE_URL}/changes?after=${encodeURIComponent(st.cursor)}&limit=50`
        : `${BASE_URL}/changes?limit=50`;
      const chRes = http.get(url, { headers, tags: { endpoint: "changes" } });
      const ch = parseJsonSafe(chRes);
      const chOk = check(chRes, {
        "changes 200": (r) => r.status === 200,
        "changes ordered": () => {
          if (!ch || !Array.isArray(ch.events)) return false;
          for (let i = 1; i < ch.events.length; i += 1) {
            if (ch.events[i].position <= ch.events[i - 1].position) return false;
          }
          return true;
        },
      });
      if (chOk && ch.next_cursor) st.cursor = ch.next_cursor;
      if (!chOk) consistencyViolations.add(1);
      recordResult(chOk, chRes.status, false, chRes.timings.duration, { endpoint: "changes" });
    }
    return;
  }

  if (op === "note" || st.noteIds.length === 0) {
    const text = NOTE_SAMPLES[__ITER % NOTE_SAMPLES.length];
    const res = http.post(`${BASE_URL}/notes`, JSON.stringify({ content: text }), {
      headers,
      tags: { endpoint: "create_note" },
    });
    const note = parseJsonSafe(res);
    const ok = check(res, {
      "note 201": (r) => r.status === 201,
      "note id present": () => note && typeof note.id === "string",
    });
    if (ok) st.noteIds.push(note.id);
    recordResult(ok, res.status, false, res.timings.duration, { endpoint: "create_note" });
    return;
  }

  if (op === "extract") {
    const noteId = st.noteIds[st.noteIds.length - 1];
    const res = http.post(
      `${BASE_URL}/notes/${noteId}/extract`,
      JSON.stringify({ mode: EXTRACTION_MODE }),
      { headers, tags: { endpoint: "extract" } },
    );
    const ext = parseJsonSafe(res);
    const ok = check(res, {
      "extract 200 or expected revoked 409": (r) => r.status === 200 || r.status === 409,
    });
    if (res.status === 200 && ext && Array.isArray(ext.candidates)) {
      for (const c of ext.candidates) {
        if (c.status === "pending" && !st.candidateIds.includes(c.id)) {
          st.candidateIds.push(c.id);
        }
      }
      recordResult(true, 200, false, res.timings.duration, { endpoint: "extract" });
    } else if (res.status === 409) {
      recordResult(true, 409, true, res.timings.duration, { endpoint: "extract" });
    } else {
      recordResult(ok && false, res.status, false, res.timings.duration, { endpoint: "extract" });
    }
    return;
  }

  if (op === "confirm" && st.candidateIds.length > 0) {
    const candId = st.candidateIds.shift();
    const res = http.post(`${BASE_URL}/candidates/${candId}/confirm`, JSON.stringify({}), {
      headers: userHeaders(userId, { "Idempotency-Key": `${RUN_ID}-m-${__VU}-${__ITER}` }),
      tags: { endpoint: "confirm" },
    });
    const body = parseJsonSafe(res);
    if (res.status === 201 && body && body.commitment && body.task) {
      st.commitments.push({ id: body.commitment.id, version: body.commitment.version });
      recordResult(true, 201, false, res.timings.duration, { endpoint: "confirm" });
    } else if (res.status === 409) {
      recordResult(true, 409, true, res.timings.duration, { endpoint: "confirm" });
    } else {
      recordResult(false, res.status, false, res.timings.duration, { endpoint: "confirm" });
    }
    return;
  }

  if (op === "correct" && st.commitments.length > 0) {
    const target = st.commitments[0];
    const corrText = "Deadline moved to 28 December.";
    const noteRes = http.post(`${BASE_URL}/notes`, JSON.stringify({ content: corrText }), {
      headers,
      tags: { endpoint: "create_note" },
    });
    if (noteRes.status !== 201) {
      recordResult(false, noteRes.status, false, noteRes.timings.duration, { endpoint: "create_note" });
      return;
    }
    const corrNoteId = noteRes.json("id");
    const res = http.post(
      `${BASE_URL}/commitments/${target.id}/corrections`,
      JSON.stringify({
        source_note_id: corrNoteId,
        expected_version: target.version,
        corrected_fields: [
          {
            field_name: "due_date",
            value: "2026-12-28",
            span_start: 18,
            span_end: 29,
          },
        ],
      }),
      {
        headers: userHeaders(userId, { "If-Match": `"${target.version}"` }),
        tags: { endpoint: "correction" },
      },
    );
    const body = parseJsonSafe(res);
    if (res.status === 200 && body && body.version) {
      target.version = body.version;
      recordResult(true, 200, false, res.timings.duration, { endpoint: "correction" });
    } else if (res.status === 409 || res.status === 412) {
      recordResult(true, res.status, true, res.timings.duration, { endpoint: "correction" });
    } else {
      recordResult(false, res.status, false, res.timings.duration, { endpoint: "correction" });
    }
    return;
  }

  if (st.noteIds.length > 1) {
    const revokeId = st.noteIds.shift();
    const res = http.post(
      `${BASE_URL}/notes/${revokeId}/revoke`,
      JSON.stringify({ reason: "benchmark_revocation" }),
      { headers, tags: { endpoint: "revoke" } },
    );
    const body = parseJsonSafe(res);
    const ok = check(res, {
      "revoke 200": (r) => r.status === 200,
      "revoke valid": () => body && body.note_id === revokeId,
    });
    recordResult(ok, res.status, false, res.timings.duration, { endpoint: "revoke" });
  }
}

export function handleSummary(data) {
  return buildSummary("mixed_workload", data, {
    vus: VUS,
    duration: DURATION,
    weights: WEIGHTS,
  });
}
