import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  stages: [
    { duration: "15s", target: 20 },
    { duration: "30s", target: 50 },
    { duration: "30s", target: 100 },
    { duration: "15s", target: 0 },
  ],
};

export default function () {
  const headers = { "Content-Type": "application/json", "X-User-ID": `stress-${__VU}` };
  const res = http.get(`${BASE_URL}/brief`, { headers });
  check(res, { "brief ok": (r) => r.status === 200 });
}
