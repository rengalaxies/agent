# One release for Jira and Kaiten

The Jira and Kaiten evidence in the repository was collected on separately pinned trees. A green build of the main-branch service is not combined tracker acceptance. The production pin is independent of branch and CI state and is not changed as part of architecture hardening.

## Reconcile the source trees before qualification

1. Use [E2](https://github.com/rengalaxies/agent/tree/f50cdf255c5da36fcfc5882ffb1638c1348e190c) as the source for reviewing the tracker changes, not as a release base, and [E1](https://github.com/rengalaxies/agent/tree/3973cd664a9f438d643c640cf2719c0a4e1153be) as evidence for the Kaiten replay scenario. Do not merge an evidence branch wholesale.
2. Port the tracker contract, the Kaiten connector and the Bitbucket normalization path with their fake-provider tests. Then wire the connector through current config, service, publication and state. Preserve current worker recovery, readiness and resource-generation semantics; review every changed service boundary separately.
3. Treat scoped UI as its own review. Preserve workspace/project/resource filtering and distinguish a UI/readback result from tracker delivery evidence. Do not copy historical logs, fixture credentials, provider configuration or infrastructure snapshots.
4. Build from a single reviewed commit. Record SHA, manifest release ID, archive SHA-256 and run IDs. Use that same archive for both tracker fixtures, restart and rollback. A respecified build restarts qualification.

## Candidate checklist

| Check | Jira fixture | Kaiten fixture | Pass condition |
|---|---|---|---|
| First analysis, then corrected build | Same issue | Same card | Initial result is delivered; corrected result updates the same comment. |
| Repeat delivery | Redeliver the same event | Poll or deliver the same state | No duplicate analysis side effects or comments, and no result from an obsolete generation. |
| Dependency completeness | Repeat with a source missing | Repeat with a source missing | Last verified relationship may be shown as stale; missing input is not a verified removal. |
| Provider interruption | Temporarily unavailable fixture | Temporarily unavailable fixture | Durable work resumes; a pending write is resolved without duplicating a comment. |
| Restart and rollback | Same installed archive and persistent state | Same installed archive and persistent state | Restart restores readiness and work; rollback restores the prior verified release and reads compatible state. |
| Release identity | Read back installed manifest at each stage | Read back installed manifest at each stage | Both pass on the same SHA and archive digest. |

Local/CI fixtures come first; only then repeat on an explicitly authorized non-production tracker scope. Keep the live rollout and Box pin as a separate reviewed decision with rollback evidence. A check not run is recorded as **NOT RUN**, not inferred from the historical E1/E2 reports or the offline smoke.
