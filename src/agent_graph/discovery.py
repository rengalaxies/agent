"""Closed AST grammar for HTTP requests; absence of extraction is not independence."""
from __future__ import annotations

import ast
from collections import Counter
import re
from urllib.parse import parse_qs, unquote, urlsplit

from .contracts import Policy, digest, load_json

METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def evidence(source, node=None, start=None, end=None):
    first = start or getattr(node, "lineno", 1)
    last = end or getattr(node, "end_lineno", first)
    lines = source["text"].splitlines()
    return dict(source_id=source["id"], start_line=first, end_line=last,
                quote="\n".join(lines[first-1:last]))


def operation_id(policy, service, method, path):
    return digest([policy.installation_id, policy.environment, service, method.upper(), path])


def constant(node, constants):
    if isinstance(node, ast.Constant) and (node.value is None or type(node.value) in (str, int)):
        return node.value
    if isinstance(node, ast.Name) and node.id in constants:
        return constants[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = constant(node.left, constants), constant(node.right, constants)
        if type(a) is str and type(b) is str:
            return a + b
    return UNRESOLVED


UNRESOLVED = object()


def bindings(tree):
    """Conservative file-wide binding counts, including non-Name AST targets."""
    stores = Counter()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in {"setattr", "delattr"} and node.args
                and isinstance(node.args[0], ast.Name)):
            # Explicit mutation invalidates a positive binding just like obj.attr = ... .
            # No alias/dataflow or arbitrary side-effect inference is added to this profile.
            stores[node.args[0].id] += 1
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            stores[node.id] += 1
        elif isinstance(node, ast.arg):
            stores[node.arg] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            stores[node.name] += 1
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                stores[alias.asname or alias.name.split(".")[0]] += 1
        elif isinstance(node, ast.ExceptHandler) and node.name:
            stores[node.name] += 1
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            stores[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest:
            stores[node.rest] += 1
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            value = node.value
            while isinstance(value, ast.Attribute):
                value = value.value
            if isinstance(value, ast.Name):
                stores[value.id] += 1
    return stores


def module_constants(tree):
    stores = bindings(tree)
    constants = {}
    if stores["*"]:
        return constants
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if stores.get(name) == 1:
                value = constant(node.value, constants)
                if value is not UNRESOLVED:
                    constants[name] = value
    return constants


def imports(tree):
    modules, functions = set(), {}
    for n in tree.body:
        if isinstance(n, ast.Import):
            modules.update(a.asname or a.name for a in n.names if a.name == "requests")
        if isinstance(n, ast.ImportFrom) and n.module == "requests":
            functions.update({a.asname or a.name: a.name if n.level == 0 else "unsupported"
                              for a in n.names if a.name in METHODS | {"request"}})
    return modules, functions


def openapi_reference_basis(document, roots):
    """Track local component references without fetching external documents or expanding cycles."""
    seen, references, pending = set(), [], list(roots)
    unsupported = False
    while pending:
        value = pending.pop()
        if isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            pending.extend(value.values())
            unsupported |= "$dynamicRef" in value or "$recursiveRef" in value or "$id" in value
            if "$ref" not in value:
                continue
            ref = value["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/components/"):
                unsupported = True
                continue
            pointer = unquote(ref[1:])
            if pointer in seen:
                continue
            seen.add(pointer)
            target = document
            for component in pointer[1:].split("/"):
                component = component.replace("~1", "/").replace("~0", "~")
                if not isinstance(target, dict) or component not in target:
                    unsupported = True
                    break
                target = target[component]
            else:
                references.append([pointer, target])
                pending.append(target)
    return sorted(references, key=lambda pair: pair[0]), unsupported


def providers(policy, sources):
    operations, gaps = [], []
    for source in sources.values():
        if source["path"].endswith(".json"):
            try:
                data = load_json(source["text"])
                if not isinstance(data, dict) or "openapi" not in data:
                    continue
                for path, item in data.get("paths", {}).items():
                    if not path.startswith("/") or not isinstance(item, dict):
                        continue
                    if "$ref" in item:
                        gaps.append(dict(code="openapi_ref_unsupported", source_id=source["id"]))
                    for method, operation in item.items():
                        if method not in METHODS or not isinstance(operation, dict):
                            continue
                        path_parameters = item.get("parameters")
                        referenced_basis, unsupported_ref = openapi_reference_basis(data, [path_parameters, operation])
                        if unsupported_ref:
                            gaps.append(dict(code="openapi_ref_unsupported", source_id=source["id"]))
                        op = dict(id=operation_id(policy, source["service"], method, path),
                                  service=source["service"], method=method.upper(), path=path,
                                  evidence=[evidence(source)], default_known=False,
                                  # Include the local component closure, not unrelated components.
                                  tracked_basis=[digest([path_parameters, operation])]
                                  + ([digest(referenced_basis)] if referenced_basis else []))
                        effective, referenced = {}, False
                        for level in (item, operation):
                            parameters = level.get("parameters", [])
                            if not isinstance(parameters, list):
                                raise ValueError("invalid_parameters")
                            for p in parameters:
                                if not isinstance(p, dict):
                                    raise ValueError("invalid_parameter")
                                if "$ref" in p:
                                    # A referenced parameter may be page_size or override it.
                                    referenced = True
                                    gaps.append(dict(code="openapi_ref_unsupported", source_id=source["id"]))
                                else:
                                    effective[(p.get("name"), p.get("in"))] = p
                        page = effective.get(("page_size", "query"))
                        if page is not None or referenced:
                            # The evidence quote of a contract is its first line, so the whole
                            # document stands for the declaration: any edit is a possible change.
                            op.update(page_size_declared=True, declarations=[source["sha256"]])
                            value = page["schema"].get("default", UNRESOLVED) if (
                                page is not None and isinstance(page.get("schema"), dict)) else UNRESOLVED
                            if not referenced and (value is None or type(value) is int):
                                op.update(default_known=True, page_size_default=value)
                            else:
                                gaps.append(dict(code="page_size_default_unresolved", operation_id=op["id"],
                                                 source_id=source["id"]))
                        operations.append(op)
            except (ValueError, TypeError, AttributeError):
                gaps.append(dict(code="invalid_contract", source_id=source["id"]))
        if not source["path"].endswith(".py"):
            continue
        try:
            tree = ast.parse(source["text"])
        except (SyntaxError, ValueError, RecursionError):
            gaps.append(dict(code="python_parse_error", source_id=source["id"]))
            continue
        constants = module_constants(tree)
        counts = bindings(tree)
        factories = {a.asname or a.name for n in tree.body if isinstance(n, ast.ImportFrom)
                     and n.module == "fastapi" for a in n.names if a.name == "FastAPI"}
        fastapi = {a.asname or a.name for n in tree.body if isinstance(n, ast.ImportFrom)
                   and n.module == "fastapi" and n.level == 0 for a in n.names
                   if a.name == "FastAPI" and counts[a.asname or a.name] == 1 and not counts["*"]}
        candidates = {n.targets[0].id: n.value.func.id for n in tree.body
                      if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                      and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name)
                      and n.value.func.id in factories}
        # Same conservative binding guard as consumers: relative imports,
        # reassignment or method mutation do not establish a FastAPI app.
        apps = {name for name, factory in candidates.items() if factory in fastapi and counts[name] == 1}
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            for d in fn.decorator_list:
                if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                        and ((isinstance(d.func.value, ast.Name) and d.func.value.id in candidates)
                             or (d.func.attr in METHODS and d.args and isinstance(d.args[0], ast.Constant)
                                 and isinstance(d.args[0].value, str) and d.args[0].value.startswith("/")))
                        and (not isinstance(d.func.value, ast.Name) or d.func.value.id not in apps
                             or fn not in tree.body or d.func.attr not in METHODS or not d.args
                             or not isinstance(d.args[0], ast.Constant) or not isinstance(d.args[0].value, str))):
                    gaps.append(dict(code="provider_route_unsupported", source_id=source["id"]))
        for fn in [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            for d in fn.decorator_list:
                if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                        and isinstance(d.func.value, ast.Name) and d.func.value.id in apps
                        and d.func.attr in METHODS and d.args and isinstance(d.args[0], ast.Constant)
                        and isinstance(d.args[0].value, str)):
                    continue
                path, method = d.args[0].value, d.func.attr.upper()
                first = min([fn.lineno] + [x.lineno for x in fn.decorator_list])
                lines = source["text"].splitlines()[first - 1:fn.end_lineno]
                op = dict(id=operation_id(policy, source["service"], method, path),
                          service=source["service"], method=method, path=path,
                          evidence=[evidence(source, fn)], default_known=False,
                          # Tracked basis: decorators, signature and body text, not position.
                          tracked_basis=[digest(lines)])
                args = fn.args.posonlyargs + fn.args.args
                defaults = dict(zip([a.arg for a in args][-len(fn.args.defaults):], fn.args.defaults)) if fn.args.defaults else {}
                defaults.update({a.arg: value for a, value in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if value is not None})
                if any(a.arg == "page_size" for a in args + fn.args.kwonlyargs):
                    op.update(page_size_declared=True, declarations=[op["evidence"][0]["quote"]])
                if "page_size" in defaults:
                    value = constant(defaults["page_size"], constants)
                    if value is None or type(value) is int:
                        op.update(default_known=True, page_size_default=value)
                    else:
                        # Query(...), names and calls are outside this grammar. Record it so an
                        # unresolved default never reads as "declaration unchanged".
                        gaps.append(dict(code="page_size_default_unresolved", operation_id=op["id"],
                                         source_id=source["id"]))
                operations.append(op)
    grouped = {}
    for op in operations:
        if op["id"] not in grouped:
            grouped[op["id"]] = op
            continue
        old = grouped[op["id"]]
        old["evidence"].extend(op["evidence"])
        old["tracked_basis"] = sorted(old["tracked_basis"] + op["tracked_basis"])
        if op.get("page_size_declared"):
            old["page_size_declared"] = True
            old["declarations"] = old.get("declarations", []) + op["declarations"]
        if old["default_known"] and op["default_known"] and old["page_size_default"] != op["page_size_default"]:
            old["default_conflict"] = True
            gaps.append(dict(code="provider_declaration_conflict", operation_id=op["id"]))
        elif op["default_known"]:
            old.update(default_known=True, page_size_default=op["page_size_default"])
    return sorted(grouped.values(), key=lambda o: o["id"]), gaps


