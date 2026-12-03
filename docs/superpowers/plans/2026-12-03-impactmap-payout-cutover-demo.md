# Business demo: retire a payout export safely

Use a synthetic Git and local HTTP stand, not live tracker data. Keep the historical pagination fixture as an engineering regression, not the main business example.

- Build a provider that offers v1/v2 export and three separately pinned consumers. Two still call v1, one is already migrated.
- Start from a Jira ticket before a PR. Publish named callsites and owners. Move the finance consumer to v2 and prove the same Jira comment updates without distracting a v2-only service.
- Compare a provider PR that removes v1, before and after completion of the consumer migration. Prove the remaining blocker and then scoped absence without claiming release approval.
- Publish a reproducible demo, a short business script and interview questions, with evidence ground truth separate from claims.
