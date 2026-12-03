"""Offline entry point for the finite rollout inventory review example."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import time

from examples.release_passport.rollout_scope import AuthorityPin, Inventory, Review, Run, review

_FILE_MAX = 2 * 1024 * 1024


def _unique_pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate_object_key")
        obj[key] = value
    return obj


def _read(path):
    with path.open("rb") as handle:
        blob = handle.read(_FILE_MAX + 1)
    if len(blob) > _FILE_MAX:
        raise ValueError("document_too_large")
    return json.loads(blob.decode("utf-8"), object_pairs_hook=_unique_pairs)


def _array(value):
    if not isinstance(value,list):
        raise ValueError("array_required")
    return tuple(value)


def _inventory(raw):
    return Inventory(**{**raw, "axes":_array(raw["axes"]),
                       "reachable":tuple(_array(row) for row in _array(raw["reachable"]))})


def _runs(raw):
    return tuple(Run(**{**row,"coordinates":_array(row["coordinates"])}) for row in _array(raw))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for field in ("inventory","authority","runs"):
        parser.add_argument("--"+field,type=Path,required=True)
    parser.add_argument("--now",type=int,help="For deterministic replay only; defaults to Unix UTC clock.")
    args=parser.parse_args(argv)
    try:
        if args.authority.samefile(args.inventory) or args.authority.samefile(args.runs):
            decision=Review("HOLD",("authority_input_not_separate",))
        else:
            inventory=_inventory(_read(args.inventory))
            authority=AuthorityPin(**_read(args.authority))
            results=_runs(_read(args.runs))
            decision=review(inventory,authority,results,now=int(time.time()) if args.now is None else args.now)
    except (OSError, UnicodeError, KeyError, TypeError, ValueError, RecursionError):
        decision=Review("HOLD",("invalid_inventory_or_evidence_document",))
    output = {**asdict(decision),
              "mode": "OFFLINE_REVIEW" if args.now is None else "OFFLINE_REPLAY",
              "ci_evidence_authenticated": False}
    print(json.dumps(output, sort_keys=True))
    return 0 if decision.verdict=="READY_FOR_REVIEW" else 2


if __name__=="__main__":
    raise SystemExit(main())
