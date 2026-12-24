import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  stages: [
    { duration: "15s", target: 10 },
    { duration: "45s", target: 25 },
    { duration: "15s", target: 0 },
  ],
  thresholds: {
    http_req_failed: ["rate<0.01"],
  },
};

export default function () {
  const headers = { "Content-Type": "application/json", "X-User-ID": `load-${__VU}` };
  const noteRes = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers },
  );
  check(noteRes, { "note 201": (r) => r.status === 201 });
  const briefRes = http.get(`${BASE_URL}/brief`, { headers });
  check(briefRes, { "brief 200": (r) => r.status === 200 });
}
