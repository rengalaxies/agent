from ._wire_contract import AnalysisResult, ContractError, Owner, dump_document, parse_document
from ._wire_primitives import digest
from .models import Blocker, CodeLocator, ConsumerReview, EvidenceNote, ProposedCheck, ReviewBrief, ReviewScope


class ReviewError(ValueError):
    """A stable, safe-to-display failure code. Input values are never included."""
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _relative(path):
    if (not path or "\\" in path or ":" in path or any(ord(c) < 32 or ord(c) == 127 for c in path)
            or any(p in ("", ".", "..") for p in path.split("/"))):
        raise ReviewError("invalid_repo_path")


def _validate_entities(result, scope):
    entities = ([a.service for a in result.affected] + [d.operation for d in result.deltas]
                + [f.consumer for f in result.findings] + [f.callsite for f in result.findings]
                + [c.consumer for c in result.checks] + [c.subject for c in result.claims if c.subject])
    for a in result.affected:
        entities.extend(a.owner.teams)
        if a.owner.source and a.owner.source not in scope.ownership_sources:
            raise ReviewError("scope_mismatch")
    for r in result.relationships:
        entities.extend((r.source, r.target))
    for e in result.evidence:
        if e.origin == "runtime":
            entities.extend((e.consumer, e.provider))
    for entity in entities:
        if (entity.installation_id != scope.installation_id
                or getattr(entity, "environment", scope.environment) != scope.environment):
            raise ReviewError("scope_mismatch")
        if entity.kind == "callsite":
            if entity.repository not in scope.repositories:
                raise ReviewError("scope_mismatch")
            _relative(entity.path)


def _verify_pins(result, scope):
    if not result.snapshots or any(s.mode != "GIT_COMMIT" for s in result.snapshots):
        raise ReviewError("unpinned_snapshot")
    if any(s.repository not in scope.repositories for s in result.snapshots):
        raise ReviewError("scope_mismatch")
    keys = [(s.repository, s.role) for s in result.snapshots]
    if len(keys) != len(set(keys)):
        raise ReviewError("ambiguous_snapshot")
    provider_pins = [(s.repository, s.role, s.commit) for s in result.snapshots if s.role in ("base", "head")]
    expected = scope.provider_revision
    if result.trigger_kind == "pr":
        if not expected:
            raise ReviewError("provider_scope_required")
        if set(provider_pins) != {(expected.repository, "base", expected.base_sha),
                                  (expected.repository, "head", expected.head_sha)}:
            raise ReviewError("provider_pin_mismatch")
    elif expected is not None or provider_pins:
        raise ReviewError("provider_pin_mismatch")
    return {(s.repository, s.commit) for s in result.snapshots}


