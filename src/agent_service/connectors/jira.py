"""Jira Cloud issues (REST API v3) with an admin-registered webhook.

Webhooks: the admin webhook secret gives ``X-Hub-Signature: sha256=<hex>``
over the raw body; ``X-Atlassian-Webhook-Identifier`` is stable across
retries and is the delivery id. Comment events never start work, and the
resource version is a digest of the configured semantic fields only, so the
``updated`` timestamp that our own comment bumps cannot open a generation.

The base URL is either ``https://<site>.atlassian.net`` (basic auth with an
API token of a dedicated account) or ``https://api.atlassian.com/ex/jira/<cloudId>``
(OAuth/scoped token); paths are identical.
"""

from __future__ import annotations

import base64
import json
import re

from ..envelope import EventEnvelope, digest
from ..http import ClientError, HttpClient, NotFound, ProviderResponseError, segment
from .base import (MAX_WEBHOOK_BYTES, Comment, Prepared, ResourceNotAllowed, Snapshot, WebhookRejected,
                   parse_marker, verify_hmac_sha256)

PROJECT_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,9}$")
RESOURCE_RE = re.compile(r"^jira:([1-9][0-9]{0,15})$")
ISSUE_EVENTS = {"jira:issue_created", "jira:issue_updated", "jira:issue_deleted"}
DEFAULT_FIELDS = ("summary", "description", "issuetype", "labels", "components")
MAX_TEXT = 20000


def resource_id(issue_id) -> str:
    return f"jira:{int(issue_id)}"


class BasicAuth:
    def __init__(self, email: str, api_token: str):
        self.value = "Basic " + base64.b64encode(f"{email}:{api_token}".encode()).decode()

    def __call__(self) -> str:
        return self.value


class BearerAuth:
    def __init__(self, token: str):
        self.token = token

    def __call__(self) -> str:
        return f"Bearer {self.token}"