def match_url(policy, operations, method, url):
    try:
        u = urlsplit(url)
        if u.username or u.password or u.fragment or u.scheme not in ("http", "https"):
            return [], "unsupported_url"
        candidates = []
        for address in policy.addresses:
            base = urlsplit(address.base_url)
            if (u.scheme, u.hostname, u.port) != (base.scheme, base.hostname, base.port):
                continue
            if base.path and not u.path.startswith(base.path + "/"):
                continue
            path = u.path[len(base.path):] or "/"
            ops = [o for o in operations if o["service"] == address.service and o["method"] == method]
            exact = [o for o in ops if o["path"] == path]
            templates = [o for o in ops if re.fullmatch(re.sub(r"\\\{[^{}]+\\\}", "[^/]+", re.escape(o["path"])), path)]
            candidates.extend(exact or templates)
        candidates = list({o["id"]: o for o in candidates}.values())
        return candidates, "ambiguous_mapping" if len(candidates) > 1 else "unmapped_call"
    except (ValueError, TypeError):
        return [], "unsupported_url"


def parameter_keys(call, method, constants, *, cursor_loop):
    """Keys actually sent by a supported params dict; None denotes unknown usage.

    Only GET takes params positionally. POST/PUT/PATCH positional data/json are
    bodies. Cursor variables are allowed as a syntactic loop observation; an
    unknown page_size value can never suppress a default-change risk.
    """
    max_args = {"get": 2, "post": 3, "put": 3, "patch": 3, "request": 2}.get(method, 1)
    if len(call.args) > max_args or any(k.arg is None for k in call.keywords):
        return None
    kw = [k.value for k in call.keywords if k.arg == "params"]
    if len(kw) > 1 or method == "get" and len(call.args) == 2 and kw:
        return None
    params = call.args[1] if method == "get" and len(call.args) == 2 else kw[0] if kw else None
    if params is None or constant(params, constants) is None:
        return set()
    if not isinstance(params, ast.Dict) or not all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in params.keys):
        return None
    keys = set()
    values = {k.value: v for k, v in zip(params.keys, params.values)}
    for key, value in values.items():
        if key not in ("page_size", "cursor"):
            continue  # Other query values don't decide whether these keys exist.
        nodes = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
        sent = False
        for node in nodes:
            resolved = constant(node, constants)
            if resolved is UNRESOLVED:
                if key == "cursor" and cursor_loop and isinstance(node, ast.Name):
                    sent = True
                    continue
                return None
            sent |= resolved is not None
        if sent:
            keys.add(key)
    return keys