def build_review(document: dict, scope: ReviewScope) -> ReviewBrief:
    """Validate a local result and produce an explicitly non-authorizing agent handoff."""
    if not isinstance(scope, ReviewScope):
        raise ReviewError("scope_required")
    try:
        result = parse_document(document)
    except ContractError as exc:
        raise ReviewError(exc.code) from None
    if not isinstance(result, AnalysisResult):
        raise ReviewError("not_a_result")
    if any(getattr(result, key) != getattr(scope, key) for key in (
            "installation_id", "environment", "request_id", "resource_version")):
        raise ReviewError("scope_mismatch")
    if result.status in ("FAILED", "SUPERSEDED"):
        raise ReviewError("result_not_reviewable")
    pinned = _verify_pins(result, scope)
    _validate_entities(result, scope)

    grants = set(scope.repositories + scope.runtime_sources + scope.ownership_sources)
    for source in result.source_freshness:
        allowed = {"git": scope.repositories, "runtime": scope.runtime_sources,
                   "ownership": scope.ownership_sources}.get(source.source_kind)
        if allowed is not None and source.source_id not in allowed:
            raise ReviewError("scope_mismatch")
    for relationship in result.relationships:
        if not set(relationship.visibility) <= grants:
            raise ReviewError("scope_mismatch")
    for gap in result.gaps:
        if gap.repository is not None and gap.repository not in scope.repositories:
            raise ReviewError("scope_mismatch")

    try:
        result_sha = digest(dump_document(result))
    except (UnicodeError, ValueError):
        raise ReviewError("invalid_document") from None

    blockers = {(u.code, u.subject) for u in result.unknowns}
    blockers.update((g.code, g.repository) for g in result.gaps)
    blockers.update(("dependency_not_current", f.consumer.service) for f in result.findings
                    if f.dependency_freshness != "CURRENT")
    blockers.update(("source_not_current", s.source_id) for s in result.source_freshness
                    if s.source_kind in ("git", "runtime", "ownership") and s.freshness.status != "CURRENT")
    if result.status != "USEFUL":
        blockers.add((result.reason_code, None))

    code, other = {}, []
    for evidence in result.evidence:
        if not set(evidence.visibility) <= grants:
            raise ReviewError("scope_mismatch")
        if evidence.origin == "runtime" and evidence.source not in scope.runtime_sources:
            raise ReviewError("scope_mismatch")
        metadata = dict(id=evidence.id, producer_freshness=evidence.freshness,
                        producer_provenance=evidence.provenance, producer_sufficiency=evidence.sufficiency)
        if evidence.freshness.status != "CURRENT" or evidence.provenance != "AUTHENTIC":
            blockers.add(("evidence_not_current_or_authentic", evidence.id))
        if evidence.origin != "code":
            other.append(EvidenceNote(origin=evidence.origin, **metadata))
            continue
        if evidence.repository not in scope.repositories:
            raise ReviewError("scope_mismatch")
        if evidence.snapshot != "GIT_COMMIT":
            raise ReviewError("unpinned_code_evidence")
        _relative(evidence.path)
        matches = (evidence.repository, evidence.commit) in pinned
        if not matches:
            blockers.add(("code_evidence_outside_result_pins", evidence.id))
        code[evidence.id] = CodeLocator(
            repository=evidence.repository, commit=evidence.commit, blob=evidence.blob, path=evidence.path,
            content_sha256=evidence.content_sha256, start_line=evidence.start_line, end_line=evidence.end_line,
            belongs_to_result_snapshots=matches, **metadata)

    if not code:
        blockers.add(("no_pinned_code_evidence", None))
    by_service = {a.service.service: a for a in result.affected}
    if len(by_service) != len(result.affected):
        raise ReviewError("ambiguous_consumer")
    relationship_refs = {r.id: r.evidence_refs for r in result.relationships}
    if len(relationship_refs) != len(result.relationships):
        raise ReviewError("ambiguous_relationship")
    claims = {c.id: c for c in result.claims}
    consumers = []
    services = set(by_service) | {f.consumer.service for f in result.findings} | {c.consumer.service for c in result.checks}
    for service in sorted(services):
        affected = by_service.get(service)
        owner = affected.owner if affected else Owner(status="UNKNOWN", teams=[], source=None)
        if owner.status != "KNOWN":
            blockers.add(("owner_unresolved", service))
        refs = affected.relationship_refs if affected else []
        evidence_ids = {eid for rid in refs for eid in relationship_refs[rid]}
        findings = [f for f in result.findings if f.consumer.service == service]
        evidence_ids.update(eid for f in findings for eid in f.evidence_refs)
        checks = []
        for check in result.checks:
            if check.consumer.service != service:
                continue
            check_refs = sorted({eid for cid in check.claim_refs for eid in claims[cid].evidence_refs})
            evidence_ids.update(check_refs)
            checks.append(ProposedCheck(text=check.text, claim_refs=check.claim_refs, evidence_refs=check_refs))
        consumers.append(ConsumerReview(service=service, owner=owner, relationship_refs=refs,
                                        code_evidence_ids=sorted(evidence_ids & code.keys()),
                                        findings=findings, proposed_checks=checks))
    if not consumers:
        blockers.add(("no_verified_consumer_coverage", None))
    return ReviewBrief(
        installation_id=result.installation_id, environment=result.environment, request_id=result.request_id,
        resource_version=result.resource_version, provider_revision=scope.provider_revision,
        producer_result_sha256=result_sha,
        analysis_status=result.status, analysis_reason=result.reason_code, profile=result.profile, summary=result.summary,
        snapshots=result.snapshots, consumers=consumers, proposed_deltas=result.deltas, claims=result.claims,
        pinned_code_evidence=list(code.values()), other_evidence=other,
        coverage_blockers=[Blocker(code=key, subject=subject)
                           for key, subject in sorted(blockers, key=lambda pair: (pair[0], pair[1] or ""))])
