# Review the candidate before promoting it

This runbook is for a candidate build. It does not authorize using real tracker
credentials, running production services, or changing `infra/cloudru/box/release.json`.

## Readiness, backlog and freshness

- `/healthz` is HTTP liveness. `/readyz` reports worker readiness. A ready worker may still be blocked on an upstream provider.
- On the existing authorized local connection, query `GET /status/queue` with the same bearer token as `/status`. It gives active counts, oldest work age, retries, expired leases and successful reconciliation watermark by provider. The endpoint returns aggregates, not work item IDs or bodies.
- Healthy idle work has no active work and fresh cursors. Work due with a rising oldest age points to queue lag. A provider with an overdue cursor needs a connector check, even when the worker is green. For a paginated Jira scan, a partial page is progress, not a completed provider watermark.
- Confirm diagnosis in the existing protected status before retrying work. An uncertain create is different from a confirmed refusal. For Jira/Kaiten, check the bound issue/card and native comment before authorizing a second comment. Do not delete state or clear the ambiguity as a routine retry. Box refuses a downgrade with unresolved live create evidence when the target cannot be identified as guard-aware. An older backup does not erase a potential remote side effect. A standalone/manual swap is outside this protection.

## Review the dependency finding

- Start with the code or runtime evidence that actually supports the affected operation, the pinned version, and the owner of the next check.
- A truncated graph search or unavailable configured repository produces an expressly partial result. Keep the supported finding and do not read the list as exhaustive.
- Automatic refresh considers an eligible Jira task or GitHub PR and runs in bounded background batches. It can update the same native comment. Bitbucket/Kaiten still have their normal provider-event/reconciliation lifecycle without this new scoped graph refresh.
- For a new pilot, run the [payout validation exercise](../../product/pilot/PAYOUT-INDEPENDENT-VALIDATION.md). Give interview participants the identical source packet, not the authored answer key.

## Verify identity and launch

For standalone Bitbucket→Kaiten, use the [installed preflight and isolated dry-run guide](../../../infra/agent_service/README.md#installed-operator-preflight-and-foreground-launch-linux). Use separate state and local mirrors. Confirm the loaded release and manifest before interpreting any result.

Before promotion, review the archive SHA, commit and `qualification.json` together. The receipt records loopback cases and the common manifest actually loaded by both tracker profiles. It is not a signature, live-tenant validation, proof of production permissions, or approval to deploy. A new commit or changed archive requires a new qualification. Run any later live-tenant smoke only in an explicitly approved test scope.
