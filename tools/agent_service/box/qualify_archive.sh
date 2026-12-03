#!/usr/bin/env bash
# Unpublished archive acceptance using only local stand repositories and HTTP services.
# Usage: bash tools/agent_service/box/qualify_archive.sh ARCHIVE EXACT_SHA REPORT
set -euo pipefail
umask 077
archive=$(realpath "$1")
expected=$2
report=$(realpath -m "$3")
python=$(command -v python)
[[ "$expected" =~ ^[0-9a-f]{40}$ ]]
scratch=$(mktemp -d)
stand_pid=
cleanup() {
  if [[ -n "$stand_pid" ]]; then
    kill "$stand_pid" 2>/dev/null || true
    wait "$stand_pid" 2>/dev/null || true
  fi
  local service_pid
  if [[ -f "$scratch/prefix/var/lib/agent-service/run/service.pid" ]]; then
    service_pid=$(cat "$scratch/prefix/var/lib/agent-service/run/service.pid")
    if [[ "$service_pid" =~ ^[1-9][0-9]*$ ]]; then
      kill -- "-$service_pid" 2>/dev/null || true
    fi
  fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 1' INT TERM

# data filter rejects paths escaping the scratch extraction directory.
name=${archive##*/}
name=${name%.tar.gz}
"$python" -m tarfile --filter data -e "$archive" "$scratch"
release="$scratch/$name"
verified=$("$python" tools/agent_service/box/release.py verify "$release")
"$python" - "$expected" "$verified" <<'PY'
import json
import sys

result = json.loads(sys.argv[2])
if result["status"] != "VERIFIED" or result["commit"] != sys.argv[1]:
    raise SystemExit("Built archive is not the expected verified commit")
PY

# Do not pass runner auth, user Git config, proxy settings, or service secrets to the stand.
mkdir -p "$scratch/home" "$scratch/tmp" "$scratch/prefix/etc/agent-service"
clean=(env -i "PATH=$PATH" "HOME=$scratch/home" "TMPDIR=$scratch/tmp" GIT_CONFIG_NOSYSTEM=1)
port=$("${clean[@]}" "$python" - <<'PY'
import socket

with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    print(listener.getsockname()[1])
PY
)
box_tools="$release/app/tools/agent_service/box"
"${clean[@]}" "$python" "$box_tools/teststand.py" serve --dir "$scratch/stand" --service-port "$port" \
  > "$scratch/stand.log" 2>&1 &
stand_pid=$!
for _ in $(seq 1 60); do
  # The first log line is emitted after stand.json has been closed.
  [[ -s "$scratch/stand.log" && -s "$scratch/stand/stand.json" ]] && break
  kill -0 "$stand_pid" || exit 1
  sleep 1
done
test -s "$scratch/stand/stand.json"
install -m 0600 "$scratch/stand/secrets.env" "$scratch/prefix/etc/agent-service/secrets.env"
"${clean[@]}" "$python" "$box_tools/acceptance.py" --stand "$scratch/stand/stand.json" --release "$release" \
  --prefix "$scratch/prefix" --supervisor process --only fresh_install,end_to_end_on_installed_release \
  --output "$scratch/acceptance.json"
installed="$scratch/prefix/opt/agent-service/releases/$name"
"${clean[@]}" "$python" "$box_tools/qualify_trackers.py" --installed "$installed" \
  --scratch "$scratch/trackers" --commit "$expected" --manifest "$release/manifest.json" --report "$scratch/trackers.json"
"$python" - "$expected" "$archive" "$scratch/acceptance.json" "$scratch/trackers.json" "$report" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

commit, archive, raw, tracker_raw, output = sys.argv[1:]
result = json.loads(Path(raw).read_text())
scenarios = {entry["scenario"]: entry["result"] for entry in result["scenarios"]}
if not result["passed"] or result["supervisor"] != "process" or scenarios != {
    "fresh_install": "PASS",
    "end_to_end_on_installed_release": "PASS",
}:
    raise SystemExit("Offline release smoke is incomplete")
end_to_end = next(entry for entry in result["scenarios"] if entry["scenario"] == "end_to_end_on_installed_release")
if end_to_end.get("detail", {}).get("jira_delivery") not in (200, 202):
    raise SystemExit("Loopback Jira webhook was not accepted")
if end_to_end.get("detail", {}).get("jira_same_comment_updated") is not True:
    raise SystemExit("Loopback Jira comment did not update in place")
trackers = json.loads(Path(tracker_raw).read_text())
if set(trackers) != {"jira", "kaiten"} or not all(
    profile["result"] == "PASS" and profile["same_comment"] and profile["create_requests"] == 1
    and profile["update_requests"] >= 1 and profile["loaded_commit"] == commit
    for profile in trackers.values()
):
    raise SystemExit("Installed Bitbucket tracker qualification is incomplete")
scenarios.update({
    "jira_installed_change_fix_restart": "PASS",
    "kaiten_installed_change_fix_restart": "PASS",
})
with Path(archive).open("rb") as stream:
    archive_digest = hashlib.file_digest(stream, "sha256").hexdigest()
Path(output).write_text(json.dumps({
    "commit": commit,
    "archive_sha256": archive_digest,
    "supervisor": "process",
    "scope": "LOOPBACK_FIXTURES_ONLY",
    "scenarios": scenarios,
    "bitbucket_tracker_profiles": trackers,
}, indent=2) + "\n")
PY
