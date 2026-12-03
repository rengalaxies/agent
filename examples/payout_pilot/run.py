"""Offline payout decision rehearsal and hash-before-reveal scoring."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from agent_service.core_analyzer import CoreAnalyzer
from examples.orders_reporting.stand import _git, _tree, git_env
from examples.payout_cutover.run import (
    API, BASE_SOURCE, CURRENT_SOURCE, FINANCE, LEGACY, LEGACY_SOURCE, MONITOR,
    OWNERS, PARTNERS, PAYOUTS, REPOS, repositories,
)

PROFILE = "payout-pilot-synthetic-v1"
DECISIONS = {"review", "scoped_no_finding", "abstain", "release_go"}
JUDGMENT_FIELDS = ("decision", "consumers", "evidence", "next_action")


def _manifest(item, *, includes_time):
    required = {"case_id", *JUDGMENT_FIELDS}
    required |= {"active_seconds"} if includes_time else set()
    if not isinstance(item, dict) or set(item) != required:
        raise ValueError("invalid answer fields")
    if not isinstance(item["case_id"], str) or not item["case_id"].strip():
        raise ValueError("invalid case id")
    if not isinstance(item["decision"], str) or item["decision"] not in DECISIONS:
        raise ValueError("invalid decision")
    if not isinstance(item["next_action"], str) or not item["next_action"].strip():
        raise ValueError("invalid next action")
    for k in ("consumers", "evidence"):
        value = item[k]
        if (not isinstance(value, list) or any(not isinstance(s, str) or not s.strip() for s in value)
                or len(set(value)) != len(value)):
            raise ValueError(f"invalid {k}")
    t = item.get("active_seconds")
    if t is not None and (type(t) not in (float, int) or not math.isfinite(t) or t < 0):
        raise ValueError("invalid active seconds")
    return {**item, "consumers": sorted(item["consumers"]), "evidence": sorted(item["evidence"])}


def _indexed(rows, *, includes_time):
    if not isinstance(rows, list):
        raise ValueError("expected an array")
    out = {}
    for item in rows:
        row = _manifest(item, includes_time=includes_time)
        if row["case_id"] in out:
            raise ValueError("duplicate case id")
        out[row["case_id"]] = row
    return out


def _digest(value):
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def seal(rows):
    indexed = _indexed(rows, includes_time=True)
    answers = [indexed[k] for k in sorted(indexed)]
    return {"answers": answers, "sha256": _digest(answers)}


def score(sealed, key):
    if not isinstance(sealed, dict) or set(sealed) != {"answers", "sha256"}:
        raise ValueError("invalid sealed submission")
    if sealed["sha256"] != _digest(sealed["answers"]):
        raise ValueError("submission digest mismatch")
    actual = _indexed(sealed["answers"], includes_time=True)
    target = _indexed(key, includes_time=False)
    if any(t["decision"] == "release_go" for t in target.values()):
        raise ValueError("the key must not approve releases")
    if set(actual) - set(target):
        raise ValueError("submission includes unknown case ids")
    cases = []
    for cid, t in sorted(target.items()):
        a = actual.get(cid)
        points = {k: a is not None and a[k] == t[k] for k in JUDGMENT_FIELDS}
        cases.append({
            "case_id": cid, "missing": a is None, "points": points, "correct": all(points.values()),
            "false_reassurance": a is not None and (
                a["decision"] == "release_go" or
                (a["decision"] == "scoped_no_finding" and t["decision"] in {"abstain", "review"})),
            "false_blocker": a is not None and a["decision"] == "review" and t["decision"] == "scoped_no_finding",
            "active_seconds": a["active_seconds"] if a is not None and all(points.values()) else None,
        })
    counts = {metric: sum(r[metric] for r in cases)
              for metric in ("missing", "correct", "false_reassurance", "false_blocker")}
    observed = [r["active_seconds"] for r in cases if r["correct"]]
    return {"assigned": len(target), "cases": cases, **counts,
            "correct_active_seconds_total": sum(observed) if observed and None not in observed else None}


def _read_pin(repo, revision, path, env):
    return subprocess.run(["git", "show", f"{revision}:{path}"], cwd=repo, env=env, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)


def _shared_inputs(roots, revisions, env):
    """Grep-equivalent candidates, not the human/agent review arm."""
    candidates, unavailable, bad_syntax, sources = [], [], [], {}
    for name, pin in revisions.items():
        path = "api.py" if name == PAYOUTS else "client.py"
        got = _read_pin(roots[name], pin, path, env)
        sources[name] = dict(path=path, commit=pin, text=None if got.returncode else got.stdout)
        if got.returncode:
            unavailable.append(name)
            continue
        try:
            ast.parse(got.stdout)
        except SyntaxError:
            bad_syntax.append(name)
        if name != PAYOUTS and LEGACY in got.stdout:
            candidates.append(name)
    return sorted(candidates), sorted(unavailable), sorted(bad_syntax), sources


def _projection(result):
    if result["status"] == "USEFUL" and result["reason_code"] == "impact_found_within_profile":
        decision = "review"
    elif result["status"] == "ABSTAINED" and result["reason_code"] == "no_consumer_found_within_profile":
        decision = "scoped_no_finding"
    else:
        decision = "abstain"
    findings = []
    for f in result.get("findings", []):
        call = f["callsite"]
        findings.append(dict(consumer=f["consumer"]["service"], repository=call["repository"],
                             path=call["path"], line=call["line"], code=f["code"]))
    return dict(decision=decision, status=result["status"], reason=result["reason_code"],
                consumers=sorted({f["consumer"] for f in findings}), findings=findings,
                evidence=[{k: e[k] for k in ("repository", "commit", "path", "start_line", "end_line")}
                          for e in result.get("evidence", []) if e["origin"] == "code"],
                checks_executed=any(f.get("test_executed", False) for f in result.get("findings", [])),
                graph_unknowns=dict(sorted(Counter(u["code"] for u in result["unknowns"]).items())))


def _rehearse(root, *, inputs_only=False):
    roots, pins, migrated, retired, _ = repositories(root)
    env = git_env(root / "git-home")
    provider = roots[PAYOUTS]
    doc_head = _git(provider, env, "commit-tree", _tree(provider, env, {
        "api.py": BASE_SOURCE + LEGACY_SOURCE + CURRENT_SOURCE,
        "README.md": "Clarify export naming. No operation changed.\n",
    }), "-p", pins[PAYOUTS], "-m", "docs-only")
    other_host = _git(roots[MONITOR], env, "commit-tree", _tree(roots[MONITOR], env, {
        "client.py": f"import requests\n\ndef run():\n    return requests.get('https://unrelated.test{LEGACY}')\n",
    }), "-p", pins[MONITOR], "-m", "monitor different host")
    _git(provider, env, "update-ref", "refs/heads/pilot-docs", doc_head)
    _git(roots[MONITOR], env, "update-ref", "refs/heads/pilot-other-host", other_host)
    ownership = root / "ownership.json"
    ownership.write_text(json.dumps({"source": "installation_mapping", "version": PROFILE, "services": OWNERS}),
                         encoding="utf-8")
    policy = {"installation_id": PROFILE, "environment": "synthetic", "subject": "local-review",
              "capabilities": ["read_context", "maintain"],
              "repositories": [{"id": n, "service": n, "root": str(roots[n]), "snapshot": "git",
                                "revision": pins[n]} for n in REPOS],
              "addresses": [{"service": PAYOUTS, "base_url": API}]}
    cases = [
        ("R01", pins | {PAYOUTS: retired}),
        ("R02", pins | migrated | {PAYOUTS: retired, MONITOR: other_host}),
        ("R03", pins | {PAYOUTS: doc_head}),
        ("R04", pins | {PAYOUTS: retired, PARTNERS: "f" * 40}),
    ]
    report = []
    for pr_id, (case_id, revisions) in enumerate(cases, 1):
        candidates, unavailable, syntax_errors, sources = _shared_inputs(roots, revisions, env)
        shared = dict(case_id=case_id, base=pins[PAYOUTS], revision_map=revisions,
                      unavailable_repos=unavailable, syntax_errors=syntax_errors)
        if inputs_only:
            report.append(dict(**shared, sources=sources, provider_diff=_git(
                provider, env, "diff", "--no-ext-diff", pins[PAYOUTS], revisions[PAYOUTS], "--")))
            continue
        analyzer = CoreAnalyzer(policy, root / case_id, ownership_path=str(ownership), code_version=PROFILE)
        try:
            request = dict(schema="agent-graph-output", schema_version="2.0", kind="analysis_request",
                           installation_id=PROFILE, environment="synthetic", request_id=case_id, trigger_kind="pr",
                           source_event=dict(event_id=case_id, resource_version=revisions[PAYOUTS]),
                           repository_revisions=revisions, graph_version=PROFILE,
                           constitution_version=analyzer.constitution_version, model_configuration_id=None,
                           deadline=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                           access_scope=dict(view_id=analyzer.graph.view, repositories=sorted(revisions)),
                           pr=dict(provider="github", repository=PAYOUTS, pr_id=pr_id, base_sha=pins[PAYOUTS],
                                   head_sha=revisions[PAYOUTS]))
            result = analyzer.analyze(request, attachments={"mainline_revisions": pins}, cancelled=lambda: False)
        finally:
            analyzer.close()
        projected = _projection(result)
        if unavailable:
            # A gate for incomplete scoped evidence, not an override of the raw product outcome.
            decision = "abstain"
        else:
            decision = projected["decision"]
        report.append(dict(**shared, candidate_repos=candidates,
                           raw_product_decision=projected["decision"], release_review_decision=decision,
                           product=projected, human_baseline_result=None))
    return dict(profile=PROFILE, release_approved=False, client_evidence=False, timings_measured=False, cases=report)


def run_rehearsal():
    with TemporaryDirectory(prefix="impactmap-payout-pilot-") as tmp:
        return _rehearse(Path(tmp))


def participant_inputs():
    with TemporaryDirectory(prefix="impactmap-payout-inputs-") as tmp:
        return _rehearse(Path(tmp), inputs_only=True)


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("rehearse", help="replay authored fixtures; not an independent evaluation")
    commands.add_parser("inputs", help="export shared synthetic inputs without product results or a key")
    freeze = commands.add_parser("seal", help="freeze one blind answer set before seeing the key")
    freeze.add_argument("answers", type=Path)
    evaluate = commands.add_parser("score", help="score one frozen answer set against independent labels")
    evaluate.add_argument("sealed", type=Path)
    evaluate.add_argument("key", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "rehearse":
            result = run_rehearsal()
        elif args.command == "inputs":
            result = participant_inputs()
        elif args.command == "seal":
            result = seal(_load(args.answers))
        else:
            result = score(_load(args.sealed), _load(args.key))
    except ValueError as exc:
        parser.exit(2, f"invalid input: {exc}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
