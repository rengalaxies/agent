"""Offline check and foreground launch for an installed standalone Kaiten profile."""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

APP = Path(__file__).resolve().parents[3]
RELEASE = APP.parent

if __name__ == "__main__":
    sys.path[:0] = [str(APP / "src"), str(APP)]

from agent_graph.contracts import GraphError, Policy  # noqa: E402
from agent_graph.git_sources import GitReader  # noqa: E402
from agent_service.config import ServiceConfig, _document, build_connectors  # noqa: E402
from agent_service.http import ClientError  # noqa: E402
from tools.agent_service.box import launch  # noqa: E402
from tools.agent_service.box.layout import running_in, venv_python  # noqa: E402
from tools.agent_service.box.release import ReleaseError  # noqa: E402

HEX_COMMIT = re.compile(r"[0-9a-f]{40}")
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
LOOPBACK = {"127.0.0.1", "::1"}
LAYOUT = ("queue", "graph", "dry-run", "run")


class ProfileError(Exception):
    """Structured diagnostic that contains no paths, credentials or provider data."""


@dataclass
class Profile:
    config: ServiceConfig
    policy: Policy
    secrets: dict[str, str] = field(repr=False)

    @property
    def publication(self):
        return self.config.publication


def _check_root(root):
    st = root.stat()
    if not root.is_dir() or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise ProfileError("private_profile_directory_required")
    for relative in (*LAYOUT, "queue/service.sqlite", "profile-state.json", ".profile.lock"):
        if (root / relative).is_symlink():
            raise ProfileError("profile_symlink_refused")


def validate(config_path, root, *, fixture=False, allow_live=False, env=None):
    """Validate entirely locally; do not change profile files or contact providers."""
    _check_root(root)
    try:
        config = ServiceConfig.load(config_path)
    except (OSError, ValueError, ClientError):
        raise ProfileError("invalid_service_config") from None
    if (not config.kaiten or not config.bitbucket or config.bitbucket.mode != "kaiten_delivery"
            or not config.core or config.github or config.jira or config.confluence):
        raise ProfileError("standalone_kaiten_profile_required")
    if config.publication == "live" and not allow_live:
        raise ProfileError("explicit_live_flag_required")
    urls = [urlsplit(origin) for origin in (config.bitbucket.api_base, config.kaiten.base_url)]
    if bool(config.allow_loopback_http) != fixture or (
        fixture and any(u.scheme != "http" or u.hostname not in LOOPBACK for u in urls)
    ) or (
        not fixture and any(u.scheme != "https" or u.hostname in LOOPBACK for u in urls)
    ):
        raise ProfileError("fixture_scope_mismatch")
    core = config.core
    if (config.state_path, core.state_dir, config.dry_run_dir) != (
            root / "queue/service.sqlite", root / "graph", root / "dry-run"):
        raise ProfileError("profile_state_layout_mismatch")
    if core.model_qualification is not None:
        raise ProfileError("model_must_be_off")
    if core.ownership_path is not None or core.runtime_sources or core.constitution_path is not None:
        raise ProfileError("unsupported_auxiliary_sources")
    try:
        policy = Policy.model_validate(_document(core.policy_path))
    except (OSError, ValueError):
        raise ProfileError("invalid_graph_policy") from None
    if policy.model is not None:
        raise ProfileError("model_must_be_off")
    if policy.constitution is not None:
        raise ProfileError("bundled_constitution_required")
    if ((policy.installation_id, policy.environment) != (config.installation_id, config.environment)
            or not {"read_context", "maintain"}.issubset(policy.capabilities)
            or {r.id for r in policy.repositories}
            != {r.repository_id for r in config.bitbucket.repositories.values()}):
        raise ProfileError("policy_scope_mismatch")
    for repo in policy.repositories:
        mirror = Path(repo.root)
        if (repo.snapshot != "git" or not mirror.is_absolute() or not HEX_COMMIT.fullmatch(repo.revision)
                or not mirror.is_dir() or mirror.resolve().is_relative_to(root)):
            raise ProfileError("mirror_pin_required")
        try:
            git = GitReader(mirror, deadline=time.monotonic() + 15)
            if config.bitbucket.refresh_mirrors and git.dir != mirror:
                raise ProfileError("bare_mirror_required_for_refresh")
            if git.resolve(repo.revision, repo.allowed_refs) is None:
                raise ProfileError("mirror_pin_unavailable")
        except (OSError, GraphError, subprocess.SubprocessError):
            raise ProfileError("mirror_pin_unavailable") from None
    names = {config.bitbucket.auth.email_env, config.bitbucket.auth.token_env, config.kaiten.token_env}
    env = os.environ if env is None else env
    allowed_prefixes = ("IMPACTMAP_", "TEST_") if fixture else ("IMPACTMAP_",)
    if any(not name.startswith(allowed_prefixes) for name in names):
        raise ProfileError("unsupported_credential_namespace")
    if any(not env.get(name) for name in names):
        raise ProfileError("credentials_missing")
    secrets = {name: env[name] for name in names}
    try:
        # Only construct the HTTP adapters: production configuration validation without
        # provider calls or the DirectorySink's eager creation of a dry-run directory.
        build_connectors(config.model_copy(update={"publication": "live"}), env_secret=secrets.__getitem__)
    except (OSError, ValueError, ClientError):
        raise ProfileError("invalid_provider_scope") from None
    return Profile(config, policy, secrets)


