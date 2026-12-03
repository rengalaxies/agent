"""Executable payout passport: real local analysis, signed synthetic HTTP checks, no tracker writes outside fixtures."""
from __future__ import annotations

import ast
from contextlib import ExitStack
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_service.stands import Stand
from examples.orders_reporting.stand import _git, git_env
from examples.payout_cutover.run import API, CURRENT, FINANCE, LEGACY, PARTNERS, PAYOUTS, replay
from .passport import Policy, TrustedCheck, compile_plan, discovery_from_result, evaluate, issue_receipt

# Values are fictional fixture data, not a payment or reconciliation exercise on real records.
RECORDS = [{"ref": "fixture-payout-1", "amount_minor": 2301, "currency": "RUB"}]
CONSUMER_CASES = {FINANCE: "daily-reconciliation", PARTNERS: "partner-statement"}
NOW = 1_800_000_000
SCOPE = "payout-demo/synthetic"


def digest(value):
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class RetiredPayoutFixture(Stand):
    def __init__(self, routes):
        self.routes = routes
        super().__init__()

    def route(self, method, path, query, headers, body):
        if method == "GET" and path in self.routes:
            return 200, self.routes[path], {}
        return 404, {}, {}


def _pins(result):
    provider = next(s["commit"] for s in result["snapshots"]
                    if s["repository"] == PAYOUTS and s["role"] == "head")
    consumers = {s["repository"]: s["commit"] for s in result["snapshots"]
                 if s["role"] == "consumer" and s["repository"] in CONSUMER_CASES}
    return provider, consumers


def _source_route(root, consumer, sha):
    # Only read our known generated fixture. No source execution or arbitrary destination.
    source = _git(root / consumer, git_env(root / "git-home"), "show", f"{sha}:client.py")
    literals = [node.args[0].value for node in ast.walk(ast.parse(source))
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "requests"
                and node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)]
    if len(literals) == 1 and literals[0] in (API + LEGACY, API + CURRENT):
        return literals[0][len(API):]
    raise RuntimeError("synthetic consumer route not identified")


def _consumer_check(root, service, provider_url, consumer, sha, spec):
    route = _source_route(root, consumer, sha)
    try:
        with urlopen(provider_url + route, timeout=3) as response:
            http, body = response.status, json.load(response)
    except HTTPError as exc:
        http, body = exc.code, None
        exc.close()
    passed = route == spec["route"] and http == spec["status"] and body == spec["body"]
    return {"consumer": consumer, "sha": sha, "check": service, "path": route,
            "status": http, "body_matches": body == spec["body"], "outcome": "PASS" if passed else "FAIL"}


def run_payout_passport():
    with TemporaryDirectory(prefix="impactmap-release-passport-") as directory, ExitStack() as cleanup:
        root = Path(directory)
        result = replay(root, include_raw=True)
        raw_before, raw_after = result["raw_pr_results"]
        routes = {CURRENT: RECORDS}
        artifact = digest(routes)
        stand = RetiredPayoutFixture(routes)
        cleanup.callback(stand.close)
        spec = {"route": CURRENT, "status": 200, "body": RECORDS}
        keys = {name: Ed25519PrivateKey.generate() for name in CONSUMER_CASES}
        checks = tuple(TrustedCheck(name, check, digest({"check": check, **spec}),
                                    f"{name}-fixture-key", keys[name].public_key().public_bytes_raw().hex())
                       for name, check in CONSUMER_CASES.items())
        # Finance is a registered dependency; the remaining partner consumer came from the actual PR finding.
        policy = Policy("payout-review-fixture", SCOPE, PAYOUTS, "GET " + LEGACY, checks, (FINANCE,))

        def plan(doc, nonce, prior=None):
            head, consumers = _pins(doc)
            found = discovery_from_result(doc, provider=PAYOUTS, provider_source=head)
            return found, compile_plan(policy, found, provider_source=head, artifact=artifact,
                                       consumers=consumers, nonce=nonce, prior=prior)

        def run_checks(candidate):
            receipts, runs = [], []
            for check in checks:
                pinned = dict(candidate.consumer_sources)[check.consumer]
                run = _consumer_check(root, check.check_id, stand.url, check.consumer, pinned, spec)
                runs.append(run)
                receipts.append(issue_receipt(candidate, check, keys[check.consumer], result=run["outcome"],
                                              result_sha256=digest(run), issued_at=NOW, expires_at=NOW + 1800))
            return runs, receipts

        discovered, before = plan(raw_before, "first-payout-review")
        old_runs, old_receipts = run_checks(before)
        initial = evaluate(policy, before, old_receipts, now=NOW + 1)
        after_discovery, after = plan(raw_after, "second-payout-review", prior=before)
        stale = evaluate(policy, after, old_receipts, now=NOW + 2)
        fresh_runs, fresh_receipts = run_checks(after)
        fresh = evaluate(policy, after, fresh_receipts, now=NOW + 3)
        verdicts = (initial.verdict, stale.verdict, fresh.verdict)
        if verdicts != ("HOLD", "HOLD", "READY_FOR_REVIEW") or any(
                d.release_approved for d in (initial, stale, fresh)):
            raise RuntimeError(f"unexpected fixture verdicts: {verdicts}")
        return {
            "scope": "LOCAL_SYNTHETIC_ONLY", "provider_fixture_artifact_sha256": artifact,
            "initial_discovery": list(discovered.consumers), "final_discovery": list(after_discovery.consumers),
            "required_consumers_after": list(after.required_consumers),
            "before_checks": old_runs, "after_checks": fresh_runs,
            "initial": asdict(initial), "stale_receipts": asdict(stale), "fresh_receipts": asdict(fresh),
            "no_client_claim": True,
        }


if __name__ == "__main__":
    print(json.dumps(run_payout_passport(), ensure_ascii=False, indent=2))
