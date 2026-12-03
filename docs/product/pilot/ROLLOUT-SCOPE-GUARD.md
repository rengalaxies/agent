# Finite rollout scope guard (candidate, offline only)

The reachability experiment uncovered a concrete failure mode: a well-formed
older inventory can omit a newly reachable version combination. Running only
the proposed subset then hides a real regression. Shape checks alone are not a
basis for release review.

The example now separates the rules that select a finite set of rollout cases
from the rollout owner's current inventory pin. The pin binds the environment,
generation, candidate artifact, canonical inventory digest, and expiry. CI
outcome metadata must cover every eligible case exactly once and bind to the
same artifact and inventory. Missing, duplicate, unexpected, stale, failed and
non-passing entries cannot produce readiness. A shape check does not establish
the authenticity or completeness of the authority's declaration.

## Offline usage

Run from this checkout. Supply three separate JSON files: the asserted
Inventory, an independent AuthorityPin trusted by the caller, and a finite
array of Run results for that scope.

```sh
PYTHONPATH=src:. python -m examples.release_passport.rollout_review \
  --inventory inventory.json --authority authority.json --runs runs.json
PYTHONPATH=src:. python -m unittest -v \
  examples.release_passport.test_rollout_scope \
  examples.release_passport.test_rollout_review_cli \
  examples.release_passport.test_rollout_scope_stress
```

The review returns JSON and status 0 for READY_FOR_REVIEW, otherwise status 2
for HOLD. `release_approved` is always false. `--now` is solely for deterministic
replay; live callers should use the default UTC clock. Paths must belong to
three recognized input roles; the authority file cannot alias an input under
review. The example does not authenticate the authority file or CI transport
by itself. Its output always sets `ci_evidence_authenticated=false`. With
`--now`, the JSON mode is explicitly `OFFLINE_REPLAY`; an automated release
consumer must never interpret this exit code or mode as authorization.
A trusted owner must supply the correct pin independently and
CI must attest actual tests before these hints can inform a real review.

The 1,200 seeded business replays cover confirmations, reordering, stale or
partial scope, omission, duplicate and invalid run entries, expired authority,
wrong artifact, and revision drift. They are synthetic, not twelve hundred
customer releases. This component does not deploy a release or change the
running service or infrastructure. The previous passport continues to focus on
consumer-side evidence. See [the previous controlled rehearsal](PILOT-REHEARSAL-2026-12-03.md).
