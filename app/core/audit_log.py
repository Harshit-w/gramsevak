"""Retain the latest administrator changes without recording secret values."""

from dataclasses import dataclass, field
from datetime import timezone
from uuid import uuid4
import logging

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from app.core.models import AdminAuditEvent


logger = logging.getLogger(__name__)
AUDIT_RETENTION_LIMIT = 20
_ACTIONS = {
    "admin_create_user": ("user.create", "user", "user_id"),
    "admin_update_user": ("user.update", "user", "user_id"),
    "admin_update_user_status": ("user.status", "user", "user_id"),
    "admin_delete_user": ("user.delete", "user", "user_id"),
    "admin_upload_document": ("document.publish", "document", "doc_id"),
    "admin_delete_document": ("document.delete", "document", "doc_id"),
}
_FIELDS = frozenset({"username", "email", "credentials", "is_admin", "is_active"})
_CHANGE_ACTIONS = frozenset(action for action, _, _ in _ACTIONS.values()) | {"admin.provision"}
_UPDATE_ACTIONS = frozenset({"user.update", "user.status", "admin.provision"})


@dataclass
class AuditContext:
    action: str
    resource_type: str
    resource_id: int | None = None
    event_id: str = field(default_factory=lambda: uuid4().hex)
    staged: bool = False
    evaluated: bool = False


def _resource_id(value):
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and 0 < value <= 2**63 - 1 else None


def _safe_changes(changes):
    """Accept only known field names and privilege/status booleans, never values."""
    source = changes or {}
    result = {}
    fields = source.get("fields", [])
    result["fields"] = sorted({name for name in fields if name in _FIELDS})
    for name in ("is_admin", "is_active"):
        if name in source:
            before, after = source[name]
            if before == after:
                result["fields"] = [field for field in result["fields"] if field != name]
            elif before in (True, False, None) and after in (True, False, None):
                result[name] = {"before": before, "after": after}
    return result


def prune_audit_events(db):
    """Remove legacy nonchanges and retain only the newest 20 real changes.

    The caller commits this cleanup together with its transaction.
    """
    db.query(AdminAuditEvent).filter(
        (AdminAuditEvent.action.notin_(_CHANGE_ACTIONS)) | (AdminAuditEvent.outcome != "success"),
    ).delete(synchronize_session=False)
    for event in db.query(AdminAuditEvent).filter(AdminAuditEvent.action.in_(_UPDATE_ACTIONS)).all():
        changes = event.changes or {}
        fields = set(changes.get("fields", [])) & _FIELDS
        for name in ("is_admin", "is_active"):
            diff = changes.get(name)
            if isinstance(diff, dict) and diff.get("before") == diff.get("after"):
                fields.discard(name)
        if not fields:
            db.delete(event)
    db.flush()
    cutoff = db.query(AdminAuditEvent.id).order_by(AdminAuditEvent.id.desc()).offset(AUDIT_RETENTION_LIMIT - 1).first()
    if cutoff is not None:
        db.query(AdminAuditEvent).filter(AdminAuditEvent.id < cutoff[0]).delete(synchronize_session=False)


def _event(request, context, status, *, changes=None, event_id=None):
    actor_id, actor_name = getattr(request.state, "audit_identity", (None, None))
    return AdminAuditEvent(
        event_id=event_id or context.event_id,
        actor_user_id=actor_id, actor_username=actor_name,
        action=context.action, resource_type=context.resource_type, resource_id=context.resource_id,
        outcome="success" if status < 400 else ("denied" if status in {401, 403} else "failure"),
        status_code=status, changes=_safe_changes(changes),
    )


def record_admin_success(db, request, *, resource_id=None, changes=None):
    """Stage successful mutations in the same transaction as the audited change."""
    context = getattr(request.state, "audit_context", None) if request is not None else None
    if context is None:
        return
    if resource_id is not None:
        context.resource_id = _resource_id(resource_id)
    context.evaluated = True
    safe_changes = _safe_changes(changes)
    if context.action in _UPDATE_ACTIONS and not safe_changes["fields"]:
        return
    try:
        db.add(_event(request, context, 200, changes=changes))
        db.flush()  # Failure aborts the operation before its commit.
        prune_audit_events(db)
        context.staged = True
    except Exception:
        db.rollback()
        logger.error("Administrator audit storage failed.")
        raise HTTPException(503, "Audit storage is temporarily unavailable.", headers={"Retry-After": "1"}) from None


def record_maintenance_event(db, user, *, source, previous_admin=None, previous_active=None, credentials_changed=True):
    """Provisioning is authorized by deployment/OS access rather than a web user."""
    if source not in {"bootstrap", "local-cli"}:
        raise ValueError("Unknown maintenance source")
    changes = _safe_changes({
        "fields": ["is_admin", "is_active"] + (["credentials"] if credentials_changed else []),
        "is_admin": (previous_admin, user.is_admin), "is_active": (previous_active, user.is_active),
    })
    if not changes["fields"]:
        return
    db.flush()
    db.add(AdminAuditEvent(
        event_id=uuid4().hex, actor_username="system:" + source,
        action="admin.provision", resource_type="user", resource_id=user.id,
        outcome="success", status_code=200,
        changes=changes,
    ))
    db.flush()
    prune_audit_events(db)


def run_admin_login(request, db, username, operation):
    """Authentication does not change a persisted account, so it is not audited."""
    return operation()


def _finish_audit(request, status):
    context = request.state.audit_context
    db = getattr(request.state, "audit_db", None)
    if status >= 400:
        if db is not None:
            db.rollback()
        return
    if context.evaluated and not context.staged:
        return  # The handler compared values and found no actual change.
    try:
        if db is not None and db.query(AdminAuditEvent).filter_by(event_id=context.event_id).first() is not None:
            return
        raise RuntimeError("Administrator mutation did not persist its audit event")
    except Exception:
        if db is not None:
            db.rollback()
        logger.error("Administrator audit storage failed.")
        raise HTTPException(503, "Audit storage is temporarily unavailable.", headers={"Retry-After": "1"}) from None


class AdminAuditRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        if self.name not in _ACTIONS:
            return handler
        action, resource_type, parameter = _ACTIONS[self.name]

        async def audited(request: Request):
            request.state.audit_context = AuditContext(
                action, resource_type, _resource_id(request.path_params.get(parameter)) if parameter else None,
            )
            try:
                response = await handler(request)
            except Exception:
                await run_in_threadpool(_finish_audit, request, 500)
                raise
            await run_in_threadpool(_finish_audit, request, response.status_code)
            return response

        return audited


def audit_payload(event):
    timestamp = event.occurred_at
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return {
        "id": event.id, "event_id": event.event_id, "occurred_at": timestamp.isoformat(),
        "actor_user_id": event.actor_user_id, "actor_username": event.actor_username,
        "action": event.action, "resource_type": event.resource_type, "resource_id": event.resource_id,
        "outcome": event.outcome, "status_code": event.status_code, "changes": event.changes,
    }
