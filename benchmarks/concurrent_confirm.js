import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  vus: 20,
  iterations: 20,
};

export function setup() {
  const headers = { "Content-Type": "application/json", "X-User-ID": "race-user" };
  const note = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers },
  );
  const ext = http.post(
    `${BASE_URL}/notes/${note.json("id")}/extract`,
    JSON.stringify({ mode: "rules" }),
    { headers },
  );
  return { candidateId: ext.json("candidates.0.id") };
}

export default function (data) {
  const mode = __ENV.KEY_MODE || "different";
  const key = mode === "same" ? "shared-race-key" : `diff-race-key-${__VU}`;
  const res = http.post(
    `${BASE_URL}/candidates/${data.candidateId}/confirm`,
    JSON.stringify({}),
    {
      headers: {
        "Content-Type": "application/json",
        "X-User-ID": "race-user",
        "Idempotency-Key": key,
      },
    },
  );
  check(res, {
    "201 or expected 409": (r) => r.status === 201 || (mode === "different" && r.status === 409),
  });
}
