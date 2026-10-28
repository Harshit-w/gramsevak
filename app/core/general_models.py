"""Storage used exclusively by the Web Based Assistant."""

from sqlalchemy import Boolean, Column, DDL, DateTime, ForeignKey, Integer, String, Text, event
from sqlalchemy.sql import func
from uuid import uuid4

from app.core.database import Base


class GeneralAssistantChat(Base):
    __tablename__ = "general_assistant_chats"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True)
    generation = Column(String(32), nullable=False, default=lambda: uuid4().hex)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = Column(String(255), nullable=False, default="New chat")
    is_pinned = Column(Boolean, nullable=False, default=False)
    version = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)


class GeneralAssistantMessage(Base):
    __tablename__ = "general_assistant_messages"

    id = Column(Integer, primary_key=True)
    chat_id = Column(Integer, ForeignKey("general_assistant_chats.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(String(20), nullable=False)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# SQLite foreign-key cascades are not enabled in the existing app. Keep cleanup
# local to Web Based Assistant, including account deletion through the admin app.
event.listen(Base.metadata, "after_create", DDL("""
CREATE TRIGGER IF NOT EXISTS general_assistant_user_deleted
AFTER DELETE ON users
BEGIN
    DELETE FROM general_assistant_messages
    WHERE chat_id IN (SELECT id FROM general_assistant_chats WHERE user_id = OLD.id);
    DELETE FROM general_assistant_chats WHERE user_id = OLD.id;
END;
""").execute_if(dialect="sqlite"))