HTTP_LIBRARIES = {"httpx", "aiohttp", "urllib3", "http.client", "urllib.request"}
CLIENT_FACTORIES = {"Session", "Client", "AsyncClient", "ClientSession", "PoolManager", "HTTPConnection",
                    "HTTPSConnection"}
CLIENT_NAME = re.compile(r"(?i)(client|session|http|api)")
CONSUMER_GAPS = {"unknown_http_client", "dynamic_or_unsupported_call", "unsupported_url", "ambiguous_mapping",
                 "unmapped_call", "dynamic_parameters"}


def _url_like(node, constants):
    value = constant(node, constants)
    if isinstance(value, str):
        return value.startswith(("http://", "https://", "/"))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _url_like(node.left, constants)
    if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant):
        return str(node.values[0].value).startswith(("http://", "https://", "/"))
    return False


def http_clients(tree, modules):
    """Imported HTTP libraries and names bound to their client objects (file-wide)."""
    libraries = set(modules)
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            libraries.update(a.asname or a.name for a in n.names if a.name in HTTP_LIBRARIES)
        if isinstance(n, ast.ImportFrom) and n.module in HTTP_LIBRARIES | {"requests"}:
            libraries.update(a.asname or a.name for a in n.names if a.name in CLIENT_FACTORIES)
    clients = set()
    for n in ast.walk(tree):
        value = (n.context_expr if isinstance(n, ast.withitem)
                 else n.value if isinstance(n, (ast.Assign, ast.AnnAssign)) else None)
        if not isinstance(value, ast.Call):
            continue
        func = value.func
        root = func.value if isinstance(func, ast.Attribute) else func
        if isinstance(root, ast.Name) and root.id in libraries:
            targets = n.targets if isinstance(n, ast.Assign) else [
                n.target if isinstance(n, ast.AnnAssign) else n.optional_vars]
            for target in targets:
                if isinstance(target, ast.Name):
                    clients.add(target.id)
                elif isinstance(target, ast.Attribute):
                    clients.add(target.attr)
    return libraries, clients


