"""Offline proof-of-concept: consumer results inform a human release review.

The caller supplies analyzed, pinned source results, independently measured
artifact digests, a trusted policy/key configuration, and a fresh review nonce.
The gate has no commands, deployment credentials, or publication capability.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

_HEX_256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_SIGNATURE = re.compile(r"[0-9a-f]{128}")
_NAME = re.compile(r"[A-Za-z0-9_.:/-]{1,200}")
_OUTCOMES = {"PASS", "FAIL", "ERROR"}
_MAX_TTL = 86_400
_DOMAIN = b"impactmap:consumer-receipt:v1\0"
_COVERAGE_UNKNOWNS = {"impact_scope_truncated", "code_scope_unavailable", "unclassified_change"}


def _canon(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def _hash(value):
    return hashlib.sha256(_canon(value)).hexdigest()


def _match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


@dataclass(frozen=True)
class Discovery:
    scope: str
    provider: str
    operation: str | None
    consumers: tuple[str, ...]
    complete: bool
    code_present: bool
    source_sha: str | None = None
    evidence_sha256: str | None = None
    # None is the explicitly manual/offline fixture path. A typed result uses
    # an empty tuple for a missing basis, not None, so it cannot bypass checks.
    consumer_snapshots: tuple[tuple[str, str], ...] | None = None
    observed_repositories: tuple[tuple[str, tuple[str, ...]], ...] = ()
    source_windows: tuple[tuple[str | None, str | None], ...] = ()


def _current(freshness):
    return freshness.status == "CURRENT" and not freshness.reasons


def _current_code(evidence, repository, commits):
    return (evidence.origin == "code" and evidence.repository == repository
            and evidence.snapshot == "GIT_COMMIT" and evidence.commit in commits
            and evidence.provenance == "AUTHENTIC" and evidence.sufficiency == "SUPPORTED_WITHIN_PROFILE"
            and _current(evidence.freshness))


def discovery_from_result(raw, *, provider, provider_source, repository=None):
    """Derive the exact removed operation from a local typed analysis result.

    This first adapter handles single-operation retirement only. Incomplete or
    ambiguous results still produce a discovery record but cannot pass the gate.
    """
    from agent_graph.output_contracts import AnalysisResult, ContractError, parse_document

    try:
        result = parse_document(raw)
    except ContractError:
        return Discovery("", provider, None, (), False, False, provider_source, consumer_snapshots=())
    if not isinstance(result, AnalysisResult):
        return Discovery("", provider, None, (), False, False, provider_source, consumer_snapshots=())
    scope = f"{result.installation_id}/{result.environment}"
    repository = repository or provider
    deltas = [d for d in result.deltas if d.operation.service == provider and d.code == "OPERATION_REMOVED"
              and d.operation.installation_id == result.installation_id
              and d.operation.environment == result.environment]
    evidences = {e.id: e for e in result.evidence}
    operation = f"{deltas[0].operation.method} {deltas[0].operation.route}" if len(deltas) == 1 else None
    precise = bool(operation and len(result.deltas) == 1)
    findings = [f for f in result.findings if f.code == "OPERATION_REMOVED"
                and f.consumer.installation_id == result.installation_id
                and f.consumer.environment == result.environment]
    observed = {}
    for finding in findings:
        observed.setdefault(finding.consumer.service, set()).add(finding.callsite.repository)

    scopes = {}
    for snap in result.snapshots:
        scopes.setdefault((snap.role, snap.repository), []).append(snap)
    # A consumer basis is only the named Git snapshot with the consumer role.
    bases = {repo: records[0].commit for (role, repo), records in scopes.items()
             if role == "consumer" and len(records) == 1 and records[0].mode == "GIT_COMMIT"}
    head = scopes.get(("head", repository), [])
    base = scopes.get(("base", repository), [])
    pinned = (len(head) == len(base) == 1 and head[0].mode == base[0].mode == "GIT_COMMIT"
              and head[0].commit == provider_source)
    cites = [evidences[r] for r in deltas[0].evidence_refs] if precise else []
    # A removal is established by the old declaration, not an unrelated
    # reachable blob from the same repository.
    provider_code = [e for e in cites if pinned and _current_code(e, repository, (base[0].commit,))]
    code_present = bool(provider_code)

    git_sources = {}
    for source in result.source_freshness:
        if source.source_kind == "git":
            git_sources.setdefault(source.source_id, []).append(source.freshness)
    scope_repos = {s.repository for s in result.snapshots if s.role in ("head", "consumer")}
    code_sources_current = all(len(git_sources.get(r, ())) == 1 and _current(git_sources[r][0])
                               for r in scope_repos)
    finding_code = []
    for finding in findings:
        callsite = finding.callsite
        if (callsite.service != finding.consumer.service or callsite.installation_id != result.installation_id
                or callsite.environment != result.environment or callsite.repository not in bases):
            continue
        matching = [e for ref in finding.evidence_refs if (e := evidences[ref])
                    and _current_code(e, callsite.repository, (bases[callsite.repository],))
                    and e.path == callsite.path and e.start_line <= callsite.line <= e.end_line]
        if matching:
            finding_code.append(matching[0])
    no_coverage_unknowns = not any(u.code in _COVERAGE_UNKNOWNS for u in result.unknowns)
    complete = (precise and not result.gaps and no_coverage_unknowns and code_sources_current
                and len(finding_code) == len(findings) and result.model is None
                and (result.status == "USEFUL" or result.reason_code == "no_consumer_found_within_profile"))
    freshness = ([f for r in sorted(scope_repos) for f in git_sources.get(r, ())]
                 + [e.freshness for e in provider_code + finding_code])
    windows = tuple(dict.fromkeys((f.valid_from, f.valid_until) for f in freshness
                                  if f.valid_from is not None or f.valid_until is not None))
    return Discovery(scope, provider, operation, tuple(sorted(observed)), complete, code_present,
                     provider_source, _hash(result.model_dump(mode="json")), tuple(sorted(bases.items())),
                     tuple((name, tuple(sorted(repos))) for name, repos in sorted(observed.items())), windows)


@dataclass(frozen=True)
class TrustedCheck:
    consumer: str
    check_id: str
    spec_sha256: str
    key_id: str
    public_key_hex: str

    def __post_init__(self):
        if not (all(_match(_NAME, n) for n in (self.consumer, self.check_id, self.key_id))
                and _match(_HEX_256, self.spec_sha256) and _match(_HEX_256, self.public_key_hex)):
            raise ValueError("invalid_trusted_check")


@dataclass(frozen=True)
class Policy:
    policy_id: str
    scope: str
    provider: str
    operation: str
    checks: tuple[TrustedCheck, ...]
    mandatory: tuple[str, ...]

    def __post_init__(self):
        if not isinstance(self.checks, tuple) or not isinstance(self.mandatory, tuple):
            raise ValueError("policy_requires_immutable_inputs")
        if not all(isinstance(check, TrustedCheck) for check in self.checks):
            raise ValueError("invalid_trusted_check")
        if not all(_match(_NAME, n) for n in (self.policy_id, self.scope, self.provider, *self.mandatory)):
            raise ValueError("invalid_policy_scope")
        if not isinstance(self.operation, str) or not 1 <= len(self.operation) <= 512:
            raise ValueError("invalid_policy_operation")
        if len({(c.consumer, c.check_id) for c in self.checks}) != len(self.checks):
            raise ValueError("duplicate_check")
        owners = {}
        for c in self.checks:
            if owners.setdefault(c.public_key_hex, c.consumer) != c.consumer:
                raise ValueError("shared_consumer_key")

    @property
    def sha256(self):
        return _hash(asdict(self))


@dataclass(frozen=True)
class Plan:
    policy_sha256: str
    scope: str
    provider: str
    operation: str
    provider_source: str
    artifact: str
    nonce: str
    required_consumers: tuple[str, ...]
    consumer_sources: tuple[tuple[str, str], ...]
    evidence_sha256: str | None
    prior_plan_sha256: str | None
    blockers: tuple[str, ...]
    source_windows: tuple[tuple[str | None, str | None], ...] = ()

    @property
    def sha256(self):
        return _hash(asdict(self))


def compile_plan(policy, discovery, *, provider_source, artifact, consumers, nonce, prior=None):
    """Compile trusted local inputs, never a plan supplied by a signer."""
    blockers = []
    identity = (policy.scope, policy.provider, policy.operation)
    discovery_identity = (discovery.scope, discovery.provider, discovery.operation)
    if discovery_identity != identity:
        blockers.append("discovery_scope_or_operation_mismatch")
    if discovery.complete is not True:
        blockers.append("incomplete_discovery")
    if discovery.code_present is not True:
        blockers.append("missing_code_evidence")
    if discovery.source_sha is not None and discovery.source_sha != provider_source:
        blockers.append("discovery_head_mismatch")
    if not _match(_COMMIT, provider_source):
        blockers.append("missing_provider_sha")
    if not _match(_HEX_256, artifact):
        blockers.append("missing_artifact_sha256")
    if not _match(_NAME, nonce):
        blockers.append("invalid_review_nonce")

    required = set(policy.mandatory)
    if discovery_identity == identity:
        if any(not _match(_NAME, name) for name in discovery.consumers):
            blockers.append("invalid_discovered_consumer")
        required.update(name for name in discovery.consumers if _match(_NAME, name))
    if prior:
        if (prior.scope, prior.provider, prior.operation) != identity:
            blockers.append("prior_scope_mismatch")
        else:
            required.update(prior.required_consumers)
            if prior.nonce == nonce:
                blockers.append("review_nonce_reuse")
    if not discovery.consumers and prior is None:
        blockers.append("empty_discovery_without_prior_plan")
    if not required:
        blockers.append("zero_required_consumers")
    configured = {c.consumer for c in policy.checks}
    typed_basis = dict(discovery.consumer_snapshots) if discovery.consumer_snapshots is not None else None
    observed_repos = dict(discovery.observed_repositories)
    pins = []
    for name in sorted(required):
        if name not in configured:
            blockers.append(f"missing_trusted_check:{name}")
        pin = consumers.get(name)
        if not _match(_COMMIT, pin):
            blockers.append(f"missing_consumer_sha:{name}")
        else:
            pins.append((name, pin))
            if typed_basis is not None:
                # For a retained/mandatory consumer with no current finding,
                # only an exact repository identity is available. A differing
                # service-to-repository mapping needs a future trusted input.
                repositories = observed_repos.get(name, (name,))
                if len(repositories) != 1 or repositories[0] not in typed_basis:
                    blockers.append(f"missing_consumer_discovery_pin:{name}")
                elif typed_basis[repositories[0]] != pin:
                    blockers.append(f"consumer_discovery_pin_mismatch:{name}")
    return Plan(policy.sha256, *identity, provider_source, artifact, nonce, tuple(sorted(required)), tuple(pins),
                discovery.evidence_sha256, prior.sha256 if prior else None, tuple(blockers), discovery.source_windows)


@dataclass(frozen=True)
class SignedReceipt:
    payload: dict
    signature: str


def _binding(plan, check):
    return {
        "schema": 1,
        "plan_sha256": plan.sha256,
        "policy_sha256": plan.policy_sha256,
        "scope": plan.scope,
        "provider": plan.provider,
        "operation": plan.operation,
        "provider_source": plan.provider_source,
        "artifact": plan.artifact,
        "nonce": plan.nonce,
        "consumer": check.consumer,
        "consumer_source": dict(plan.consumer_sources).get(check.consumer),
        "check_id": check.check_id,
        "spec_sha256": check.spec_sha256,
        "key_id": check.key_id,
    }


def issue_receipt(plan, check, private_key: Ed25519PrivateKey, *, result, result_sha256, issued_at, expires_at):
    """Pure CI-side signing helper. It does not run or decide the check."""
    payload = {**_binding(plan, check), "result": result, "result_sha256": result_sha256,
               "issued_at": issued_at, "expires_at": expires_at}
    return SignedReceipt(payload, private_key.sign(_DOMAIN + _canon(payload)).hex())


@dataclass(frozen=True)
class Decision:
    verdict: str
    reasons: tuple[str, ...]
    passed: tuple[str, ...]
    release_approved: bool = False


def _check_receipt(plan, check, receipt, now):
    binding, payload = _binding(plan, check), receipt.payload
    fields = {*binding, "result", "result_sha256", "issued_at", "expires_at"}
    if set(payload) != fields or any(type(payload[k]) is not type(value) or payload[k] != value
                                    for k, value in binding.items()):
        return "receipt_binding_mismatch"
    start, end = payload["issued_at"], payload["expires_at"]
    if not (type(now) is type(start) is type(end) is int and 0 <= start <= now < end
            and 0 < end - start <= _MAX_TTL):
        return "receipt_not_current"
    result = payload["result"]
    if not (isinstance(result, str) and result in _OUTCOMES and _match(_HEX_256, payload["result_sha256"])):
        return "invalid_receipt_outcome"
    if not _match(_SIGNATURE, receipt.signature):
        return "invalid_consumer_signature"
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(check.public_key_hex))
        key.verify(bytes.fromhex(receipt.signature), _DOMAIN + _canon(payload))
    except (InvalidSignature, ValueError):
        return "invalid_consumer_signature"
    return {"PASS": None, "FAIL": "consumer_check_failed", "ERROR": "consumer_check_error"}[result]


def _source_window_current(now, windows):
    try:
        moment = datetime.fromtimestamp(now, timezone.utc)
        for first, until in windows:
            if first is not None and moment < datetime.fromisoformat(first):
                return False
            if until is not None and moment >= datetime.fromisoformat(until):
                return False
        return True
    except (TypeError, ValueError, OverflowError, OSError):
        return False


def evaluate(policy, plan, receipts, *, now):
    """Only separately trusted policy keys can satisfy a request for review."""
    blockers = list(plan.blockers)
    if plan.source_windows and (type(now) is not int or not _source_window_current(now, plan.source_windows)):
        blockers.append("discovery_source_window_not_current")
    passed, by_check = [], {}
    checks = {(c.consumer, c.check_id): c for c in policy.checks if c.consumer in plan.required_consumers}
    if plan.policy_sha256 != policy.sha256 or (plan.scope, plan.provider, plan.operation) != (
            policy.scope, policy.provider, policy.operation):
        return Decision("HOLD", ("untrusted_plan_policy",), ())
    if not set(policy.mandatory).issubset(plan.required_consumers):
        blockers.append("missing_mandatory_consumer")
    if not checks:
        blockers.append("zero_required_checks")
    for receipt in receipts:
        if not (isinstance(receipt, SignedReceipt) and isinstance(receipt.payload, dict)):
            blockers.append("invalid_receipt")
            continue
        owner, name = receipt.payload.get("consumer"), receipt.payload.get("check_id")
        if not (isinstance(owner, str) and isinstance(name, str) and (owner, name) in checks):
            blockers.append("unrequested_receipt")
            continue
        by_check.setdefault((owner, name), []).append(receipt)
    for identity, check in sorted(checks.items()):
        label = "/".join(identity)
        matching = by_check.get(identity, [])
        if not matching:
            blockers.append(f"missing_receipt:{label}")
            continue
        reasons = [_check_receipt(plan, check, r, now) for r in matching]
        defects = sorted(set(reason for reason in reasons if reason))
        if defects:
            blockers.extend(f"{reason}:{label}" for reason in defects)
        else:
            passed.append(label)
    return Decision("HOLD" if blockers else "READY_FOR_REVIEW", tuple(dict.fromkeys(blockers)), tuple(passed))
