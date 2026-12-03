"""Replay the payout export cutover on synthetic Git repositories and HTTP trackers.

Run from the repository root: PYTHONPATH=src:. python -m examples.payout_cutover.run
Output is a sanitized report, not a release approval. No external API is called.
"""
from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path
import subprocess
import tempfile
import time

from agent_service.config import BasicAuth
from agent_service.connectors.github import GitHubConnector, StaticToken
from agent_service.connectors.jira import JiraConnector, adf_text
from agent_service.core_analyzer import CoreAnalyzer
from agent_service.http import HttpClient
from agent_service.queue import ServiceStore
from agent_service.service import Service
from agent_service.stands import GitHubStand, JiraStand, sign
from examples.orders_reporting.stand import _git, _tree, git_env

INSTALLATION, ENVIRONMENT = "payout-demo", "synthetic"
API = "https://payouts.test"
LEGACY, CURRENT = "/v1/payouts/export", "/v2/payouts/export"
PAYOUTS, FINANCE, PARTNERS, MONITOR = "payouts", "finance-recon", "partner-statements", "payout-monitor"
REPOS = (PAYOUTS, FINANCE, PARTNERS, MONITOR)
OWNERS = {PAYOUTS: "payout-platform", FINANCE: "finance-ops", PARTNERS: "partner-platform",
          MONITOR: "observability"}
KEY, ISSUE, NUMBER = "PAY-42", "10042", 42
JIRA_PATH = f"/rest/api/3/issue/{ISSUE}/comment"
PR_PATH = f"/repos/demo/{PAYOUTS}/issues/{NUMBER}/comments"
BASE_SOURCE = """from fastapi import FastAPI

app = FastAPI()

"""
LEGACY_SOURCE = """@app.get('/v1/payouts/export')
def legacy_export():
    return exports.daily_legacy()

"""
CURRENT_SOURCE = """@app.get('/v2/payouts/export')
def current_export():
    return exports.daily_current()
"""


def consumer(route):
    return (
        "import requests\n\n"
        "def load_daily_payouts():\n"
        f"    response = requests.get('{API}{route}', timeout=10)\n"
        "    response.raise_for_status()\n"
        "    return response.json()\n"
    )


def repositories(root):
    home = root / "git-home"
    home.mkdir()
    env = git_env(home)
    (home / "gitconfig").write_text("", encoding="utf-8")
    paths, pins = {}, {}

    def revision(name, ref, files, parent=None):
        repo = paths[name]
        args = ["commit-tree", _tree(repo, env, files), "-m", ref]
        if parent:
            args += ["-p", parent]
        sha = _git(repo, env, *args)
        _git(repo, env, "update-ref", "refs/heads/" + ref, sha)
        return sha

    for name in REPOS:
        paths[name] = root / name
        paths[name].mkdir()
        subprocess.run(["git", "init", "-q", "--initial-branch=main", str(paths[name])],
                       env=env, check=True)
        source = {"api.py": BASE_SOURCE + LEGACY_SOURCE + CURRENT_SOURCE} if name == PAYOUTS else {
            "client.py": consumer(CURRENT if name == MONITOR else LEGACY)}
        pins[name] = revision(name, "main", source)
    moved = {name: revision(name, "migrated", {"client.py": consumer(CURRENT)}, pins[name])
             for name in (FINANCE, PARTNERS)}
    removed = revision(PAYOUTS, "remove-legacy", {"api.py": BASE_SOURCE + CURRENT_SOURCE}, pins[PAYOUTS])
    final = revision(PAYOUTS, "review-migrated-dependencies", {
        "api.py": BASE_SOURCE + CURRENT_SOURCE,
        "release-notes.md": "Consumer migration recorded for review; release is not approved.\n",
    }, removed)
    return paths, pins, moved, removed, final


def rule(condition, description):
    if not condition:
        raise RuntimeError("Demo did not match expected behavior: " + description)


