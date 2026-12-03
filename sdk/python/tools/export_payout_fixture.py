"""Regenerate consumer handoff fixtures from the synthetic payout cutover Git repos."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile

from agent_service.analysis import build_request
from agent_service.connectors.github import pr_version
from agent_service.core_analyzer import CoreAnalyzer
from examples.payout_cutover.run import API, ENVIRONMENT, FINANCE, INSTALLATION, OWNERS, PAYOUTS, REPOS, repositories


def fixtures(destination):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        roots, base, moved, head, _ = repositories(root)
        current = base | {FINANCE: moved[FINANCE]}
        ownership = root / "ownership.json"
        ownership.write_text(json.dumps(dict(source="installation_mapping", version="demo-v1", services=OWNERS)))
        policy = dict(installation_id=INSTALLATION, environment=ENVIRONMENT, subject="sdk-demo",
                      capabilities=["read_context", "maintain"],
                      repositories=[dict(id=n, service=n, root=str(roots[n]), snapshot="git", revision=current[n])
                                    for n in REPOS], addresses=[dict(service=PAYOUTS, base_url=API)])
        analyzer = CoreAnalyzer(policy, root / "graph", ownership_path=str(ownership), code_version="payout-sdk-demo")
        try:
            analyzer.reconcile_graph(current)
            request = build_request(
                installation_id=INSTALLATION, environment=ENVIRONMENT, request_id="payout-sdk-demo",
                trigger_kind="pr", event_id="payout-sdk-demo-opened",
                resource_version=pr_version(head, "main", ["PAY-42"], base[PAYOUTS]),
                subject=dict(provider="github", repository_id=PAYOUTS, pr_id=42, base_sha=base[PAYOUTS], head_sha=head),
                repository_revisions=current | {PAYOUTS: head}, settings=analyzer.request_settings(),
                deadline=datetime.now(timezone.utc).replace(microsecond=0).isoformat())
            result = analyzer.analyze(request, attachments={"mainline_revisions": current}, cancelled=lambda: False)
        finally:
            analyzer.close()
    if result["status"] != "USEFUL" or {a["service"]["service"] for a in result["affected"]} != {"partner-statements"}:
        raise RuntimeError("unexpected payout example")
    scope = {k: request[k] for k in ("installation_id", "environment", "request_id")}
    scope.update(resource_version=request["source_event"]["resource_version"], repositories=sorted(REPOS),
                 ownership_sources=["installation_mapping"], provider_revision=dict(
                     repository=PAYOUTS, base_sha=base[PAYOUTS], head_sha=head))
    for name, output in (("payout-result.json", result), ("payout-scope.json", scope)):
        destination.joinpath(name).write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    fixtures(Path(__file__).resolve().parents[1] / "tests" / "fixtures")
