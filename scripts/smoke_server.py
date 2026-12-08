"""End-to-end smoke test against a real uvicorn process in demo mode."""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = "/workspace/work/k-company-graph"
PORT = 8077
BASE = f"http://127.0.0.1:{PORT}"

env = {
    **os.environ,
    "KCG_DATABASE_URL": "sqlite:///./data/smoke.db",
    "KCG_DEMO_MODE": "1",
    "KCG_ADMIN_TOKEN": "smoketoken",
}
for path in ("data/smoke.db",):
    try:
        os.remove(os.path.join(ROOT, path))
    except FileNotFoundError:
        pass

proc = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
    cwd=ROOT,
    env=env,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
)


def call(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


try:
    for _ in range(50):
        try:
            status, health = call("GET", "/health")
            if status == 200:
                break
        except Exception:
            time.sleep(0.2)
    else:
        raise SystemExit("server did not start")

    print("health:", health["status"], health["demo_mode"], health["service"])

    status, created = call(
        "POST", "/v1/admin/keys", {"label": "smoke", "plan": "starter"}, {"X-Admin-Token": "smoketoken"}
    )
    print("create key:", status, created["prefix"])
    key = created["api_key"]
    auth = {"X-API-Key": key}

    status, company = call("GET", "/v1/companies/123-45-67891", headers=auth)
    data = company["data"]
    print(
        "company:",
        status,
        data["name"],
        data["nts_status"],
        data["tax_type"],
        "disclosures=%d" % len(data["disclosures"]),
        "contracts=%d" % len(data["contracts"]),
        "sources=%s" % [s["status"] for s in company["meta"]["sources"]],
        "risk=%s" % data["risk_flags"],
    )

    status, watch = call(
        "POST",
        "/v1/watches",
        {"biz_no": "123-45-67891", "callback_url": "https://hooks.example.com/kcg"},
        auth,
    )
    print("watch:", status, watch["id"], "snapshot.status=", watch["snapshot"]["status"], "secret_len=", len(watch["secret"]))

    status, check = call("POST", f"/v1/watches/{watch['id']}/check", headers=auth)
    print("check:", status, "events=", len(check["events"]), "deliveries=", [(d["status"], d["error"]) for d in check["deliveries"]])

    status, usage = call("GET", "/v1/usage", headers=auth)
    print("usage:", status, usage["quota_used"], "/", usage["quota_limit"])

    status, body = call("GET", "/v1/companies/123-45-67890", headers=auth)
    print("invalid checksum:", status, body["error"]["code"])

    status, body = call("GET", "/v1/companies/123-45-67891")
    print("no key:", status, body["error"]["code"])

    with urllib.request.urlopen(BASE + "/openapi.json", timeout=10) as response:
        spec = json.loads(response.read())
    print("openapi:", len(spec["paths"]), "paths")
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
