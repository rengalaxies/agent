"""Offline bridge: independently pinned rollout scope + authenticated CI receipts.

The orchestrator supplies approved policies, pinned consumer sources, a unique
review ID, and prior per-cohort plans from its own trusted store. Consumer source
is not handed to the reviewer. This example does not issue tokens or dispatch
tests, and cannot authorize a deployment.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

from examples.release_passport.passport import (
    Discovery, Plan, Policy, SignedReceipt, compile_plan, evaluate,
)
from examples.release_passport.rollout_scope import Coordinates, select

_REVIEW_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,160}")
_MAX_RECEIPTS = 4_096


@dataclass(frozen=True)
class CaseScope:
    policy: Policy
    discovery: Discovery
    provider_source: str
    consumer_sources: tuple[tuple[str, str], ...]
    prior: Plan | None = None


@dataclass(frozen=True)
class Handoff:
    verdict: str
    blocked: tuple
    reviewable: tuple[Coordinates, ...]
    release_approved: bool = False


def _nonce(review_id, inventory_digest, row):
    # The passport signs the nonce, alongside the running artifact and test.
    # This names the whole current inventory and one eligible tuple.
    value = json.dumps(["impactmap-rollout-handoff:v1", review_id, inventory_digest, row],
                       ensure_ascii=True, separators=(",", ":"))
    return sha256(value.encode("ascii")).hexdigest()


def prepare(inventory, authority, cases, *, review_id, now):
    selection = select(inventory, authority, now=now)
    if selection.blockers:
        return {}, selection.blockers
    if not isinstance(review_id, str) or not _REVIEW_ID.fullmatch(review_id):
        return {}, ("invalid_handoff_review_id",)
    if not isinstance(cases, dict) or set(cases) != set(selection.eligible):
        return {}, ("handoff_policies_do_not_cover_exact_scope",)
    plans = {}
    for row in selection.eligible:
        scope = cases[row]
        if not (isinstance(scope, CaseScope) and isinstance(scope.policy, Policy)
                and isinstance(scope.discovery, Discovery) and scope.policy.scope == inventory.environment
                and (scope.prior is None or isinstance(scope.prior, Plan))):
            return {}, ("invalid_handoff_policy",)
        pins = scope.consumer_sources
        if (type(pins) is not tuple or
                any(type(pair) is not tuple or len(pair) != 2 or
                    not all(isinstance(item, str) for item in pair) for pair in pins)
                or len(dict(pins)) != len(pins)):
            return {}, ("invalid_handoff_consumer_pins",)
        if (not isinstance(scope.discovery.source_sha, str) or
                scope.discovery.source_sha != scope.provider_source):
            return {}, ("unbound_handoff_discovery_source",)
        plan = compile_plan(scope.policy, scope.discovery, provider_source=scope.provider_source,
                           artifact=inventory.artifact, consumers=dict(pins),
                           nonce=_nonce(review_id, authority.inventory_sha256, row), prior=scope.prior)
        plans[row] = (scope.policy, plan)
    return plans, ()


def _distinct(inputs):
    # Only collapse exact identical, serializable event copies. Nonidentical
    # receipts for a check are still verified individually by the passport.
    seen = set()
    for row in inputs:
        try:
            key = json.dumps([row.payload, row.signature], sort_keys=True, allow_nan=False,
                             separators=(",", ":"))
        except (AttributeError, TypeError, ValueError, RecursionError):
            yield row
            continue
        if key not in seen:
            seen.add(key)
            yield row


def review(inventory, authority, cases, receipts, *, review_id, now):
    plans, global_errors = prepare(inventory, authority, cases, review_id=review_id, now=now)
    if global_errors:
        return Handoff("HOLD", (((), global_errors),), ())
    if not isinstance(receipts, dict):
        return Handoff("HOLD", (((), ("invalid_handoff_receipts",)),), ())
    if set(receipts) - set(plans):
        return Handoff("HOLD", (((), ("unrequested_handoff_coordinates",)),), ())
    blocked, ready = [], []
    for row, (policy, plan) in plans.items():
        batch = receipts.get(row, ())
        if type(batch) not in (tuple, list) or len(batch) > _MAX_RECEIPTS or not all(
                isinstance(r, SignedReceipt) for r in batch):
            blocked.append((row, ("invalid_handoff_receipts",)))
            continue
        result = evaluate(policy, plan, _distinct(batch), now=now)
        if result.verdict == "READY_FOR_REVIEW":
            ready.append(row)
        else:
            blocked.append((row, result.reasons))
    return Handoff("HOLD" if blocked else "READY_FOR_REVIEW", tuple(blocked), tuple(ready))
