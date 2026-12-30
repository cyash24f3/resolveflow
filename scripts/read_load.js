// Local demo only. One guest session, read-only after setup.
import http from "k6/http";
import { check, sleep, fail } from "k6";
const base = "http://host.docker.internal:51289/api/v1";
export const options = {
  stages: [
    { duration: "10s", target: 4 },
    { duration: "30s", target: 8 },
    { duration: "5s", target: 0 },
  ],
  thresholds: { http_req_failed: ["rate==0"], checks: ["rate==1"] },
  summaryTrendStats: ["med", "p(95)", "max"],
};
export function setup() {
  const response = http.post(
    base + "/auth/guest",
    JSON.stringify({ role: "operator" }),
    { headers: { "Content-Type": "application/json" } },
  );
  if (response.status !== 200)
    fail("Start a local disposable guest demo with insecure cookies");
  const cookie = response.cookies.rf_session[0].value;
  const create = http.post(
    base + "/runs",
    JSON.stringify({
      mode: "baseline",
      idempotency_key: "k6-read-test",
      customer_id: response.json().customers[0],
      message: "Which order did I place?",
    }),
    {
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": response.json().csrf,
      },
      cookies: { rf_session: cookie },
    },
  );
  if (create.status !== 201) fail("Guest setup failed");
  return cookie;
}
export default function (cookie) {
  const path = __ITER % 2 === 0 ? "/runs" : "/sandbox";
  const r = http.get(base + path, { cookies: { rf_session: cookie } });
  check(r, {
    "scoped records received": (res) =>
      res.status === 200 &&
      (path === "/runs"
        ? res.json().items.length === 1
        : res.json().orders.length === 3),
  });
  sleep(0.25);
}
