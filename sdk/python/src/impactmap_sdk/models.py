from typing import Literal

from pydantic import ConfigDict, Field, model_validator

from ._wire_contract import Claim, CommitSha, Delta, Finding, Freshness, Identifier, Name, Owner, Sha256, SnapshotUse
from ._wire_primitives import Strict


class ProviderRevision(Strict):
    model_config = ConfigDict(frozen=True)

    repository: Name
    base_sha: CommitSha
    head_sha: CommitSha


class ReviewScope(Strict):
    """Expected scope supplied by the caller, never inferred from the result."""
    installation_id: Name
    environment: Name
    request_id: Identifier
    resource_version: str = Field(min_length=1, max_length=200)
    repositories: list[Name] = Field(min_length=1, max_length=64)
    runtime_sources: list[Name] = Field(default_factory=list, max_length=64)
    ownership_sources: list[Name] = Field(default_factory=list, max_length=64)
    provider_revision: ProviderRevision | None = None

    @model_validator(mode="after")
    def validate_grants(self):
        if any(len(items) != len(set(items)) for items in (
                self.repositories, self.runtime_sources, self.ownership_sources)):
            raise ValueError("duplicate_scope_grant")
        return self


class CodeLocator(Strict):
    id: Identifier
    repository: Name
    commit: CommitSha
    blob: CommitSha
    content_sha256: str
    path: str
    start_line: int
    end_line: int
    producer_freshness: Freshness
    producer_provenance: str
    producer_sufficiency: str
    belongs_to_result_snapshots: bool


class EvidenceNote(Strict):
    id: Identifier
    origin: str
    producer_provenance: str
    producer_sufficiency: str
    producer_freshness: Freshness


class ProposedCheck(Strict):
    text: str
    claim_refs: list[Identifier]
    evidence_refs: list[Identifier]
    state: Literal["PROPOSED_ONLY"] = "PROPOSED_ONLY"


class ConsumerReview(Strict):
    service: Name
    owner: Owner
    relationship_refs: list[Identifier]
    code_evidence_ids: list[Identifier]
    findings: list[Finding]
    proposed_checks: list[ProposedCheck]


class Blocker(Strict):
    code: str
    subject: str | None = None


class ReviewBrief(Strict):
    model_config = ConfigDict(frozen=True)

    schema_id: Literal["impactmap-review-brief"] = "impactmap-review-brief"
    schema_version: Literal["1.0"] = "1.0"
    installation_id: Name
    environment: Name
    request_id: Identifier
    resource_version: str
    provider_revision: ProviderRevision | None
    producer_result_sha256: Sha256
    decision: Literal["HUMAN_REVIEW_REQUIRED"] = "HUMAN_REVIEW_REQUIRED"
    release_authorized: Literal[False] = False
    evidence_verification: Literal["PRODUCER_METADATA_ONLY"] = "PRODUCER_METADATA_ONLY"
    instruction_authority: Literal["NONE"] = "NONE"
    analysis_status: str
    analysis_reason: str
    profile: Name
    summary: str
    snapshots: list[SnapshotUse]
    consumers: list[ConsumerReview]
    proposed_deltas: list[Delta]
    claims: list[Claim]
    pinned_code_evidence: list[CodeLocator]
    other_evidence: list[EvidenceNote]
    coverage_blockers: list[Blocker]
