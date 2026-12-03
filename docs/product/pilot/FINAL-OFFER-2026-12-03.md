# Decision: close a cross-team API retirement with evidence

The first product is a focused add-on to existing CI and the tracker, not a new CI
platform or a generic agent. Its customer is a platform/API owner already
planning to retire an internal HTTP API with at least two independently governed
consumer teams. The workflow is relevant when one release owner still reconciles
checks manually because those teams have separate repositories, access and CI.

## Value proposition

Know whose confirmation is still missing before retiring an old API. Consumer
teams execute their own approved business checks and share only a signed
result bound to the current candidate and its authorized rollout scope, not
their source or raw logs. The release owner can see incomplete evidence and
remains the only decision maker. No claim of complete customer discovery,
automatic choice of arbitrary tests, or unattended deployment.

Keep: existing CI, one internal retirement, Python/HTTP first, an independent
rollout inventory pin, and per-consumer requirements persisting across reviews.
Do not prioritize: pure dependency search, cheaper-behavior synthesis, optional
projection cache, a generic corporate agent, or broad connector expansion.
Those are either covered by a strong baseline, slower on the stress fixture,
or unvalidated in a realistic context.

## What became executable

The existing offline scope guard now composes with the signed consumer passport:
exact trusted rollout coordinates are paired with version-bound business
checks. Signed receipts from a different cohort, review, artifact, stale scope
or wrong run do not satisfy a current obligation. Identical copied receipts are
idempotent. Known successful cohorts are retained even when another lacks proof.
No business records, raw logs, deployment commands or third-party permissions
are sent by the example.

```sh
PYTHONPATH=src:. python -m examples.release_passport.handoff_demo
PYTHONPATH=src:. python -m examples.release_passport.handoff_benchmark
PYTHONPATH=src:. python -m unittest examples.release_passport.test_handoff
```

The demo observes a partner statement missing one settlement while provider
HTTP returns 200, then rejects receipts from the old version, then accepts the
new signed evidence only as ready for human review. Across 384 authored cases,
HTTP-only produced 240 false-ready decisions. The composite and a strong CI
control supplied the same exact policy and cryptographic bindings both scored
384/384. This is offline protocol behavior, not a head-to-head customer win or
measurement of hours saved. The hand-configured comparator uses the same
primitives; the question is the cost of integrating and maintaining them.

The authority pin and the trusted CI key configuration currently come from the
caller. Freshness of deployment inventories, customer enrollment, retention,
transport, issuer revocation, and rollback of real data are not covered. This
code does not authorize deployments and is not deployed on the running service.

## Kill decision

Proceed only as an add-on on one approved case, one provider and at least two
owner-isolated teams. Compare the actual customer CI, catalog, agent and tracker
with that workflow plus ImpactMap. Freeze scope and evidence; use the initial
setup and two follow-up changes. Count active labour across both parties,
manual evidence requests, reset/transfer when ownership changes, and maintenance.
Proceed only if established checks remain at least as safe, there is no false
ready, and total time and cost after setup improve enough to cover the buyer's
stated threshold. Pre-register the time and cost calculation; no observed
customer differential or willingness to pay is claimed.

If configured CI already provides the same evidence at similar or lower total
cost, do not sell a new platform: use a thin tracker/CI integration or stop.
