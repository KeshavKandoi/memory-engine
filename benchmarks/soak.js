import http from "k6/http";
import { check, sleep } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  vus: 10,
  duration: "5m",
};

export default function () {
  const headers = { "Content-Type": "application/json", "X-User-ID": `soak-${__VU}` };
  const res = http.post(
    `${BASE_URL}/notes`,
    JSON.stringify({ content: "I promised Priya the roadmap by today." }),
    { headers },
  );
  check(res, { "note 201": (r) => r.status === 201 });
  const brief = http.get(`${BASE_URL}/brief`, { headers });
  check(brief, { "brief 200": (r) => r.status === 200 });
  sleep(0.2);
}
