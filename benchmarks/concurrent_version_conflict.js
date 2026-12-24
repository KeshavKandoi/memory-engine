import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  vus: 20,
  iterations: 20,
};

export function setup() {
  const headers = { "Content-Type": "application/json", "X-User-ID": "ver-race-user" };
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
  const conf = http.post(
    `${BASE_URL}/candidates/${ext.json("candidates.0.id")}/confirm`,
    JSON.stringify({}),
    { headers: { ...headers, "Idempotency-Key": "ver-race-init" } },
  );
  return { commitmentId: conf.json("commitment.id") };
}

export default function (data) {
  const res = http.patch(
    `${BASE_URL}/commitments/${data.commitmentId}`,
    JSON.stringify({ task_status: "completed" }),
    {
      headers: {
        "Content-Type": "application/json",
        "X-User-ID": "ver-race-user",
        "If-Match": '"1"',
      },
    },
  );
  check(res, {
    "200 or expected 412": (r) => r.status === 200 || r.status === 412,
  });
}
