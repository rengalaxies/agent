# ImpactMap: ten-work stabilization wave

Baseline: reviewed staging candidate and new payout demo at `f6eae28`. The steps below define acceptance order; isolated implementation can run in parallel. No production publication, credentials, main update or deployment.

| # | Work | Exit criterion |
|---|---|---|
| 1 | Make partial coverage visible in release decisions | Jira and PR mark a capped dependency walk as partial and keep verified findings without implying exhaustive coverage; test actual published text. |
| 2 | Keep published PR analysis current | A relevant dependency or runtime change reopens the same GitHub PR result with its known snapshot; controls skip unrelated commits; pending author edits win. |
| 3 | Bound automatic reanalysis and make it restart-safe | Durable, fair scan and bounded dispatch for legacy and changed Jira/PR results; tests show progress across batches and no duplicate generations. |
| 4 | Recover large provider listings | Large Jira listings advance durably without acknowledging partial absence; tests cover paging, restart and invalid cursors. |
| 5 | Reconcile uncertain comment writes safely | A lost or incomplete provider reply cannot by itself authorize another create; signed scopes and confirmed native readback stay enforced. |
| 6 | Make the installed Kaiten profile operable | A standalone installed worker can be validated and launched in dry run; policy/config mismatch fails closed, profile and live guard are explicit. |
| 7 | Expose operator diagnostics | Authenticated report differentiates idle from backed-up or stale work and contains no issue text or credentials; test synthetic backlog and time. |
| 8 | Package a reproducible pilot with negative controls | Exercise positive and negative examples on identical inputs, register what search detects already, and supply a scoring protocol without client claims. |
| 9 | Persist proof that qualifies a release | Gate publication on a receipt tied to the exact bytes and common loaded manifest, fail for missing/mismatched or partial tracker evidence, and carry the receipt with the assets. |
| 10 | Validate and hand over one integrated candidate | Pin the remote tree, run the full suite, build byte-identical archives, exercise installed tracker identity and local rollback, and report what remains untested. |