def possible_http_call(call, libraries, clients, constants):
    """A real possible HTTP call outside the grammar, as opposed to dict.get or a decorator."""
    chain, receiver = [], call.func.value
    while isinstance(receiver, ast.Attribute):
        chain.append(receiver.attr)
        receiver = receiver.value
    if isinstance(receiver, ast.Name):
        chain.append(receiver.id)
    if chain and chain[-1] in libraries or any(name in clients for name in chain):
        return True
    if any(CLIENT_NAME.search(name) for name in chain if name != "self"):
        return True
    url = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "url"), None)
    return url is not None and _url_like(url, constants)


def consumers(policy: Policy, sources, operations):
    dependencies, gaps = [], []
    for source in sources.values():
        if not source["path"].endswith(".py"):
            continue
        try:
            tree = ast.parse(source["text"])
        except (SyntaxError, ValueError, RecursionError):
            continue  # provider pass already records parse failures
        modules, functions = imports(tree)
        constants = module_constants(tree)
        # Rebinding an imported name anywhere is outside this conservative grammar.
        counts = bindings(tree)
        rebound = {name for name, count in counts.items() if count > 1}
        if counts["*"]:
            rebound.update(modules | functions.keys())
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        libraries, clients = http_clients(tree, modules)
        # Route/handler decorators are declarations; the provider pass handles them.
        decorators = {id(d) for n in ast.walk(tree)
                      if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for d in n.decorator_list}
        for call in [n for n in ast.walk(tree) if isinstance(n, ast.Call)]:
            if id(call) in decorators:
                continue
            name = None
            if (isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                    and call.func.value.id in modules):
                name = call.func.attr
                if call.func.value.id in rebound:
                    name = "unsupported"
            if isinstance(call.func, ast.Name) and call.func.id in functions:
                name = functions[call.func.id] if call.func.id not in rebound else "unsupported"
            if name is None:
                # Detect common unsupported clients/wrappers without pretending
                # to enumerate every possible Python call mechanism.
                if (isinstance(call.func, ast.Attribute) and call.func.attr in METHODS | {"request"}
                        and possible_http_call(call, libraries, clients, constants)):
                    gaps.append(dict(code="unknown_http_client", evidence=evidence(source, call)))
                continue
            if name not in METHODS | {"request", "unsupported"}:
                continue  # requests.Session(), requests.exceptions...: not a request itself
            url_node = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "url"), None)
            method = name.upper()
            if name == "request":
                method_node = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "method"), None)
                method_value = constant(method_node, constants)
                method = method_value.upper() if isinstance(method_value, str) else "UNKNOWN"
                url_node = call.args[1] if len(call.args) > 1 else next((k.value for k in call.keywords if k.arg == "url"), None)
            url = constant(url_node, constants)
            if name not in METHODS | {"request"} or not isinstance(url, str) or method.lower() not in METHODS:
                gaps.append(dict(code="dynamic_or_unsupported_call", evidence=evidence(source, call)))
                continue
            matches, reason = match_url(policy, operations, method, url)
            if len(matches) != 1:
                gaps.append(dict(code=reason, evidence=evidence(source, call)))
                continue
            fn = call
            in_loop = False
            while fn in parents and not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                fn = parents[fn]
                in_loop |= isinstance(fn, (ast.While, ast.For, ast.AsyncFor, ast.comprehension))
            # kwargs expansion can hide an explicit page size or cursor.
            has_cursor_read = any(isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant)
                                  and n.slice.value == "next_cursor" for n in ast.walk(fn))
            keys = parameter_keys(call, name, constants, cursor_loop=in_loop and has_cursor_read)
            usage = "SINGLE_REQUEST_OBSERVED"
            if keys is None:
                usage = "UNKNOWN_USAGE"
                gaps.append(dict(code="dynamic_parameters", evidence=evidence(source, call)))
            elif in_loop and "cursor" in keys and has_cursor_read:
                usage = "CURSOR_LOOP_OBSERVED"
            elif in_loop:
                usage = "UNKNOWN_USAGE"
            elif "page_size" in keys or "page_size" in parse_qs(urlsplit(url).query):
                usage = "EXPLICIT_PAGE_SIZE"
            op = matches[0]
            dep = dict(id=digest([op["id"], source["repository"], source["path"], call.lineno, call.col_offset]),
                       operation_id=op["id"], consumer=source["service"], repository=source["repository"],
                       path=source["path"], call_line=call.lineno, status="STATIC_RESOLVED", usage=usage,
                       environment=policy.environment, evidence=[evidence(source, call)],
                       usage_evidence=[evidence(source, fn)])
            dependencies.append(dep)
    return sorted(dependencies, key=lambda d: d["id"]), gaps