def adf_text(node) -> str:
    """Plain text of an Atlassian Document Format tree (or a legacy string)."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_text(n) for n in node)
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return str(node.get("text") or "")
    inner = adf_text(node.get("content") or [])
    return inner + ("\n" if node.get("type") in {"paragraph", "heading", "listItem", "codeBlock"} else "")


def semantic_fields(fields: dict, names, *, truncate: bool = True) -> dict:
    out = {}
    limit = MAX_TEXT if truncate else None
    for name in names:
        value = fields.get(name)
        if name == "description":
            out[name] = adf_text(value).strip()[:limit]
        elif name == "issuetype":
            out[name] = str((value or {}).get("name") or "")
        elif name == "components":
            out[name] = sorted(str(c.get("name") or "") for c in value or [] if isinstance(c, dict))
        elif name == "labels":
            out[name] = sorted(str(v) for v in value or [])
        else:
            out[name] = adf_text(value).strip()[:limit] if value is not None else ""
    return out


def issue_version(fields: dict, names) -> str:
    return "jira:" + digest(semantic_fields(fields, names, truncate=False))[:32]


class JiraConnector:
    provider = "jira"
    strict_create_readback = True

    def __init__(self, client: HttpClient, auth, *, project_keys: list[str], bot_account_id: str,
                 webhook_secret: bytes, clock, fields=DEFAULT_FIELDS, comment_format="full"):
        if comment_format not in {"full", "summary_ru"}:
            raise ValueError("invalid_jira_comment_format")
        self.comment_format = comment_format
        for key in project_keys:
            if not PROJECT_RE.match(key):
                raise ValueError("invalid_project_key")
        self.client, self.auth, self.clock = client, auth, clock
        self.project_keys = sorted(set(project_keys))
        self.bot_account_id = bot_account_id
        self.webhook_secret = webhook_secret
        self.fields = tuple(fields)

    def _call(self, method, path, **kwargs):
        return self.client.request(method, path, headers={"Authorization": self.auth()}, **kwargs)

    def _issue_id(self, rid: str) -> str:
        match = RESOURCE_RE.match(rid)
        if not match:
            raise ResourceNotAllowed("invalid_resource_id")
        return match.group(1)

    # -- webhooks ---------------------------------------------------------

    def parse_webhook(self, headers: dict[str, str], body: bytes) -> EventEnvelope:
        if len(body) > MAX_WEBHOOK_BYTES:
            raise WebhookRejected(413, "payload_too_large")
        verify_hmac_sha256(self.webhook_secret, body, headers.get("x-hub-signature"))
        delivery = headers.get("x-atlassian-webhook-identifier", "")
        if not delivery or len(delivery) > 200:
            raise WebhookRejected(400, "delivery_headers_missing")
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise WebhookRejected(400, "payload_not_json") from None
        if not isinstance(payload, dict):
            raise WebhookRejected(400, "payload_invalid_shape")
        for name in ("issue", "changelog"):
            if name in payload and not isinstance(payload[name], dict):
                raise WebhookRejected(400, "payload_invalid_shape")
        fields = payload.get("issue", {}).get("fields", {})
        if not isinstance(fields, dict) or not isinstance(fields.get("project", {}), dict):
            raise WebhookRejected(400, "payload_invalid_shape")
        event = str(payload.get("webhookEvent") or "")[:100] or "unknown"
        issue = payload.get("issue") or {}
        issue_id = str(issue.get("id") or "")
        project = str(((issue.get("fields") or {}).get("project") or {}).get("key") or "")
        common = dict(provider="jira", event_id=delivery, event_kind=event, payload_digest=digest(body),
                      received_at=self.clock(), source=project or "-")
        if not issue_id.isdigit():
            return EventEnvelope(resource_id=f"jira:{event}", ignored_reason="event_not_relevant", **common)
        rid = resource_id(issue_id)
        if event not in ISSUE_EVENTS:
            # comment_created/updated (ours or anyone's) never trigger analysis.
            return EventEnvelope(resource_id=rid, ignored_reason="event_not_relevant", **common)
        if project and project not in self.project_keys:
            return EventEnvelope(resource_id=rid, ignored_reason="project_not_configured", **common)
        if event == "jira:issue_updated":
            items = (payload.get("changelog") or {}).get("items") or []
            changed = {str(i.get("fieldId") or i.get("field") or "").lower() for i in items if isinstance(i, dict)}
            if not changed & {f.lower() for f in self.fields} and payload.get("issue_event_type_name") in {
                    "issue_commented", "issue_comment_edited", "issue_comment_deleted", "issue_worklogged"}:
                return EventEnvelope(resource_id=rid, ignored_reason="non_semantic_change", **common)
        # Webhook descriptions are not in the REST v3 format, so no version hint.
        return EventEnvelope(resource_id=rid, **common)

    # -- reads ------------------------------------------------------------

    def _snapshot(self, issue: dict) -> Snapshot:
        fields = issue.get("fields") or {}
        project = str((fields.get("project") or {}).get("key") or "")
        if project not in self.project_keys:
            raise ResourceNotAllowed("project_not_configured")
        version = issue_version(fields, self.fields)
        data = {"project": project, "key": str(issue["key"])[:40], "issue_id": str(issue["id"]),
                "revision": version, "updated_at": str(fields.get("updated") or "")[:40],
                "fields": semantic_fields(fields, self.fields),
                "fields_truncated": any(isinstance(v, str) and len(v) > MAX_TEXT
                                        for v in semantic_fields(fields, self.fields, truncate=False).values())}
        return Snapshot(resource_id(issue["id"]), "jira", version, data)

    def resolve_key(self, key: str) -> Snapshot:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", key) or key.rsplit("-", 1)[0] not in self.project_keys:
            raise ResourceNotAllowed("project_not_configured")
        issue = self._call("GET", f"/rest/api/3/issue/{segment(key)}",
                           query={"fields": ",".join(self.fields + ("project", "updated"))}).json()
        return self._snapshot(issue)

    def fetch(self, rid: str) -> Snapshot:
        issue_id = self._issue_id(rid)
        try:
            issue = self._call("GET", f"/rest/api/3/issue/{segment(issue_id)}",
                               query={"fields": ",".join(self.fields + ("project", "updated"))}).json()
        except NotFound:
            # Deleted, moved out of reach or permission removed: stop working on it.
            return Snapshot(rid, "jira", "missing", {}, closed=True)
        return self._snapshot(issue)

    def prepare(self, snapshot: Snapshot) -> Prepared:
        gaps = ["jira_fields_truncated"] if snapshot.data.get("fields_truncated") else []
        return Prepared(dict(snapshot.data), {}, {}, gaps)

    def reconcile_candidates(self, since: float | None) -> list[tuple[str, str]]:
        """List all issues for bootstrap/recovery, then changes since the checkpoint."""
        jql = f"project in ({','.join(self.project_keys)})"
        if since is not None:
            # Relative JQL avoids the account time zone of absolute dates.
            minutes = max(int((self.clock() - since) / 60) + 10, 10)
            jql += f" AND updated >= -{minutes}m"
        jql += " ORDER BY updated ASC"
        candidates, resume = self._listing_batch(jql, None)
        if resume is not None:
            raise ClientError("reconcile_listing_incomplete")
        return candidates

    def reconcile_batch(self, continuation):
        """One bounded portion of the scoped periodic scan.

        A fixed sort and query let a resumed cursor keep the same search scope.
        The strict bootstrap API above remains all-or-fail.
        """
        jql = f"project in ({','.join(self.project_keys)}) ORDER BY updated ASC, key ASC"
        return self._listing_batch(jql, continuation)

    def _listing_batch(self, jql, continuation):
        scope = digest([jql, self.fields, self.client.base_url])
        token, seen_tokens = None, set()
        if continuation and continuation.get("scope") == scope:
            token = continuation["token"]
            seen_tokens = set(continuation["seen"])
        out, seen_issues = [], set()
        for _ in range(20):
            query = {"jql": jql, "maxResults": 100, "fields": ",".join(self.fields + ("project", "updated"))}
            if token:
                query["nextPageToken"] = token
            try:
                page = self._call("GET", "/rest/api/3/search/jql", query=query).json()
            except ProviderResponseError:
                raise ClientError("reconcile_listing_invalid") from None
            if not isinstance(page, dict) or not isinstance(page.get("issues"), list) \
                    or len(page["issues"]) > 100 or type(page.get("isLast")) is not bool:
                raise ClientError("reconcile_listing_invalid")
            next_token = page.get("nextPageToken")
            if page["isLast"]:
                if next_token not in (None, ""):
                    raise ClientError("reconcile_listing_incomplete")
            elif (not isinstance(next_token, str) or not next_token or len(next_token) > 4096
                  or digest(next_token) in seen_tokens or len(seen_tokens) >= 2000):
                raise ClientError("reconcile_listing_incomplete")
            for issue in page["issues"]:
                fields = issue.get("fields") if isinstance(issue, dict) else None
                project = fields.get("project") if isinstance(fields, dict) else None
                if not isinstance(project, dict) or not isinstance(project.get("key"), str) \
                        or not PROJECT_RE.fullmatch(project["key"]) \
                        or not RESOURCE_RE.fullmatch(f"jira:{issue.get('id', '')}") \
                        or not isinstance(issue.get("key"), str) or not issue["key"]:
                    # A missing requested project is not proof of an out-of-scope
                    # issue. Skipping it would certify a truncated listing.
                    raise ClientError("reconcile_listing_invalid")
                try:
                    snap = self._snapshot(issue)
                except ResourceNotAllowed:
                    continue
                except (KeyError, TypeError, ValueError, AttributeError):
                    raise ClientError("reconcile_listing_invalid") from None
                if snap.resource_id in seen_issues:
                    raise ClientError("reconcile_listing_incomplete")
                seen_issues.add(snap.resource_id)
                out.append((snap.resource_id, snap.version))
            if page["isLast"]:
                return out, None
            token = next_token
            seen_tokens.add(digest(token))
        return out, {"scope": scope, "token": token, "seen": sorted(seen_tokens)}

    def complete_listing(self) -> bool:
        return False  # time-windowed search: absence does not mean deleted

    # -- comments ---------------------------------------------------------

    def _comment(self, item: dict) -> Comment:
        if not isinstance(item, dict) or "body" not in item:
            raise ProviderResponseError("invalid_comment")
        native = item.get("id")
        if not (type(native) is int or isinstance(native, str)) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(native)):
            raise ProviderResponseError("invalid_comment_id")
        if not isinstance(item.get("author"), dict) or not isinstance(item["author"].get("accountId"), str):
            raise ProviderResponseError("invalid_comment_author")
        marker, body_digest, generation = parse_marker(adf_text(item["body"]))
        return Comment(str(item["id"]), str((item.get("author") or {}).get("accountId") or ""), marker,
                       body_digest, generation)

    def list_comments(self, rid: str) -> list[Comment]:
        issue_id = self._issue_id(rid)
        out, start, total, ids = [], 0, None, set()
        for _ in range(10):
            page = self._call("GET", f"/rest/api/3/issue/{segment(issue_id)}/comment",
                              query={"startAt": start, "maxResults": 100, "orderBy": "created"}).json()
            if (not isinstance(page, dict) or not isinstance(page.get("comments"), list)
                    or type(page.get("total")) is not int or page["total"] < start
                    or type(page.get("startAt")) is not int or page["startAt"] != start
                    or len(page["comments"]) > 100 or start + len(page["comments"]) > page["total"]
                    or (total is not None and total != page["total"])):
                raise ProviderResponseError("invalid_comment_listing")
            items = page["comments"]
            total = page["total"]
            for item in items:
                comment = self._comment(item)
                if comment.comment_id in ids:
                    raise ProviderResponseError("duplicate_comment_page_id")
                ids.add(comment.comment_id)
                out.append(comment)
            start += len(items)
            if start >= page["total"]:
                break
            if not items:
                raise ClientError("comment_listing_incomplete")
        else:
            raise ClientError("comment_listing_incomplete")
        return out

    def _read_comment(self, rid: str, comment_id: str):
        issue_id = self._issue_id(rid)
        try:
            item = self._call("GET", f"/rest/api/3/issue/{segment(issue_id)}/comment/"
                                    f"{segment(comment_id)}").json()
        except NotFound:
            return None
        comment = self._comment(item)
        if comment.comment_id != comment_id:
            raise ProviderResponseError("comment_readback_id_mismatch")
        return comment, item["body"]

    def get_comment(self, rid: str, comment_id: str) -> Comment | None:
        result = self._read_comment(rid, comment_id)
        return result[0] if result else None

    def comment_matches(self, rid, comment_id, doc, marker):
        result = self._read_comment(rid, comment_id)
        if not result:
            return False
        comment, body = result
        expected = to_adf(doc, marker, comment_format=self.comment_format)
        return comment.author == self.bot_identity and adf_text(body) == adf_text(expected)

    def _send_comment(self, method, path, doc, marker, **kwargs):
        try:
            return self._call(method, path, **kwargs,
                              json_body={"body": to_adf(doc, marker, comment_format=self.comment_format)})
        except ClientError as exc:
            if exc.status is not None and 200 <= exc.status < 300:
                raise ProviderResponseError("unreadable_comment_write", status=exc.status) from None
            raise

    def create_comment(self, rid: str, doc: dict, marker: str) -> str:
        issue_id = self._issue_id(rid)
        return self._send_comment("POST", f"/rest/api/3/issue/{segment(issue_id)}/comment", doc, marker).required_id()

    def update_comment(self, rid: str, comment_id: str, doc: dict, marker: str) -> None:
        issue_id = self._issue_id(rid)
        # Edits of the service comment are not news for watchers.
        self._send_comment("PUT", f"/rest/api/3/issue/{segment(issue_id)}/comment/{segment(comment_id)}",
                           doc, marker, query={"notifyUsers": "false"})

    @property
    def bot_identity(self) -> str:
        return self.bot_account_id


def _text(value: str) -> dict:
    return {"type": "text", "text": " ".join(str(value).split()) or " "}


def to_adf(doc: dict, marker: str, *, comment_format: str = "summary_ru") -> dict:
    """ADF text nodes are plain text: analysis output cannot add mentions or links."""
    if comment_format == "summary_ru":
        doc = doc.get("jira_summary", doc)
    content = [{"type": "heading", "attrs": {"level": 3}, "content": [_text(doc["title"])]},
               {"type": "paragraph", "content": [_text(doc["status_line"])]}]
    for section in doc["sections"]:
        content.append({"type": "paragraph", "content": [{**_text(section["title"]),
                                                          "marks": [{"type": "strong"}]}]})
        content.append({"type": "bulletList", "content": [
            {"type": "listItem", "content": [{"type": "paragraph", "content": [_text(item)]}]}
            for item in section["items"] or ["нет данных"]]})
    content.append({"type": "paragraph", "content": [{**_text(marker), "marks": [{"type": "code"}]}]})
    return {"type": "doc", "version": 1, "content": content}

