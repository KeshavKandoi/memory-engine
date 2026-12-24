import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  stages: [
    { duration: "10s", target: 5 },
    { duration: "5s", target: 80 },
    { duration: "20s", target: 80 },
    { duration: "5s", target: 5 },
    { duration: "10s", target: 0 },
  ],
};

export default function () {
  const headers = { "Content-Type": "application/json", "X-User-ID": `spike-${__VU}` };
  const res = http.get(`${BASE_URL}/brief`, { headers });
  check(res, { "brief ok": (r) => r.status === 200 });
}
