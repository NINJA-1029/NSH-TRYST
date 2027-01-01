"""Run inside the network-isolated image."""
import json
import time
import urllib.request
from model import starter


def request(path, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request("http://127.0.0.1:8000/api/" + path, body,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=35) as response:
        return json.load(response)


for attempt in range(60):
    try:
        assert request("health")["status"] == "ok"
        break
    except urllib.error.URLError:
        if attempt == 59:
            raise
        time.sleep(.5)
assert request("scenario/load", starter())["activity_count"] == 60
plan = request("schedule/optimize", {"seed": 42027, "iterations": 2})
assert plan["assignments"]
report = request("schedule/evaluate", {"seed": 99101, "num_samples": 512})
assert report["mc_samples"] == 512 and 0 <= report["robustness"] <= 1
print(json.dumps(report))
