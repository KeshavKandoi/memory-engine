import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  vus: 1,
  duration: "15s",
  thresholds: {
    http_req_failed: ["rate==0"],
  },
};

export default function () {
  const user = `smoke-${__VU}`;
  const headers = { "Content-Type": "application/json", "X-User-ID": user };

  const health = http.get(`${BASE_URL}/health`);
  check(health, { "health 200": (r) => r.status === 200 });

  const noteRes = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers },
  );
  check(noteRes, { "note 201": (r) => r.status === 201 });
  const noteId = noteRes.json("id");

  const extRes = http.post(
    `${BASE_URL}/notes/${noteId}/extract`,
    JSON.stringify({ mode: "rules" }),
    { headers },
  );
  check(extRes, { "extract 200": (r) => r.status === 200 });

  const briefRes = http.get(`${BASE_URL}/brief`, { headers });
  check(briefRes, { "brief 200": (r) => r.status === 200 });
}
