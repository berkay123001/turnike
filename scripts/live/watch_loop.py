"""watch_loop.py <project> <iid> [max_minutes]: watch an MR's pipelines; play turnike-approve / turnike-approve-entry
once when the matching gate job's trace says `decision exit=10`; stop when turnike-verify finished or time is up.
Used for the live Supervised loops (INTEGRATION.md); the person approving is the token's account."""
import json, re, subprocess, sys, time

project, iid = sys.argv[1], sys.argv[2]
limit = float(sys.argv[3]) * 60 if len(sys.argv) > 3 else 45 * 60
APPROVE = {"turnike-exit": "turnike-approve", "turnike-entry": "turnike-approve-entry"}


def api(path, method="GET"):
    return subprocess.run(["glab", "api", "-X", method, path], capture_output=True, text=True).stdout


played, seen_verify, start = set(), False, time.time()
while time.time() - start < limit:
    try:
        pipelines = json.loads(api(f"projects/{project}/merge_requests/{iid}/pipelines?per_page=10"))
    except ValueError:
        time.sleep(30); continue
    for p in pipelines[:4]:
        try:
            jobs = json.loads(api(f"projects/{project}/pipelines/{p['id']}/jobs?per_page=50"))
        except ValueError:
            continue
        by_name = {j["name"]: j for j in jobs}
        for gate, approve in APPROVE.items():
            g, a = by_name.get(gate), by_name.get(approve)
            if not g or not a or g["status"] not in ("success", "failed") or a["status"] != "manual" or a["id"] in played:
                continue
            trace = api(f"projects/{project}/jobs/{g['id']}/trace")
            if re.search(r"decision exit=10\b", trace):
                print(time.strftime("%H:%M:%S"), f"pipeline {p['id']}: {gate} held -> playing {approve} {a['id']}", flush=True)
                api(f"projects/{project}/jobs/{a['id']}/play", "POST"); played.add(a["id"])
        v = by_name.get("turnike-verify")
        if v and v["status"] in ("success", "failed") and not seen_verify:
            seen_verify = True
            trace = api(f"projects/{project}/jobs/{v['id']}/trace")
            line = [l for l in trace.splitlines() if "decision exit=" in l or "Receipt" in l][-2:]
            print(time.strftime("%H:%M:%S"), f"pipeline {p['id']}: turnike-verify {v['status']}: {' | '.join(line)[:300]}", flush=True)
    print(time.strftime("%H:%M:%S"), "pipelines:", [(p["id"], p["status"], p["sha"][:7]) for p in pipelines[:4]], flush=True)
    if seen_verify:
        break
    time.sleep(45)
print("watcher done", flush=True)
