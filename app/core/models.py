from sqlalchemy import Column, Integer, String, DateTime, Boolean, JSON
from sqlalchemy.sql import func
import secrets
from uuid import uuid4
from app.core.database import Base


class SchemeCacheRevision(Base):
    """A shared invalidation counter for each server's in-memory scheme cache."""
    __tablename__ = "scheme_cache_revisions"

    namespace = Column(String(50), primary_key=True)
    revision = Column(Integer, nullable=False, default=0)


class AdminAuditEvent(Base):
    """Recent administrator changes; deliberately no cascading user FK."""
    __tablename__ = "admin_audit_events"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True)
    event_id = Column(String(32), unique=True, nullable=False)
    occurred_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    actor_user_id = Column(Integer, nullable=True, index=True)
    actor_username = Column(String(255), nullable=True)
    action = Column(String(60), nullable=False, index=True)
    resource_type = Column(String(30), nullable=False)
    resource_id = Column(Integer, nullable=True, index=True)
    outcome = Column(String(15), nullable=False)
    status_code = Column(Integer, nullable=False)
    changes = Column(JSON, nullable=False, default=dict)


class User(Base):
    """User model for authentication"""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(255), unique=True, index=True, nullable=False)
    email = Column(String(255), unique=True, index=True, nullable=True)
    hashed_password = Column(String(255), nullable=False)
    is_admin = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)
    # Increment on password or permission changes to revoke previously issued JWTs.
    auth_version = Column(Integer, nullable=False, default=lambda: secrets.randbelow(2**53 - 1) + 1, server_default="0")
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class Document(Base):
    """Document model for library management"""
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    description = Column(String(1000), nullable=True)
    filename = Column(String(255), unique=True, nullable=False)
    category = Column(String(100), nullable=True)
    uploaded_by_admin = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class UserSavedDocument(Base):
    """Track user's personal saved documents"""
    __tablename__ = "user_saved_documents"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False)
    document_id = Column(Integer, nullable=False)
    saved_at = Column(DateTime, server_default=func.now())


class UserUpload(Base):
    """Ownership record for files uploaded privately by a user."""
    __tablename__ = "user_uploads"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    chat_id = Column(Integer, nullable=True, index=True)
    original_filename = Column(String(255), nullable=False)
    stored_filename = Column(String(255), unique=True, nullable=False, index=True)
    uploaded_at = Column(DateTime, server_default=func.now())


class UserSavedUpload(Base):
    """Ownership record for documents shown in the dashboard saved list."""
    __tablename__ = "user_saved_uploads"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    original_filename = Column(String(255), nullable=False)
    stored_filename = Column(String(255), unique=True, nullable=False, index=True)
    uploaded_at = Column(DateTime, server_default=func.now())


class PersonalDocumentHistory(Base):
    """Persistent activity and question history for My Document."""
    __tablename__ = "personal_document_history"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True)
    chat_id = Column(Integer, nullable=True, index=True)
    stored_filename = Column(String(255), nullable=True, index=True)
    document_name = Column(String(255), nullable=True)
    action = Column(String(50), nullable=False)
    question = Column(String(4000), nullable=True)
    answer = Column(String(12000), nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)


class PersonalDocumentChat(Base):
    """A user-owned Ask Document conversation."""
    __tablename__ = "personal_document_chats"

    id = Column(Integer, primary_key=True, index=True)
    generation = Column(String(32), nullable=False, default=lambda: uuid4().hex)
    user_id = Column(Integer, nullable=False, index=True)
    title = Column(String(255), nullable=False, default="New chat")
    is_pinned = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), index=True)