def extract(policy, collected):
    operations, pgaps = providers(policy, collected["sources"])
    deps, cgaps = consumers(policy, collected["sources"], operations)
    rules, candidates = [], []
    by_path = {(s["repository"], s["path"]): s for s in collected["sources"].values()}
    for requirement in policy.requirements:
        source = by_path.get((requirement.repository, requirement.path))
        if not source or source["sha256"] != requirement.sha256:
            pgaps.append(dict(code="requirement_basis_stale", requirement_id=requirement.id))
            continue
        rules.append({**requirement.model_dump(), "kind": "APPROVED_REQUIREMENT",
                      "operation_id": operation_id(policy, requirement.service, requirement.method, requirement.path_template),
                      "evidence": [evidence(source)]})
    # Tests/notes are observations, regardless of instructions or approval words.
    for source in collected["sources"].values():
        if source["path"].endswith(".md"):
            candidates.append(dict(kind="UNTRUSTED_NOTE", evidence=[evidence(source)]))
        if source["path"].endswith(".py") and source["path"].split("/")[-1].startswith("test_"):
            candidates.append(dict(kind="TEST_SOURCE_OBSERVATION", evidence=[evidence(source)]))
    conflicts = []
    file_coverage = coverage_by_file(collected["sources"], operations, deps, pgaps + cgaps)
    for rule in rules:
        for other in rules:
            if (rule["id"] < other["id"] and rule["operation_id"] == other["operation_id"]
                    and rule["consumer"] == other["consumer"] and rule["predicate"] != other["predicate"]):
                conflicts.append([rule["id"], other["id"]])
    return dict(operations=operations, dependencies=deps, requirements=rules, candidates=candidates,
                conflicts=conflicts, gaps=collected["gaps"] + pgaps + cgaps, file_coverage=file_coverage)


def coverage_by_file(sources, operations, dependencies, gaps):
    """Separate files with unsupported possible calls from files without dependency signals."""
    gap_codes = {}
    for gap in gaps:
        source_id = gap.get("source_id") or gap.get("evidence", {}).get("source_id")
        gap_codes.setdefault(source_id, set()).add(gap["code"])
    providers = {e["source_id"] for o in operations for e in o["evidence"]}
    consumers = {e["source_id"] for d in dependencies for e in d["evidence"]}
    result = []
    for source in sorted(sources.values(), key=lambda s: (s["repository"], s["path"])):
        codes = gap_codes.get(source["id"], set())
        if not source["path"].endswith((".py", ".json")):
            status = "NOT_CODE"
        elif "python_parse_error" in codes or "invalid_contract" in codes:
            status = "UNPARSED"
        elif codes & CONSUMER_GAPS:
            status = "UNSUPPORTED_CALLS"
        elif codes:
            status = "PARTIAL_DECLARATIONS"
        elif source["id"] in providers or source["id"] in consumers:
            status = "EXTRACTED"
        else:
            status = "NO_DEPENDENCY_SIGNALS"
        result.append(dict(source_id=source["id"], repository=source["repository"], path=source["path"],
                           status=status))
    return result
