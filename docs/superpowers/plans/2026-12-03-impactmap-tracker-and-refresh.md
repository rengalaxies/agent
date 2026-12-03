# Tracker candidate and selective refresh

Base: the reviewed architecture-hardening tip. Keep the existing production pin and release approvals. Integrate once both workstreams pass their own tests.

- [ ] Bring the Kaiten connector and Bitbucket-to-card binding to the service without donor UI, operational data or provider credentials.
- [ ] Exercise the verified installed code and venv with two isolated fixture profiles: Box GitHub/Jira and Bitbucket/Kaiten. Require actual comment create/update/readback, same native comment IDs, bounded restart, and the same loaded release identity. Keep default production publishing unchanged.
- [ ] Persist a meaningful dependency basis alongside each eligible published result. Reconcile affected resources only, retaining comment identity; prove unrelated edits are quiet and restart is safe.
- [ ] Run local fixture tests, reproducible build and installed qualification on the integrated candidate. Report live provider and deployment validation separately.