def _write_json(path, value):
    """Atomic, private replacement; caller owns the profile directory and lock."""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(value, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def reserve_state(root, profile, *, fixture=False, write=True):
    cfg = profile.config
    # Never share the simulated publication ledger with live publication or a different target scope.
    scope = [cfg.installation_id, cfg.environment, cfg.bitbucket.api_base,
             cfg.bitbucket.workspace, str(cfg.bitbucket.workspace_uuid),
             {name: [str(repo.uuid), repo.repository_id] for name, repo in cfg.bitbucket.repositories.items()},
             cfg.kaiten.base_url, sorted(cfg.kaiten.board_ids), cfg.kaiten.bot_id, cfg.kaiten.bindings]
    stable = json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()
    expected = {"format": 1, "publication": cfg.publication, "fixture": fixture,
                "scope_sha256": hashlib.sha256(stable).hexdigest()}
    record = root / "profile-state.json"
    if record.exists():
        if json.loads(record.read_text()) != expected:
            raise ProfileError("profile_state_identity_mismatch")
    elif any((root / path).exists() and any((root / path).iterdir()) for path in LAYOUT):
        raise ProfileError("unmanaged_profile_state")
    elif write:
        _write_json(record, expected)


def _installed_identity(expected_commit, expected_manifest):
    if not running_in(RELEASE):
        raise ProfileError("installed_release_python_required")
    if not HEX_COMMIT.fullmatch(expected_commit) or not HEX_DIGEST.fullmatch(expected_manifest):
        raise ProfileError("invalid_release_pin")
    loaded = launch.identity(RELEASE)
    if (loaded["commit"], loaded["manifest_sha256"]) != (expected_commit, expected_manifest):
        raise ProfileError("installed_release_pin_mismatch")
    return loaded


def _start(root, plan, identity, *, fixture, port):
    import fcntl

    cfg = plan.config
    descriptor = os.open(root / ".profile.lock", os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProfileError("profile_already_running") from None
        reserve_state(root, plan, fixture=fixture)
        runtime = root / "run"
        runtime.mkdir(mode=0o700, exist_ok=True)
        manifest = json.loads((RELEASE / "manifest.json").read_text())
        core = cfg.core
        core.policy_path = runtime / "verified-policy.json"
        core.constitution_path = APP / manifest["contracts"]["constitution"]["path"]
        cfg.analysis["code_version"] = identity["release_id"]
        generated = runtime / "service.json"
        _write_json(core.policy_path, plan.policy.model_dump(mode="json"))
        _write_json(generated, cfg.model_dump(mode="json"))
        # Hold the lock across exec, up to the lifetime of the foreground service.
        os.set_inheritable(descriptor, True)
        python = str(venv_python(RELEASE / "venv"))
        cmd = [python, "-I", "-B", str(APP / "tools/agent_service/box/launch.py"),
               "--config", str(generated), "--run", str(runtime), "--port", str(port)]
        env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "AGENT_SERVICE_STATUS_TOKEN")
               if key in os.environ}
        os.execve(python, cmd, {**env, "GIT_CONFIG_NOSYSTEM": "1", **plan.secrets})
    finally:
        os.close(descriptor)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "start"))
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--profile-root", required=True, type=Path)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-manifest-sha256", required=True)
    parser.add_argument("--port", type=int, default=8092)
    parser.add_argument("--fixture", action="store_true", help="allow only synthetic HTTP loopback endpoints")
    parser.add_argument("--allow-live", action="store_true", help="required in addition to publication: live")
    args = parser.parse_args(argv)
    try:
        if not sys.platform.startswith("linux"):
            raise ProfileError("linux_profile_required")
        if not 1024 <= args.port <= 65535:
            raise ProfileError("unprivileged_port_required")
        identity = _installed_identity(args.expected_commit, args.expected_manifest_sha256)
        root = args.profile_root.resolve(strict=True)
        plan = validate(args.config, root, fixture=args.fixture, allow_live=args.allow_live)
        reserve_state(root, plan, fixture=args.fixture, write=False)
        if args.action == "start":
            if os.geteuid() == 0:
                raise ProfileError("unprivileged_service_user_required")
            _start(root, plan, identity, fixture=args.fixture, port=args.port)
        print(json.dumps({"status": "LOCAL_PREFLIGHT_PASS", "commit": identity["commit"],
                          "manifest_sha256": identity["manifest_sha256"], "publication": plan.publication,
                          "model": "OFF", "provider_checks": "NOT_RUN",
                          "fixture": args.fixture, "listen": f"127.0.0.1:{args.port}"}))
        return 0
    except ProfileError as exc:
        print(json.dumps({"status": "REFUSED", "reason": str(exc)}), file=sys.stderr)
    except ReleaseError as exc:
        print(json.dumps({"status": "REFUSED", "reason": exc.code}), file=sys.stderr)
    except (OSError, ValueError):
        print(json.dumps({"status": "REFUSED", "reason": "invalid_local_profile_state"}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
