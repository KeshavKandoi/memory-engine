import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  executor: "ramping-arrival-rate",
  startRate: 20,
  timeUnit: "1s",
  preAllocatedVUs: 50,
  maxVUs: 200,
  stages: [
    { target: 50, duration: "20s" },
    { target: 100, duration: "20s" },
    { target: 200, duration: "20s" },
    { target: 400, duration: "20s" },
  ],
};

export default function () {
  const headers = { "X-User-ID": `bp-${__VU}` };
  const res = http.get(`${BASE_URL}/brief`, { headers });
  check(res, { "brief ok": (r) => r.status === 200 });
}
