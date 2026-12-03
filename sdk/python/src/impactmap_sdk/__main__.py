import argparse
import json
from pathlib import Path
import sys

from . import ReviewError, load_review

def main():
    parser = argparse.ArgumentParser(description="Build a read-only release review brief from an ImpactMap JSON result.")
    parser.add_argument("--scope", required=True, type=Path, help="Trusted expected request and source grants in JSON.")
    parser.add_argument("result", type=Path, help="Local ImpactMap analysis result JSON.")
    args = parser.parse_args()
    try:
        brief = load_review(args.result, args.scope)
    except ReviewError as exc:
        print(json.dumps({"error": exc.code}), file=sys.stderr)
        return 2
    print(brief.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
