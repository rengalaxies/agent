"""Offline proof-of-concept: consumer results inform a human release review.

The caller supplies analyzed, pinned source results, independently measured
artifact digests, a trusted policy/key configuration, and a fresh review nonce.
The gate has no commands, deployment credentials, or publication capability.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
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


def discovery_from_result(raw, *, provider, provider_source, repository=None):
    """Derive the exact removed operation from a local typed analysis result.

    This first adapter handles single-operation retirement only. Incomplete or
    ambiguous results still produce a discovery record but cannot pass the gate.
    """
    from agent_graph.output_contracts import AnalysisResult, ContractError, parse_document

    try:
        result = parse_document(raw)
    except ContractError:
        return Discovery("", provider, None, (), False, False, provider_source)
    if not isinstance(result, AnalysisResult):
        return Discovery("", provider, None, (), False, False, provider_source)
    scope = f"{result.installation_id}/{result.environment}"
    repository = repository or provider
    deltas = [d for d in result.deltas if d.operation.service == provider and d.code == "OPERATION_REMOVED"
              and d.operation.installation_id == result.installation_id
              and d.operation.environment == result.environment]
    evidences = {e.id: e for e in result.evidence}
    operation = f"{deltas[0].operation.method} {deltas[0].operation.route}" if len(deltas) == 1 else None
    precise = bool(operation and len(result.deltas) == 1)
    observed = {f.consumer.service for f in result.findings if f.code == "OPERATION_REMOVED"
                and f.consumer.installation_id == result.installation_id
                and f.consumer.environment == result.environment}
    pinned = any(s.role == "head" and s.repository == repository and s.mode == "GIT_COMMIT"
                 and s.commit == provider_source for s in result.snapshots)
    cites = [evidences[r] for r in deltas[0].evidence_refs] if precise else []
    code_present = pinned and any(e.origin == "code" and e.repository == repository
                                  and e.snapshot == "GIT_COMMIT" and e.provenance == "AUTHENTIC"
                                  and e.sufficiency == "SUPPORTED_WITHIN_PROFILE" for e in cites)
    complete = (precise and not result.gaps and result.model is None and
                (result.status == "USEFUL" or result.reason_code == "no_consumer_found_within_profile"))
    return Discovery(scope, provider, operation, tuple(sorted(observed)), complete, code_present,
                     provider_source, _hash(result.model_dump(mode="json")))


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
    pins = []
    for name in sorted(required):
        if name not in configured:
            blockers.append(f"missing_trusted_check:{name}")
        pin = consumers.get(name)
        if not _match(_COMMIT, pin):
            blockers.append(f"missing_consumer_sha:{name}")
        else:
            pins.append((name, pin))
    return Plan(policy.sha256, *identity, provider_source, artifact, nonce, tuple(sorted(required)), tuple(pins),
                discovery.evidence_sha256, prior.sha256 if prior else None, tuple(blockers))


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


def evaluate(policy, plan, receipts, *, now):
    """Only separately trusted policy keys can satisfy a request for review."""
    blockers = list(plan.blockers)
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
