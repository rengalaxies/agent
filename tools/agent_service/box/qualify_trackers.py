"""Exercise Bitbucket → Jira and Bitbucket → Kaiten on the same installed archive.

Only loopback stand clients, synthetic credentials, temporary Git repos and independent
state directories are used. A result requires real local HTTP writes and DB confirmation.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack, closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.request import urlopen

APP = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(APP / "src"), str(APP)]

from agent_service.connectors.jira import adf_text  # noqa: E402
from agent_service.smoke import load_stand_module  # noqa: E402
from agent_service.stands import JiraStand, Stand  # noqa: E402
from tools.agent_service.box.layout import venv_python  # noqa: E402

WORKSPACE = "11111111-1111-1111-1111-111111111111"
REPOSITORIES = {"orders": "22222222-2222-2222-2222-222222222222",
                "reporting": "33333333-3333-3333-3333-333333333333"}
RID = f"bitbucket:{WORKSPACE}/{REPOSITORIES['orders']}#7"
TOKEN = "tracker-loopback-only"
EMAIL = "fixture@example.invalid"
BASIC = "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
KAITEN = "/api/v1/cards/12/comments"
JIRA = "/rest/api/3/issue/10012/comment"


class Bitbucket(Stand):
    def __init__(self, git, head):
        self.git, self.head = git, head
        super().__init__()

    def route(self, method, path, query, headers, body):
        if method != "GET" or headers.get("authorization") != BASIC:
            return 401, {}, {}
        match = re.fullmatch(r"/2\.0/repositories/fixture/([^/]+)(.*)", path)
        if not match:
            return 404, {}, {}
        provider_id, suffix = match.groups()
        for name, uuid in REPOSITORIES.items():
            repo = {"uuid": "{" + uuid + "}", "full_name": f"fixture/{name}"}
            if provider_id == name and not suffix:
                return 200, {**repo, "slug": name, "workspace": {"uuid": "{" + WORKSPACE + "}", "slug": "fixture"},
                             "is_private": True, "mainbranch": {"name": "main"}}, {}
            if provider_id != f"%7B{uuid}%7D":
                continue
            base = self.git.head(name)
            if suffix == "/refs/branches/main":
                return 200, {"name": "main", "target": {"hash": base}}, {}
            if name != "orders":
                if suffix == "/pullrequests":
                    return 200, {"values": []}, {}
                break
            pr = {"id": 7, "title": "ORD-12 Adjust the Orders endpoint", "description": "Fixture PR",
                  "state": "OPEN", "draft": False,
                  "source": {"repository": repo, "branch": {"name": "work"}, "commit": {"hash": self.head}},
                  "destination": {"repository": repo, "branch": {"name": "main"}, "commit": {"hash": base}}}
            if suffix == "/pullrequests":
                return 200, {"values": [pr]}, {}
            if suffix == "/pullrequests/7":
                return 200, pr, {}
        return 404, {}, {}


class Kaiten(Stand):
    def __init__(self):
        self.comments = []
        super().__init__()

    def route(self, method, path, query, headers, body):
        if headers.get("authorization") != "Bearer " + TOKEN:
            return 401, {}, {}
        if method == "GET" and path == "/api/v1/users/current":
            return 200, {"id": 7}, {}
        if method == "GET" and path == "/api/v1/cards/12":
            return 200, {"id": 12, "board_id": 20, "archived": False, "title": "Orders fixture",
                         "description": "Check how Reporting reads Orders."}, {}
        if method == "GET" and path == KAITEN:
            offset = int(query.get("offset", [0])[0])
            return 200, self.comments[offset:offset + 100], {"X-Pagination-Limit": "100"}
        if method == "POST" and path == KAITEN:
            comment = {"id": len(self.comments) + 1, "card_id": 12, "author_id": 7,
                       "text": json.loads(body)["text"], "deleted": False}
            self.comments.append(comment)
            return 200, comment, {}
        if method == "PATCH" and path.startswith(KAITEN + "/"):
            for comment in self.comments:
                if path == f"{KAITEN}/{comment['id']}":
                    comment["text"] = json.loads(body)["text"]
                    return 200, comment, {}
        return 404, {}, {}


class LinkedJira(JiraStand):
    def route(self, method, path, query, headers, body):
        if path == "/rest/api/3/issue/ORD-12":
            path = "/rest/api/3/issue/10012"
        return super().route(method, path, query, headers, body)


def wait_for(check, process, log, label, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            value = check()
            if value:
                return value
        except (OSError, sqlite3.OperationalError):
            pass
        time.sleep(0.2)
    raise RuntimeError(f"{label}: no result; worker log: {log.read_text(errors='replace')[-2400:]}")


@contextmanager
def worker(installed, scenario, config, suffix):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config_path = scenario / "service.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    runtime = scenario / f"run-{suffix}"
    log = scenario / f"worker-{suffix}.log"
    python = venv_python(installed / "venv")
    launch = installed / "app/tools/agent_service/box/launch.py"
    env = {"PATH": os.environ["PATH"], "HOME": str(scenario), "TMPDIR": str(scenario),
           "GIT_CONFIG_NOSYSTEM": "1", "FIXTURE_EMAIL": EMAIL, "FIXTURE_TOKEN": TOKEN,
           "FIXTURE_WEBHOOK_SECRET": TOKEN}
    command = [str(python), "-I", "-B", str(launch), "--config", str(config_path), "--run", str(runtime),
               "--port", str(port)]
    with log.open("wb") as output:
        proc = subprocess.Popen(command, cwd=scenario, env=env, stdin=subprocess.DEVNULL,
                                stdout=output, stderr=subprocess.STDOUT)
        try:
            def ready():
                with urlopen(f"http://127.0.0.1:{port}/readyz", timeout=1) as result:
                    return result.status == 200 and json.load(result).get("ready") is True
            wait_for(ready, proc, log, "installed worker readiness")
            loaded = json.loads((runtime / "loaded.json").read_text(encoding="utf-8"))
            if loaded["pid"] != proc.pid or loaded["config"] != str(config_path):
                raise RuntimeError("loaded worker identity does not match configured process")
            yield proc, log, loaded
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=4)


def published(db, head, generation):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as conn:
        row = conn.execute(
            "SELECT r.comment_id,j.result FROM resources r JOIN jobs j USING(resource_id) "
            "WHERE r.resource_id=? AND r.generation=? AND r.published_generation=j.generation "
            "AND r.published_generation=? AND j.state='DONE' AND json_extract(r.snapshot,'$.head_sha')=?",
            (RID, generation, generation, head),
        ).fetchone()
    return (row[0], json.loads(row[1])) if row and row[0] and row[1] else None


def profile(installed, root, git, bitbucket, provider, target, broken, fixed, expected_commit, manifest_sha):
    scenario = root / provider
    scenario.mkdir()
    state = scenario / "state"
    policy = scenario / "policy.json"
    policy.write_text(json.dumps(git.policy(repositories=list(REPOSITORIES))), encoding="utf-8")
    manifest = json.loads((installed / "manifest.json").read_text(encoding="utf-8"))
    expected = {"release": manifest["name"], "commit": expected_commit, "core": manifest["contracts"]["core"],
                "code_version": manifest["release_id"], "manifest_sha256": manifest_sha}
    db = state / "queue.sqlite"
    config = {
        "installation_id": "acme", "environment": "prod", "publication": "live", "allow_loopback_http": True,
        "state_path": str(db), "dry_run_dir": str(state / "sink"), "reconcile_seconds": 60,
        "analysis": {"code_version": expected["code_version"]},
        "core": {"policy_path": str(policy), "state_dir": str(state / "graph"),
                 "constitution_path": str(installed / "app" / manifest["contracts"]["constitution"]["path"])},
        "bitbucket": {"api_base": bitbucket.url + "/2.0", "mode": provider + "_delivery",
                      "workspace": "fixture", "workspace_uuid": WORKSPACE,
                      "repositories": {k: {"uuid": v, "repository_id": k} for k, v in REPOSITORIES.items()},
                      "auth": {"email_env": "FIXTURE_EMAIL", "token_env": "FIXTURE_TOKEN"}},
    }
    if provider == "kaiten":
        config["kaiten"] = {"base_url": target.url, "board_ids": ["20"], "bot_id": "7",
                            "token_env": "FIXTURE_TOKEN", "bindings": {RID: "12"}}
        route, method = KAITEN, "PATCH"
        def readback():
            with target.lock:
                return [(str(c["id"]), c["text"]) for c in target.comments]
    else:
        config["jira"] = {"base_url": target.url, "project_keys": ["ORD"], "bot_account_id": target.bot_account_id,
                          "auth": {"kind": "basic", "email_env": "FIXTURE_EMAIL", "token_env": "FIXTURE_TOKEN"},
                          "webhook_secret_env": "FIXTURE_WEBHOOK_SECRET"}
        route, method = JIRA, "PUT"
        def readback():
            with target.lock:
                return [(str(c["id"]), adf_text(c["body"])) for c in target.comments["10012"]]

    for label, head, generation in (("change", broken, 1), ("fix", fixed, 2), ("restart", fixed, 2)):
        with bitbucket.lock:
            bitbucket.head = head
        with worker(installed, scenario, config, label) as (proc, log, loaded):
            if {key: loaded[key] for key in expected} != expected:
                raise RuntimeError(f"{provider}: worker loaded a different release")
            native, result = wait_for(lambda: published(db, head, generation), proc, log, provider + " " + label)
            comment = readback()
            if len(comment) != 1 or target.count("POST", route) != 1:
                raise RuntimeError(f"{provider}: expected exactly one native comment")
            delta = any(d["code"] == "PAGE_DEFAULT_CHANGED" for d in result.get("deltas", []))
            risk = any(f["code"] == "POSSIBLE_TRUNCATION" for f in result.get("findings", []))
            if label == "change":
                old = (native, comment[0])
                if not (delta and risk):
                    raise RuntimeError(f"{provider}: reduction from 100 to 20 did not produce the expected risk")
            else:
                if native != old[0] or comment[0][0] != old[1][0] or comment[0][1] == old[1][1]:
                    raise RuntimeError(f"{provider}: result did not update the original native comment")
                if result.get("reason_code") != "no_supported_delta" or delta or risk:
                    raise RuntimeError(f"{provider}: restoring the original contract did not clear the finding")
                if target.count(method, route + r"/\d+") < 1:
                    raise RuntimeError(f"{provider}: no native update read back")
            if label == "fix":
                fixed_receipt = comment, target.count(method, route + r"/\d+")
            if label == "restart" and (comment, target.count(method, route + r"/\d+")) != fixed_receipt:
                raise RuntimeError(f"{provider}: restart rewrote the settled comment")
    return {"result": "PASS", "same_comment": True, "create_requests": 1,
            "update_requests": target.count(method, route + r"/\d+"), "loaded_commit": expected_commit,
            "loaded_manifest_sha256": manifest_sha,
            "cases": ["100_to_20", "restore_100", "process_restart"]}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--installed", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    manifest = args.manifest.read_bytes()
    if (args.installed / "manifest.json").read_bytes() != manifest:
        raise RuntimeError("Installed tracker candidate manifest does not match verified archive")
    manifest_sha = hashlib.sha256(manifest).hexdigest()
    args.scratch.mkdir()
    module = load_stand_module()
    git = module.build_stand(args.scratch / "fixture")
    repo = git.repo("orders")
    env = module.git_env(git.root / "git-home")
    base, broken = git.head(), git.head("orders", "pr-7")
    fixed = module._git(repo, env, "commit-tree", base + "^{tree}", "-p", broken, "-m", "Restore page size 100")
    module._git(repo, env, "update-ref", "refs/heads/corrective", fixed)
    with ExitStack() as stack:
        bitbucket, jira, kaiten = Bitbucket(git, broken), LinkedJira(), Kaiten()
        for stand in (bitbucket, jira, kaiten):
            stack.callback(stand.close)
        jira.auth = BASIC
        jira.add_issue(10012, "ORD-12", "ORD", "Check Orders", "Fixture context")
        report = {p: profile(args.installed.resolve(), args.scratch.resolve(), git, bitbucket, p, api,
                             broken, fixed, args.commit, manifest_sha) for p, api in (("jira", jira), ("kaiten", kaiten))}
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
