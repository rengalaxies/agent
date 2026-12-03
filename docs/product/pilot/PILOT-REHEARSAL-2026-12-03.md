# Pilot readiness: rehearsal, not customer evidence

Readiness review: 2026-12-03. Executed code: e742cf4a0ab6729b038b08985b0fc87168f39893 (tree 8e45900b6333bbe80b4181f9f17aaa4f5e743f4c). This document does not qualify a new shipment, tracker, environment, or release.

## What reproduced

- 15 focused unit/integration tests for the payout intake, cutover and release passport passed locally.
- Four authored Python HTTP cases: real callers in fixture, same path on a different host, docs-only change, and a pinned source not available. A literal control using removed endpoint + exact provider host + an explicit incomplete-scope state matched all four on decision class and exact caller set. This is decision agreement on built-for-purpose fixtures, not a holdout or comparison with an enterprise agent.
- The local checks returned [200,404] before consumer migration and [200,200] after. The passport stayed HOLD when the result was missing or bound to an earlier candidate, then READY_FOR_REVIEW. It never approved release.
- A self-check of the evaluator counted missing assignments, kept unmeasured time null, detected intentionally unsafe/no-finding decisions and a false blocker, and rejected a modified sealed answer. It tested the evaluator, not external participants.

See [the fixture protocol](PAYOUT-INDEPENDENT-VALIDATION.md), [passport](API-RETIREMENT-PASSPORT.md), and [current interview/holdout design](INTERVIEW-DESIGN-2026-12-03.md).

## How to use it

1. The authored inputs are onboarding material. Do not treat them as a blind comparison: maintainers and prospective participants could see their source. Hand out only inputs and a blank form, never the key or a product result in the control arm.
2. First qualify one permitted past failure and two comparable safe controls. For the 12-case API holdout, retain 6 risk, 4 safe and 2 incomplete cases, then run two independent attempts per case on equal access, code versions, toolchain, CI and time. Use the actual existing agent and process in the control arm.
3. A separately appointed custodian locks the oracle and records hash-receipt time before reveal. A hash proves integrity, not when it was created. The assessor sees blinded IDs; confirm code evidence against the pinned versions. No unobserved case is marked successful.
4. Any unsupported reassurance stops the run. A safe control with an unjustified HOLD must be manually classified as a false blocker: the current simple scorer only counts a review decision against a scoped-no-finding oracle. A legitimate abstention due to missing inputs is not a false blocker. Preserve missing outcomes and separately report both active work and waiting.
5. The former configuration/rollback research task is separate: test the same observed customer operation before, after application and after rollback. An HTTP retirement fixture does not validate restoration after configuration rollback.

## Decision and economics

At 240 relevant changes per year and 2,500 RUB per loaded hour, five active minutes save 50,000 RUB of annual capacity-equivalent. The 300,000 RUB license-only assumption breaks even at 30 minutes per case; 420,000 RUB in illustrative annual total cost raises it to 42 minutes. These are not customer costs, revenue or willingness to pay. Qualify each role's active labour, onboarding/maintenance, real frequency and risk separately.

Interviews can start when the owner decides to invite people. A customer comparison and external test-tenant install remain unstarted. Production is not qualified. If existing tools reach the same decision within comparable labour, use a thin integration or stop. Focus the product claim on a missed obligation and version-bound evidence between teams, not on outsearching a well-configured host-aware baseline.
