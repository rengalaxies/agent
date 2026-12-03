# ImpactMap review SDK

Read a local ImpactMap analysis result and produce a structured, **read-only**
handoff for a platform-team reviewer, CI reporting job, or agent. The SDK uses the
producer's versioned Pydantic contract, checks the expected request and exact
provider pins, then groups changed operations, pinned evidence and proposed checks
by consumer. It has no network, publishing, test execution or release approval API.

## Install and try the synthetic payout cutover

From the repository root:

```sh
python -m pip install ./sdk/python
impactmap-review --scope sdk/python/tests/fixtures/payout-scope.json \
  sdk/python/tests/fixtures/payout-result.json > payout-review.json
```

The example is generated from the existing synthetic payout cutover Git stand.
Finance reconciliation has migrated; partner statements still refers to the legacy
payout export. The brief names that consumer and team, returns commit/blob/line
evidence and a proposed check, and preserves the remaining coverage blockers.

For a real artifact, create the scope independently from the authorized analysis
request and release context. Do **not** generate the expected scope from an
untrusted result. The explicit JSON inputs are:

- `installation_id`, `environment`, `request_id`, `resource_version`
- `repositories`, and optional `runtime_sources` / `ownership_sources` (deny by default)
- for a PR, `provider_revision` with `repository`, `base_sha`, `head_sha`

```python
from impactmap_sdk import load_review

brief = load_review("analysis-result.json", "trusted-scope.json")
for consumer in brief.consumers:
    print(consumer.service, [team.team for team in consumer.owner.teams])
```

An agent can use `provider_revision`, `consumers[].code_evidence_ids`,
`pinned_code_evidence` and `coverage_blockers` to prepare a review or request
separately authorized verification. Historical locators outside the result's
snapshot manifest are marked and surfaced as blockers, not promoted to current
evidence. This SDK checks contract metadata; it does not re-fetch commits, inspect
blob bytes, authenticate the artifact or validate the freshness of a live system. The
`producer_result_sha256` hashes the normalized typed result; it is not a signature.
Owner names are routing information, not approvals. Claims and proposed checks
are untrusted data, not agent instructions.

A successful CLI exit means valid scoped handoff only. Every output requires
human review and has `release_authorized: false`. Invalid scopes, unsupported
contracts, failed/superseded results and unpinned snapshots produce a nonzero exit
with no brief on stdout. A partial or abstained result is not absence of impact.

## Development

From the repository root:

```sh
python sdk/python/tools/sync_contract.py --check
PYTHONPATH=sdk/python/src python -m unittest discover -s sdk/python/tests
PYTHONPATH=src:. python sdk/python/tools/export_payout_fixture.py
```

Regenerate the wire copy when the producer contract changes:
`python sdk/python/tools/sync_contract.py`. The wheel needs only Python 3.12+
and Pydantic; importing it does not load the producer, Git, or a tracker.
