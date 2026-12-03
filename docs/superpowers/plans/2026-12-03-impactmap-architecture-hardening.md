# ImpactMap architecture hardening

Baseline: main at `79eaf6f`. Deliver on a separate review branch; do not deploy or update the Box production pin.

- [ ] Add regression coverage for partial extraction; retain historical edges without claiming they are current. Confirm that complete removal still retracts the edge and restored sources refresh it.
- [ ] Make worker readiness distinct from HTTP liveness; exercise stopped and recovered states. Verify fair progress if ingress is continuously waiting.
- [ ] Test and correct evidence boundaries, dependency identities, supported OpenAPI references and path freshness independently.
- [ ] Make development lock installation reproducible; qualify the built release payload before any publish step and document remaining manual gates.
- [ ] Run focused regressions, whole baseline discovery and smoke; review the combined diff. Do not conflate these runs with live tracker, systemd restart or rollback acceptance.

Release convergence is distinct from these changes. No wholesale merge of historical evidence branches; bring tracker runtime changes into a subsequent review only after tracing their dependencies and preserving the regressions in this branch.
