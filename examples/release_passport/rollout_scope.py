"""Read-only planning for a finite rollout scope, with an independent inventory pin.

The caller must get the pin from the rollout owner, not from the inventory
being reviewed. No connector, signature authority, CI trigger or deploy exists
here. A valid pin identifies the inventory; it does not prove the owner knows
about every live combination or that a given CI test is adequate.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

_TOKEN = re.compile(r"[A-Za-z0-9_.:/-]{1,160}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MAX_POINTS = 4_096
_MAX_AXES = 12
_MAX_WINDOW = 86_400
Coordinates = tuple[str, ...]


@dataclass(frozen=True)
class Inventory:
    environment: str
    generation: str
    artifact: str
    axes: tuple[str, ...]
    reachable: tuple[Coordinates, ...]
    complete: bool
    issued_at: int
    expires_at: int


@dataclass(frozen=True)
class AuthorityPin:
    environment: str
    generation: str
    artifact: str
    inventory_sha256: str
    expires_at: int


@dataclass(frozen=True)
class Run:
    coordinates: Coordinates
    artifact: str
    inventory_sha256: str
    outcome: str


@dataclass(frozen=True)
class Review:
    verdict: str
    blockers: tuple[str, ...]
    eligible: tuple[Coordinates, ...] = ()
    release_approved: bool = False


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _token(value):
    return _matches(_TOKEN, value)


def _coordinates(value, width):
    return type(value) is tuple and len(value) == width and all(_token(v) for v in value)


def _inventory_shape(inventory):
    return (
        isinstance(inventory, Inventory)
        and _token(inventory.environment)
        and _token(inventory.generation)
        and _matches(_DIGEST, inventory.artifact)
        and type(inventory.issued_at) is int
        and type(inventory.expires_at) is int
        and 0 <= inventory.issued_at < inventory.expires_at
        and inventory.expires_at - inventory.issued_at <= _MAX_WINDOW
        and type(inventory.complete) is bool
        and type(inventory.axes) is tuple
        and 0 < len(inventory.axes) <= _MAX_AXES
        and all(_token(v) for v in inventory.axes)
        and len(set(inventory.axes)) == len(inventory.axes)
        and type(inventory.reachable) is tuple
        and 0 < len(inventory.reachable) <= _MAX_POINTS
        and all(_coordinates(row, len(inventory.axes)) for row in inventory.reachable)
        and len(set(inventory.reachable)) == len(inventory.reachable)
    )


def inventory_digest(inventory):
    """Canonical under row reordering; preserves axis order and all bindings."""
    if not _inventory_shape(inventory):
        raise ValueError("invalid_inventory_shape")
    payload = [
        "impactmap-rollout-inventory:v1", inventory.environment,
        inventory.generation, inventory.artifact, inventory.axes,
        sorted(inventory.reachable), inventory.complete,
        inventory.issued_at, inventory.expires_at,
    ]
    blob = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return sha256(blob).hexdigest()


def select(inventory, authority, *, now):
    """Return eligible cases only when a current, independently supplied pin agrees."""
    if type(now) is not int or now < 0:
        return Review("HOLD", ("invalid_clock",))
    if not _inventory_shape(inventory):
        return Review("HOLD", ("invalid_inventory_shape",))
    if not (isinstance(authority, AuthorityPin) and _token(authority.environment)
            and _token(authority.generation) and _matches(_DIGEST, authority.artifact)
            and _matches(_DIGEST, authority.inventory_sha256) and type(authority.expires_at) is int):
        return Review("HOLD", ("invalid_authority_pin",))
    blockers = []
    if not inventory.complete:
        blockers.append("incomplete_inventory")
    if not (inventory.issued_at <= now < min(inventory.expires_at, authority.expires_at)):
        blockers.append("inventory_or_authority_not_current")
    if (authority.environment, authority.generation, authority.artifact) != (
            inventory.environment, inventory.generation, inventory.artifact):
        blockers.append("inventory_identity_mismatch")
    if inventory_digest(inventory) != authority.inventory_sha256:
        blockers.append("inventory_digest_mismatch")
    if blockers:
        return Review("HOLD", tuple(blockers))
    return Review("COLLECT_EVIDENCE", (), tuple(sorted(inventory.reachable)))


def review(inventory, authority, runs, *, now):
    """Never return deployment approval, even with passing CI outcome metadata."""
    selection = select(inventory, authority, now=now)
    if selection.blockers:
        return selection
    if type(runs) not in (tuple,list) or len(runs) > _MAX_POINTS:
        return Review("HOLD", ("invalid_run_collection",), selection.eligible)
    expected = set(selection.eligible)
    seen = set()
    blockers = []
    for run in runs:
        if not isinstance(run,Run) or not _coordinates(run.coordinates, len(inventory.axes)):
            blockers.append("invalid_run")
            continue
        if run.coordinates not in expected:
            blockers.append("unsolicited_run")
            continue
        if run.coordinates in seen:
            blockers.append("duplicate_run")
        seen.add(run.coordinates)
        if run.artifact != inventory.artifact or run.inventory_sha256 != authority.inventory_sha256:
            blockers.append("run_binding_mismatch")
        if run.outcome != "PASS":
            blockers.append("run_not_passing")
    if expected - seen:
        blockers.append("missing_run")
    if blockers:
        return Review("HOLD", tuple(dict.fromkeys(blockers)), selection.eligible)
    return Review("READY_FOR_REVIEW", (), selection.eligible)
