"""The real analysis: the batch 2A core and the batch 3 graph behind the service's Analyzer protocol.

PR: base context at the PR base commit, ``Graph.analyze_change`` at the pinned
head map, ``agent_graph.results.change_result``, plus the runtime-only consumers
of each changed operation from the graph (``runtime_impact``). Jira before any diff: the
persistent graph is synced at the pinned default branches, the operations the
task names are found in the graph (``intent``), and the result is assembled
from ``GraphQuery.impact()`` (``jira_impact``). Owners always come from the
graph (``GraphQuery.owner``), never from a guess.

The persistent graph holds main-line memory only: Jira events, PR events and
the periodic reconciliation sync it at the default-branch tips, never at an
unmerged PR head.

The model part runs only through ``agent_graph.executor.run_investigation`` and
only when ``qualification.check`` verified a batch 2B report against the loaded
code. A configured model that fails the check is never called; its USEFUL
results become PARTIAL ``model_unavailable`` with the check's reason code.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading
import time

from agent_graph.contracts import GraphError, Policy
from agent_graph.output_contracts import AnalysisResult, ContractError, dump_document, entity_id, parse_document

from .analysis import AnalysisUnavailable, jira_text_fields
from .envelope import digest
from .intent import Intent, match_intent
from .jira_impact import jira_result
from agent_graph.model_result import append_model_hypotheses
from .qualification import check
from .runtime_impact import add_runtime_candidates

OWNERSHIP_SOURCES = ("installation_mapping", "codeowners", "service_catalog")


class GraphOperations:
    """Operations visible to the grant-scoped graph query, in the shape ``intent`` expects."""

    def __init__(self, query):
        self.query = query

    def operations(self) -> list[dict]:
        result = {}
        for service in self.query.summary()["services"]:
            for hit in self.query.find(service, kind="operation", limit=100):
                entity = hit["entity"]
                if entity["service"] == service:
                    result[hit["id"]] = {"id": hit["id"], "service": service, "method": entity["method"],
                                         "path": entity["route"]}
        return sorted(result.values(), key=lambda o: o["id"])


def jira_dependency_digest(intent, impacts, requirements):
    """Inputs to Jira's preliminary graph answer, without volatile sampling/scan data."""
    pertinent_rules = set()
    targets = {}
    for impact in impacts:
        operation = impact["target"]["id"]
        pertinent_rules.update((operation, p["consumer"]) for p in impact["paths"] if p["depth"] == 1)
        relationships = {}
        for rid, view in impact["relationships"].items():
            bases = []
            for b in view["bases"]:
                if b["origin"] == "code":
                    # Fragment-based stable id changes when the call changes, not on a new Git pin.
                    value = [b["id"], b.get("callsite"), b.get("usage")]
                elif b["origin"] == "runtime":
                    # Individual observation windows and their ids churn even with unchanged topology.
                    value = [b["source"], b.get("semantic_level"), b.get("method"), b.get("route")]
                else:
                    continue
                bases.append(digest([b["origin"], b["freshness"]["status"], b["freshness"]["reasons"], value]))
            relationships[rid] = [view["status"], view["conflicts"], sorted(set(bases))]
        owners = {a["service"]["service"]: [a["owner"]["status"], a["owner"].get("source"),
                                           sorted(t["team"] for t in a["owner"]["teams"])]
                  for a in impact["affected"]}
        targets[operation] = dict(paths=impact["paths"], relationships=relationships, owners=owners,
                                  unknowns=impact["unknowns"], truncated=impact["truncated"])
    selected = sorted((r["operation_id"], r["consumer"], r["id"], r["predicate"]) for r in requirements
                      if (r["operation_id"], r["consumer"]) in pertinent_rules)
    return digest(["jira_dependencies_v1", intent.reason, intent.confidence, sorted(intent.services),
                   targets, selected])


def github_pr_scope(result, snapshot):
    """Only published deltas with an exact, pinned GitHub base/head receipt."""
    repository = snapshot.get("repository_id")
    if snapshot.get("provider") != "github" or not repository or not result.get("deltas"):
        return []
    try:
        parsed = parse_document(result)
    except ContractError:
        return []
    if not isinstance(parsed, AnalysisResult) or parsed.trigger_kind != "pr":
        return []
    if any(row.mode != "GIT_COMMIT" or not row.tree for row in parsed.snapshots):
        return []
    pins = {(row.role, row.commit) for row in parsed.snapshots if row.repository == repository}
    if not {("base", snapshot.get("base_sha")), ("head", snapshot.get("head_sha"))} <= pins:
        return []
    return sorted({entity_id(delta.operation.model_dump(mode="json")) for delta in parsed.deltas})


