"""Offline entry with a separate review-lineage pin.

A production connector must authenticate and retrieve the newest pin from a
durable owner-controlled record. This module does not invent first reviews or
treat a missing predecessor as first. Scope additions/removals in a continuation
are intentionally excluded from the small pilot; a human must reconcile them.
"""
from dataclasses import dataclass
import re

from examples.release_passport.handoff import CaseScope, Handoff, review
from examples.release_passport.passport import Plan
from examples.release_passport.rollout_scope import Coordinates, select

_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class LineagePin:
    kind: str
    environment: str
    inventory_sha256: str
    review_id: str
    predecessors: tuple[tuple[Coordinates, str], ...]


def _hold(reason):
    return Handoff("HOLD", (((), (reason,)),), ())


def guarded_review(inventory, authority, cases, receipts, *, lineage, review_id, now):
    selected = select(inventory, authority, now=now)
    if selected.blockers:
        return Handoff("HOLD", (((), selected.blockers),), ())
    if (not isinstance(lineage, LineagePin)
            or lineage.environment != inventory.environment
            or lineage.inventory_sha256 != authority.inventory_sha256
            or lineage.review_id != review_id
            or type(lineage.predecessors) is not tuple):
        return _hold("untrusted_handoff_lineage")
    keys = set(selected.eligible)
    if not isinstance(cases, dict) or set(cases) != keys or not all(
            isinstance(entry, CaseScope) for entry in cases.values()):
        return _hold("lineage_case_scope_mismatch")
    if lineage.kind == "first":
        if lineage.predecessors or any(entry.prior is not None for entry in cases.values()):
            return _hold("invalid_first_review_history")
    elif lineage.kind == "continue":
        expected = {}
        for pair in lineage.predecessors:
            if (type(pair) is not tuple or len(pair) != 2 or
                    type(pair[0]) is not tuple or not all(isinstance(x, str) for x in pair[0])
                    or pair[0] in expected or not isinstance(pair[1], str) or not _HASH.fullmatch(pair[1])):
                return _hold("invalid_handoff_predecessor")
            expected[pair[0]] = pair[1]
        if keys != set(expected):
            return _hold("lineage_scope_requires_reconciliation")
        for row, entry in cases.items():
            if not isinstance(entry.prior, Plan) or entry.prior.sha256 != expected[row]:
                return _hold("required_predecessor_unavailable")
    else:
        return _hold("invalid_lineage_kind")
    return review(inventory, authority, cases, receipts, review_id=review_id, now=now)
