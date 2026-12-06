"""commit_file.py <project> <branch> <message> <repo-path> <local-file>: create or update one file on a branch through
the Commits API (glab's token). Used to copy the flow config or a CI file onto a demo project without a clone."""
import json, subprocess, sys
from pathlib import Path

project, branch, message, repo_path, local = sys.argv[1:6]
content = Path(local).read_text(encoding="utf-8")
probe = subprocess.run(["glab", "api", f"projects/{project}/repository/files/{repo_path.replace('/', '%2F')}?ref={branch}"],
                       capture_output=True, text=True)
action = "update" if probe.returncode == 0 else "create"
payload = {"branch": branch, "commit_message": message,
           "actions": [{"action": action, "file_path": repo_path, "content": content}]}
out = subprocess.run(["glab", "api", "-X", "POST", f"projects/{project}/repository/commits", "--input", "-"],
                     input=json.dumps(payload), capture_output=True, text=True)
try:
    c = json.loads(out.stdout); print(f"{action} {repo_path} on {branch}: {c['short_id']} {c['title']}")
except (ValueError, KeyError):
    print("commit failed:", out.stdout[:300], out.stderr[:300]); sys.exit(1)
