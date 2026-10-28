"""Authorize and enforce storage quotas before retaining validated uploads."""

import os
from pathlib import Path

from fastapi import HTTPException

from app.core.models import Document, PersonalDocumentChat, PersonalDocumentHistory, User, UserSavedUpload, UserUpload
from app.core.uploads import DOCUMENT_EXTENSIONS, PERSONAL_DOCUMENT_EXTENSIONS, UploadValidationError, resolve_upload_path, storage_directory, store_validated_upload
from app.core.query_cache import bump_scheme_knowledge_revision
from app.core.authorization import lock_account_write, require_account
from app.core.audit_log import record_admin_success
from app.core.input_validation import validate_single_line, validate_text


def _limit(name, default):
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise RuntimeError(f"{name} must be positive.")
    return value


def _library_metadata(value, field_name, max_length, *, multiline=False):
    """Validate display text without HTML-escaping or changing document bytes."""
    if not isinstance(value, str) or len(value) > max_length:
        raise HTTPException(status_code=422, detail=f"Invalid document {field_name.lower()}.")
    try:
        if multiline:
            return validate_text(value, field_name=field_name, multiline=True, strip=True)
        return validate_single_line(value, field_name=field_name, strip=True)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"Invalid document {field_name.lower()}.") from None


def lock_upload_storage(db, user_id=None):
    # Serialize SQLite quota checks and writes, including across server workers.
    lock_account_write(db, user_id)


def _incoming_size(file):
    position = file.file.tell()
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(position)
    if size > _limit("MAX_UPLOAD_BYTES", 10 * 1024 * 1024):
        raise HTTPException(status_code=413, detail="The uploaded file exceeds the allowed size.")
    return size


def _stored_size(records, directory, kind):
    total = 0
    for record in records:
        name = record.filename if kind == "library" else record.stored_filename
        path = resolve_upload_path(name, kind=kind, base_dir=directory)
        if path.is_file():
            total += path.stat().st_size
    return total


def _recheck_account(db, user_id, version, *, admin=False):
    return require_account(db, user_id, version, admin=admin)


def ensure_personal_chat_capacity(db, user_id, chat_id):
    """Apply the same server limit to new uploads and legacy-file attachment."""
    count = db.query(UserUpload).filter(
        UserUpload.user_id == user_id, UserUpload.chat_id == chat_id,
    ).count()
    if count >= _limit("MAX_CHAT_DOCUMENTS", 10):
        raise HTTPException(status_code=400, detail="This chat has reached its document limit.")


def store_user_document(file, user, db, directory: Path, *, chat=None, personal=False):
    stored = None
    authorized_id, authorized_version = user.id, user.auth_version
    try:
        lock_upload_storage(db, authorized_id)
        user = _recheck_account(db, authorized_id, authorized_version)
        incoming = _incoming_size(file)
        records = db.query(UserUpload).filter(UserUpload.user_id == user.id).all()
        saved = db.query(UserSavedUpload).filter(UserSavedUpload.user_id == user.id).all()
        if len(records) + len(saved) >= _limit("MAX_USER_UPLOAD_FILES", 100):
            raise HTTPException(status_code=413, detail="Your document count limit has been reached.")
        if _stored_size(records + saved, directory, "private") + incoming > _limit("MAX_USER_STORAGE_BYTES", 100 * 1024 * 1024):
            raise HTTPException(status_code=413, detail="Your document storage quota has been reached.")
        if personal:
            # Re-read under the quota lock; a chat can be deleted after initial authorization.
            chat = db.query(PersonalDocumentChat).populate_existing().filter(
                PersonalDocumentChat.id == chat.id if chat is not None else False,
                PersonalDocumentChat.user_id == user.id,
            ).first()
            if chat is None:
                raise HTTPException(status_code=404, detail="Chat not found")
            ensure_personal_chat_capacity(db, user.id, chat.id)
        stored = store_validated_upload(file, storage_directory(directory, "private"), allowed_extensions=PERSONAL_DOCUMENT_EXTENSIONS if personal else None)
        if personal:
            db.add(UserUpload(user_id=user.id, chat_id=chat.id, original_filename=stored.original_filename, stored_filename=stored.stored_filename))
            db.add(PersonalDocumentHistory(user_id=user.id, chat_id=chat.id, stored_filename=stored.stored_filename, document_name=stored.original_filename, action="upload"))
        else:
            db.add(UserSavedUpload(user_id=user.id, original_filename=stored.original_filename, stored_filename=stored.stored_filename))
        db.commit()
        return stored
    except Exception as exc:
        db.rollback()
        if stored is not None:
            stored.path.unlink(missing_ok=True)
        if isinstance(exc, UploadValidationError):
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
        raise


def store_library_document(file, db, directory: Path, *, title, category, description, administrator=None, request=None):
    stored = None
    authorization = (administrator.id, administrator.auth_version) if administrator is not None else None
    try:
        title = _library_metadata(title, "Title", 255)
        category = _library_metadata(category, "Category", 100)
        description = _library_metadata(description, "Description", 1000, multiline=True)
        lock_upload_storage(db)
        if authorization is not None:
            _recheck_account(db, *authorization, admin=True)
        incoming = _incoming_size(file)
        records = db.query(Document).all()
        if len(records) >= _limit("MAX_LIBRARY_DOCUMENTS", 500):
            raise HTTPException(status_code=413, detail="The library document count limit has been reached.")
        if _stored_size(records, directory, "library") + incoming > _limit("MAX_LIBRARY_STORAGE_BYTES", 500 * 1024 * 1024):
            raise HTTPException(status_code=413, detail="The library storage quota has been reached.")
        stored = store_validated_upload(file, storage_directory(directory, "library"), allowed_extensions=DOCUMENT_EXTENSIONS)
        document = Document(title=title or stored.original_filename, category=category, description=description, filename=stored.stored_filename, uploaded_by_admin=True)
        db.add(document)
        bump_scheme_knowledge_revision(db)
        db.flush()
        db.refresh(document)
        record_admin_success(db, request, resource_id=document.id)
        db.commit()
        return document
    except Exception as exc:
        db.rollback()
        if stored is not None:
            stored.path.unlink(missing_ok=True)
        if isinstance(exc, UploadValidationError):
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
        raise
