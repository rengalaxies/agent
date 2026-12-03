"""Check the CI qualification receipt before publishing the exact archive.

This is a consistency check, not a cryptographic signature. The release job must
receive both files from the trusted read-only job in the same workflow run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

SCENARIOS = {
    "fresh_install": "PASS",
    "end_to_end_on_installed_release": "PASS",
    "jira_installed_change_fix_restart": "PASS",
    "kaiten_installed_change_fix_restart": "PASS",
}
CASES = ["100_to_20", "restore_100", "process_restart"]


class QualificationError(ValueError):
    pass


def _read(path, limit):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise QualificationError("metadata_too_large")
        doc = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise QualificationError("malformed_qualification_metadata") from None
    if type(doc) is not dict:
        raise QualificationError("malformed_qualification_metadata")
    return doc, hashlib.sha256(raw).hexdigest()


def verify_receipt(report, archive, manifest, commit, expected_sha):
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise QualificationError("malformed_expected_identity")
    doc, _ = _read(report, 65536)
    manifest_doc, manifest_digest = _read(manifest, 16 * 1024 * 1024)
    code = manifest_doc.get("code")
    if doc.get("commit") != commit or type(code) is not dict or code.get("commit") != commit:
        raise QualificationError("commit_mismatch")
    try:
        with Path(archive).open("rb") as stream:
            actual_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        raise QualificationError("archive_unavailable") from None
    if actual_sha != expected_sha or doc.get("archive_sha256") != actual_sha:
        raise QualificationError("archive_mismatch")
    if doc.get("supervisor") != "process" or doc.get("scope") != "LOOPBACK_FIXTURES_ONLY":
        raise QualificationError("qualification_scope")
    if doc.get("scenarios") != SCENARIOS:
        raise QualificationError("qualification_scenarios")
    profiles = doc.get("bitbucket_tracker_profiles")
    if type(profiles) is not dict or set(profiles) != {"jira", "kaiten"}:
        raise QualificationError("tracker_profiles")
    for profile in profiles.values():
        if (type(profile) is not dict or profile.get("result") != "PASS" or profile.get("same_comment") is not True
                or type(profile.get("create_requests")) is not int or profile["create_requests"] != 1
                or type(profile.get("update_requests")) is not int or profile["update_requests"] < 1
                or profile.get("loaded_commit") != commit or profile.get("loaded_manifest_sha256") != manifest_digest
                or profile.get("cases") != CASES):
            raise QualificationError("tracker_profiles")
    return {"commit": commit, "archive_sha256": actual_sha, "manifest_sha256": manifest_digest,
            "scope": doc["scope"]}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("expected_commit")
    parser.add_argument("expected_archive_sha")
    args = parser.parse_args(argv)
    try:
        result = verify_receipt(args.report, args.archive, args.manifest, args.expected_commit, args.expected_archive_sha)
    except QualificationError as exc:
        parser.exit(1, f"Release qualification refused: {exc}\n")
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
