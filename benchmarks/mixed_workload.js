import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";

export const options = {
  vus: 20,
  duration: "45s",
};

export default function () {
  const user = `mixed-${__VU}`;
  const headers = { "Content-Type": "application/json", "X-User-ID": user };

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
  const candId = extRes.json("candidates.0.id");

  const confRes = http.post(
    `${BASE_URL}/candidates/${candId}/confirm`,
    JSON.stringify({}),
    { headers: { ...headers, "Idempotency-Key": `mixed-${__VU}-${__ITER}` } },
  );
  check(confRes, { "confirm 201": (r) => r.status === 201 });

  const briefRes = http.get(`${BASE_URL}/brief`, { headers });
  check(briefRes, { "brief 200": (r) => r.status === 200 });

  const changesRes = http.get(`${BASE_URL}/changes?limit=20`, { headers });
  check(changesRes, { "changes 200": (r) => r.status === 200 });
}