def github_pr_dependency_digest(query, result, operations, requirements, impact_cache):
    impacts = []
    for operation in operations:
        if operation not in impact_cache:
            try:
                impact_cache[operation] = query.impact(operation, depth=1, limit=50)
            except GraphError as exc:
                if exc.code != "not_found":
                    raise
                impact_cache[operation] = None  # relevant if a scoped operation later becomes visible
        if impact_cache[operation] is not None:
            impacts.append(impact_cache[operation])
    owners = {}
    for finding in result["findings"]:
        consumer = finding["consumer"]["service"]
        if consumer not in owners:
            owner = query.owner(consumer)
            owners[consumer] = [owner["status"], owner.get("source"), sorted(t["team"] for t in owner["teams"])]
    projection = jira_dependency_digest(Intent(operations, "pr_dependencies", "explicit"), impacts, requirements)
    return digest(["github_pr_dependencies_v1", operations, projection, owners])


class CoreAnalyzer:
    def __init__(self, policy: dict, state_dir: Path, *, ownership_path: str | None = None, runtime_sources=(),
                 code_version: str, constitution_path: str | None = None, model=None,
                 model_qualification: dict | None = None, runtime_window_seconds: int = 3600):
        from agent_graph.constitution import load
        from agent_graph.runtime_observations import AccessLogSource

        self.policy = Policy.model_validate(policy)
        self.state_dir = Path(state_dir)
        self.ownership_path = ownership_path
        self.runtime_sources = [s if isinstance(s, AccessLogSource) else AccessLogSource.model_validate(s)
                                for s in runtime_sources]
        self.runtime_window_seconds = runtime_window_seconds
        self.code_version = code_version
        self.constitution_path = constitution_path or self.policy.constitution
        self.model = model
        self._local = threading.local()  # the core store holds one SQLite connection per thread
        _, self.constitution_version = load(self.constitution_path)
        self.qualification = check(model_qualification, self.policy, self.constitution_path)

    # -- per-thread core objects -----------------------------------------

    def _parts(self):
        parts = getattr(self._local, "parts", None)
        if parts is None:
            from agent_graph.engine import Graph
            from agent_graph.graph_store import GraphStore
            from agent_graph.graph_store_sync import GraphMaintainer
            from agent_graph.store import Store

            store = Store(self.state_dir)
            graph = Graph(self.policy, store)
            gs = GraphStore(store)
            maintainer = GraphMaintainer(graph, gs, runtime_sources=self.runtime_sources,
                                         ownership_path=self.ownership_path,
                                         runtime_window_seconds=self.runtime_window_seconds)
            parts = self._local.parts = (graph, gs, maintainer)
        return parts

    @property
    def graph(self):
        return self._parts()[0]

    def query(self):
        from agent_graph.graph_query import GraphQuery

        _, gs, _ = self._parts()
        return GraphQuery.for_policy(gs, self.policy, runtime_sources=[s.id for s in self.runtime_sources],
                                     ownership_sources=OWNERSHIP_SOURCES)

    def close(self):
        parts = getattr(self._local, "parts", None)
        if parts is not None:
            parts[0].store.close()
            self._local.parts = None

    # -- service hooks ---------------------------------------------------

    def request_settings(self) -> dict:
        """Fields of AnalysisRequest that belong to the analysis configuration."""
        return {"view_id": self.policy.view_id(), "graph_version": f"graph-{self.query().version}",
                "constitution_version": self.constitution_version,
                "repositories": sorted(r.id for r in self.policy.repositories),
                "runtime_sources": sorted(s.id for s in self.runtime_sources),
                "model_configuration_id": self.policy.model.configuration_id
                if self.qualification.ok else None}

    def analysis_basis(self) -> str:
        """Everything a result depends on besides the resource and the graph data.

        graph_version is left out: every push to a default branch moves it, and
        re-analysing all open resources on each push would be churn, not freshness.
        """
        from agent_graph import PROFILE

        settings = {k: v for k, v in self.request_settings().items() if k != "graph_version"}
        return digest({**settings, "profile": PROFILE})

    def model_status(self):
        """For doctor and notices: whether the model path is on, and why not."""
        return self.qualification

    def reconcile_graph(self, revisions: dict) -> list[dict]:
        """Periodic re-read of code (at the default branches), runtime windows and ownership."""
        _, _, maintainer = self._parts()
        self._local.reconciled_context = None
        results = maintainer.reconcile(revisions, now=datetime.now(timezone.utc))
        self._local.reconciled_context = next((r["context_id"] for r in results if r.get("source") == "code"
                                              and r.get("status") == "OK"), None)
        return [{k: r[k] for k in ("source", "version", "status", "error") if k in r} for r in results]

    def published_jira_dependency_bases(self, candidates):
        """Re-evaluate the current scoped graph inputs, not the old published prose."""
        context_id = getattr(self._local, "reconciled_context", None)
        if not context_id or not candidates:
            return {}
        context = self.graph.context(context_id)
        query = self.query()
        operations = GraphOperations(query).operations()
        impact_cache = {}
        result = {}
        for candidate in candidates:
            texts = list(jira_text_fields(candidate["snapshot"]["fields"]).values())
            intent = match_intent(operations, texts)
            for op in intent.operation_ids:
                if op not in impact_cache:
                    impact_cache[op] = query.impact(op, depth=2, limit=50)
            result[candidate["resource_id"]] = jira_dependency_digest(
                intent, [impact_cache[op] for op in intent.operation_ids], context["graph"]["requirements"])
        return result

    def published_github_dependency_bases(self, candidates):
        context_id = getattr(self._local, "reconciled_context", None)
        if not context_id or not candidates:
            return {}
        context = self.graph.context(context_id)
        query = self.query()
        impact_cache = {}
        compared = {}
        for candidate in candidates:
            result = candidate["result"]
            operations = github_pr_scope(result, candidate["snapshot"])
            if operations:
                compared[candidate["resource_id"]] = github_pr_dependency_digest(
                    query, result, operations, context["graph"]["requirements"], impact_cache)
        return compared

    def analyzed_github_dependency_basis(self, request_id):
        receipt = getattr(self._local, "github_basis", None)
        return receipt[1] if receipt is not None and receipt[0] == request_id else None

    def analyzed_jira_dependency_basis(self, request_id):
        """Private receipt for the exact graph used by this successful Jira analysis."""
        receipt = getattr(self._local, "jira_basis", None)
        return receipt[1] if receipt is not None and receipt[0] == request_id else None

    def graph_html(self) -> str:
        """Rendered on its own short-lived connection: it is called from the web server's thread pool."""
        from agent_graph.graph_query import GraphQuery
        from agent_graph.graph_store import GraphStore
        from agent_graph.graph_view import render_html
        from agent_graph.store import Store

        store = Store(self.state_dir)
        try:
            query = GraphQuery.for_policy(GraphStore(store), self.policy,
                                          runtime_sources=[s.id for s in self.runtime_sources],
                                          ownership_sources=OWNERSHIP_SOURCES)
            return render_html(query, environments=[self.policy.environment])
        finally:
            store.close()

    # -- analysis --------------------------------------------------------

    def _ownership(self, query) -> dict | None:
        """Graph owners in the mapping shape ``change_result`` reads."""
        services, source, version = {}, None, None
        for service in query.summary()["services"]:
            owner = query.owner(service)
            if owner["status"] != "UNKNOWN":
                services[service] = [t["team"] for t in owner["teams"]]
                source, version = owner["source"], owner["source_version"]
        return {"source": source, "version": version, "services": services} if services else None

    def _investigate(self, context_id, cancelled, deadline_epoch):
        if not self.qualification.ok:
            return None
        from agent_graph.executor import run_investigation

        cancel = threading.Event()
        watcher = threading.Thread(target=_watch, args=(cancel, cancelled), daemon=True)
        watcher.start()
        graph, gs, _ = self._parts()
        try:
            # graph_* tools read the persistent graph within the same grants as the service query;
            # graph ids are not evidence receipts, so anything built on them stays a candidate.
            return run_investigation(graph, context_id, model=self.model, cancel=cancel,
                                     deadline_epoch=deadline_epoch, constitution_path=self.constitution_path,
                                     graph_store=gs, runtime_sources=[s.id for s in self.runtime_sources],
                                     ownership_sources=OWNERSHIP_SOURCES)
        except GraphError:
            return None  # model failures leave the static result; the report keeps its own diagnostics
        finally:
            cancel.set()

    def analyze(self, request: dict, *, attachments: dict, cancelled) -> dict:
        from agent_graph.results import change_result, failed_result

        self._local.jira_basis = None
        self._local.github_basis = None
        req = parse_document(request)
        meta = dict(code_version=self.code_version, constitution_version=self.constitution_version,
                    correlation_id=req.request_id)
        started, clock = _now(), time.monotonic()
        deadline_epoch = _epoch(req.deadline)
        revisions = dict(req.repository_revisions)
        graph, _, maintainer = self._parts()
        try:
            if req.pr is not None:
                mainline = attachments.get("mainline_revisions")
                synced = maintainer.on_code_event(mainline, trigger="pr_event") if mainline else None
                base = graph.prepare_context(revisions={**revisions, req.pr.repository: req.pr.base_sha})
                if cancelled():
                    return dump_document(failed_result(req, "newer_head", superseded_by="newer-generation", **meta))
                analysis = graph.analyze_change(base["id"], revisions=revisions)
                investigation = self._investigate(analysis["context_used_id"], cancelled, deadline_epoch)
                query = self.query()
                result = change_result(graph, req, analysis, ownership=self._ownership(query),
                                       investigation=investigation, started_at=started, finished_at=_now(),
                                       seconds={"analysis": time.monotonic() - clock}, **meta)
                result = parse_document(add_runtime_candidates(dump_document(result), query))
                if req.pr.provider == "github" and synced and synced["status"] == "OK" and all(
                    mainline.get(repo) == sha for repo, sha in revisions.items() if repo != req.pr.repository
                ) and result.status not in ("FAILED", "SUPERSEDED"):
                    document = dump_document(result)
                    pins = {r["repository"]: r["commit"] for r in document["snapshots"]
                            if r["role"] == "consumer" and r["mode"] == "GIT_COMMIT" and r["tree"]}
                    scope = github_pr_scope(document, dict(
                        provider="github", repository_id=req.pr.repository,
                        base_sha=req.pr.base_sha, head_sha=req.pr.head_sha))
                    if scope and pins == {repo: sha for repo, sha in revisions.items() if repo != req.pr.repository}:
                        try:
                            context = graph.context(synced["context_id"])
                            basis = github_pr_dependency_digest(query, document, scope, context["graph"]["requirements"], {})
                        except GraphError:
                            # Optional refresh metadata cannot invalidate an already proven PR result.
                            pass
                        else:
                            self._local.github_basis = (req.request_id, basis)
            else:
                synced = maintainer.on_code_event(revisions, trigger="jira_event")
                context = graph.context(synced["context_id"])
                if cancelled():
                    return dump_document(failed_result(req, "newer_resource_version",
                                                       superseded_by="newer-generation", **meta))
                query = self.query()
                texts = list(req.jira.text_fields.values())
                intent = match_intent(GraphOperations(query).operations(), texts)
                impacts = [query.impact(op, depth=2, limit=50) for op in intent.operation_ids]
                investigation = self._investigate(context["id"], cancelled, deadline_epoch)
                result = jira_result(req, query, impacts, context=context, intent=intent,
                                     investigation=investigation,
                                     code_version=self.code_version, constitution_version=self.constitution_version,
                                     started_at=started, seconds=time.monotonic() - clock)
                result = parse_document(append_model_hypotheses(dump_document(result), graph, context, investigation))
                if result.status not in ("FAILED", "SUPERSEDED"):
                    self._local.jira_basis = (req.request_id, jira_dependency_digest(
                        intent, impacts, context["graph"]["requirements"]))
        except GraphError as exc:
            if str(exc) in ("sources_changed_during_scan", "busy"):
                raise AnalysisUnavailable("source_unavailable") from None
            return dump_document(failed_result(req, "source_unavailable" if "commit" in str(exc)
                                               or "source" in str(exc) else "internal_error", **meta))
        return self._without_model(dump_document(result))

    def _without_model(self, document: dict) -> dict:
        """A configured model that failed its 2B check: the static result, explicitly marked partial."""
        if self.policy.model is None or self.qualification.ok or document["status"] in ("FAILED", "SUPERSEDED"):
            return document
        document["unknowns"] = document["unknowns"] + [
            {"code": "model_hypothesis_unverified", "subject": "qualification:" + self.qualification.reason_code}]
        if document["status"] == "USEFUL":
            document.update(status="PARTIAL", reason_code="model_unavailable")
        return dump_document(parse_document(document))


def _watch(cancel: threading.Event, cancelled):
    while not cancel.wait(0.2):
        if cancelled():
            cancel.set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _epoch(timestamp: str) -> float:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
