# Independent audit: pilot verdict after the final-offer experiment

## Decision

No production gate and no standalone product launch. One read-only shadow
comparison is justified only with a real, imminent internal API retirement,
at least two teams with separate CI, an owner, permitted evidence and an
observable current coordination gap. If their existing setup already has
current evidence from all owners, use a thin existing-tool integration or
do not pursue the opportunity.

## Fresh comparison

Twelve synthetic, prelabelled decision cards covering known/open owners,
duplicate delivery, missing and stale evidence, issuer rollover, current
inventory, exact business assertion and scope. Both separate agent runs and an
independent file-based CI policy reached 12/12 on the shared normalized facts.
The CI did not import ImpactMap. An HTTP-only control gave two correct and ten
false-ready; accepting green results for currently known checks gave three
correct and nine false-ready. The facts include synthetic signature-validation
flags, not cryptographic proof: actual signing and exact bindings are tested
separately. Do not infer superiority, model reliability or customer labour from
these cards.

## Findings and candidate corrections

- The typed discovery adapter enforces current source evidence and does not
  drop required consumer source pins. Observed or retained consumers must have
  matching Git revisions in the approved CI scope; relevant incomplete
  coverage, ambiguous repository identities and expired evidence cause HOLD.
- The guarded handoff requires a separate lineage pin. It distinguishes a
  trusted first review from a continuation and binds each eligible cohort to
  its expected prior plan. An absent predecessor or changed cohort set does
  not silently reset existing obligations. In 160 synthetic scenarios, the old
  path mistakenly accepted 80 with missing history; the guarded path held all
  80 and accepted the 80 valid continuations for human review.
- Onboarding and authentication remain external: the code does not establish
  that the authority's source is newest or semantically complete, authenticate
  operator-supplied policy pins, enroll/revoke CI keys, or persist lineage
  through restart. A signed result is not proof that an adequate business
  invariant ran. Maintain verified cohort/test-owner assignments and measure
  retention and restart before productization. The earlier helper without
  lineage is an offline replay primitive, not a qualified live entry point.

## Primary alternatives to evaluate first

- [Pact can-i-deploy](https://docs.pact.io/pact_broker/can_i_deploy) and its broker
  record compatibility for known contracts and version environments.
- [Moesif deprecation workflow](https://www.moesif.com/blog/api-product-management/deprecation/How-to-Properly-Deprecate-an-API-Using-Moesif/)
  covers observed client cohorts and migration communication.
- [Signadot](https://www.signadot.com/docs/concepts/smart-tests-and-jobs) runs
  authored scenario checks before merge.
- [GitHub workflow attestation verification](https://cli.github.com/manual/gh_attestation_verify)
  plus [in-toto test predicates](https://github.com/in-toto/attestation/blob/main/spec/predicates/test-result.md),
  catalog and CI policies are the closest composable control. Predicate truth
  and scope completeness are not guaranteed by a signature on either path.

## Gate before further product investment

No automatic release authority; maintain owner veto and an independent evidence
review. Compare active time across both teams and integration maintenance,
initial configuration and two follow-up changes against their best incumbent
workflow. Stop on incorrect readiness, unsupported source drift, or any
unauthorized visibility expansion. Accept only if measured quality is not lower
and total labour and customer cost improve sufficiently to clear their TCO.
Interest, access to a sample and simulated test counts are not paid demand.