def stages_view(job, *, expected_id=None):
    result = job["result"]
    notes = {a["service"]["service"]: [t["team"] for t in a["owner"]["teams"]] for a in result["affected"]}
    findings = []
    for f in result.get("findings", []):
        call = f["callsite"]
        cited = {e["id"]: e for e in result["evidence"]}
        findings.append({
            "consumer": f["consumer"]["service"], "code": f["code"],
            "repository": call["repository"], "path": call["path"], "line": call["line"],
            "evidence": [
                {k: cited[e][k] for k in ("repository", "commit", "path", "start_line", "end_line")}
                for e in f["evidence_refs"] if cited[e]["origin"] == "code"
            ],
        })
    return {"status": result["status"], "reason": result["reason_code"], "generation": job["generation"],
            "comment_id": expected_id, "consumers": sorted(notes), "owners": notes, "findings": findings,
            "checks_executed": any(f.get("test_executed", False) for f in result.get("findings", []))}


def replay(root, *, include_raw=False):
    root = root.resolve()
    roots, pins, migrated, retired, final = repositories(root)
    ownership = root / "ownership.json"
    ownership.write_text(json.dumps({"source": "installation_mapping", "version": "demo-v1",
                                     "services": OWNERS}), encoding="utf-8")
    policy = {
        "installation_id": INSTALLATION, "environment": ENVIRONMENT, "subject": "demo-service",
        "capabilities": ["read_context", "maintain"],
        "repositories": [{"id": name, "service": name, "root": str(roots[name]), "snapshot": "git",
                          "revision": pins[name]} for name in REPOS],
        "addresses": [{"service": PAYOUTS, "base_url": API}],
    }
    with ExitStack() as cleanup:
        github, jira = GitHubStand(), JiraStand()
        cleanup.callback(github.close)
        cleanup.callback(jira.close)
        names = {name: "demo/" + name for name in REPOS}
        for name in REPOS:
            github.branches[(names[name], "main")] = pins[name]
        jira.add_issue(ISSUE, KEY, "PAY", f"payouts: удалить GET {LEGACY}",
                       "Отключить старую выгрузку после миграции потребителей.")
        analyzer = CoreAnalyzer(policy, root / "graph", ownership_path=str(ownership),
                                code_version="payout-cutover-demo")
        cleanup.callback(analyzer.close)
        secret = b"fixture-only-payout-cutover"
        service = Service(store=ServiceStore(root / "service.sqlite"), analyzer=analyzer,
                          installation_id=INSTALLATION, environment=ENVIRONMENT, connectors={
            "github": GitHubConnector(HttpClient(github.url, allow_loopback_http=True), StaticToken(github.token),
                                       repositories=[names[PAYOUTS]], read_repositories={v: "main" for v in names.values()},
                                       repository_ids={v: k for k, v in names.items()}, jira_project_keys=["PAY"],
                                       bot_login=github.bot_login, webhook_secret=secret, clock=time.time),
            "jira": JiraConnector(HttpClient(jira.url, allow_loopback_http=True),
                                  BasicAuth("bot@example.invalid", "jira-test-token"), project_keys=["PAY"],
                                  bot_account_id=jira.bot_account_id, webhook_secret=secret, clock=time.time),
        })

        def drain():
            service.run_until_idle(100)

        def deliver(provider, number, payload, fields):
            body = json.dumps(payload).encode()
            status, _ = service.receive(provider, {**fields, "X-Hub-Signature-256": sign(secret, body)}, body)
            rule(status == 202, f"{provider} accepted signed delivery {number}")
            drain()

        raw_pr_results = []

        def published(resource, *, record_raw=False):
            row = service.store.resource(resource)
            rule(row is not None and row["published_generation"] == row["generation"], "latest result published")
            result = service.store.published_result(resource, row["generation"] + 1)
            rule(result is not None, "latest result persists")
            if include_raw and record_raw:
                raw_pr_results.append(result[2])
            return stages_view({"result": result[2], "generation": result[0]}, expected_id=row["comment_id"])

        def github_pr(head, action, serial):
            if action == "opened":
                github.add_pr(names[PAYOUTS], NUMBER, head=head, base=pins[PAYOUTS], title=KEY + " retire payout export v1")
            else:
                github.set_head(names[PAYOUTS], NUMBER, head)
            pr = github.prs[(names[PAYOUTS], NUMBER)]
            deliver("github", serial, {"action": action, "number": NUMBER,
                    "repository": {"full_name": names[PAYOUTS]}, "pull_request": pr},
                    {"X-GitHub-Event": "pull_request", "X-GitHub-Delivery": f"demo-pr-{serial}"})
            return published(f"github:{names[PAYOUTS]}#{NUMBER}", record_raw=True)

        # Initialize global settings before any result is published; later runs measure scoped refresh.
        service.reconcile()
        drain()
        rule(len(jira.comments[ISSUE]) == 1, "one initial Jira comment")
        a = published(f"jira:{ISSUE}")
        jira_original_id = jira.comments[ISSUE][0]["id"]
        with github.lock:
            github.branches[(names[FINANCE], "main")] = migrated[FINANCE]
        refresh = service.reconcile()
        drain()
        b = published(f"jira:{ISSUE}")
        rule(refresh["graph_reanalysed"] == 1, "Jira refresh schedules one affected result")
        c = github_pr(retired, "opened", 1)
        with github.lock:
            github.branches[(names[PARTNERS], "main")] = migrated[PARTNERS]
        refresh = service.reconcile()
        drain()
        d = published(f"jira:{ISSUE}")
        automatic_pr = published(f"github:{names[PAYOUTS]}#{NUMBER}")
        rule(refresh["graph_reanalysed"] == 2 and d["generation"] > b["generation"]
             and automatic_pr["generation"] > c["generation"], "the affected Jira issue and open GitHub PR refresh")
        rule(automatic_pr["comment_id"] == c["comment_id"] and automatic_pr["consumers"] == [],
             "PR refresh uses the existing comment")
        # This new provider PR revision changes only release notes; the endpoint diff stays the same.
        e = github_pr(final, "synchronize", 2)
        rule(len(jira.comments[ISSUE]) == 1 and jira.comments[ISSUE][0]["id"] == jira_original_id,
             "Jira retains one native comment")
        rule(len(github.service_comments(names[PAYOUTS], NUMBER)) == 1, "pull request retains one native comment")
        rule(a["comment_id"] == b["comment_id"] == d["comment_id"] and c["comment_id"] == e["comment_id"],
             "native comments agree with stored state")
        rule(github.count("POST", PR_PATH) == jira.count("POST", JIRA_PATH) == 1, "no duplicate creation")
        rule(a["consumers"] == [FINANCE, PARTNERS] and b["consumers"] == c["consumers"] == [PARTNERS]
             and d["consumers"] == e["consumers"] == [], "the business story follows the remaining consumers")
        rule(c["findings"][0]["code"] == "OPERATION_REMOVED" and e["reason"] == "no_consumer_found_within_profile",
             "removed operation found before migration; absence is scoped afterwards")
        return {
            "scope": "synthetic-local-stand", "release_approved": False,
            "jira": {"created": 1, "updates": jira.count("PUT", JIRA_PATH + r"/\d+"),
                     "stages": [a, b, d], "final_text": adf_text(jira.comments[ISSUE][0]["body"])},
            "pr": {"created": 1, "updates": github.count("PATCH", r"/repos/demo/payouts/issues/comments/\d+"),
                   "stages": [c, e], "automatic_refresh": automatic_pr},
            **({"raw_pr_results": raw_pr_results} if include_raw else {}),
        }


def main():
    with tempfile.TemporaryDirectory(prefix="impactmap-payout-cutover-") as path:
        print(json.dumps(replay(Path(path)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
