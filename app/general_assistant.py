"""Authenticated, user-owned Web Based Assistant conversations."""

from datetime import datetime, timezone
import json
import logging
from time import monotonic
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.orm import Session, sessionmaker

from app.auth import get_current_user
from app.core.authorization import current_account_condition, lock_account_write, owned_query, require_account
from app.core.api_models import QuestionText, ResourceId
from app.core.database import get_db
from app.core.general_llm import (
    GeneralAssistantServiceError,
    generate_general_reply,
    stream_general_reply,
)
from app.core.web_search import WebVerificationError
from app.core.general_models import GeneralAssistantChat, GeneralAssistantMessage
from app.core.models import User


router = APIRouter(
    prefix="/api/general-assistant",
    tags=["Web Based Assistant"],
    dependencies=[Depends(get_current_user)],
)


class MessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: QuestionText
    language: Literal["auto", "en", "hi"] = "auto"
    stream: StrictBool = False


def _iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value.tzinfo is None else value.isoformat()


def _chat_payload(chat):
    return {
        "id": chat.id, "title": chat.title, "is_pinned": chat.is_pinned,
        "created_at": _iso(chat.created_at), "updated_at": _iso(chat.updated_at),
    }


def _message_payload(message):
    return {
        "id": message.id, "role": message.role, "content": message.content,
        "created_at": _iso(message.created_at),
    }


def _owned_chat(chat_id, user, db):
    chat = owned_query(db, GeneralAssistantChat, user).populate_existing().filter(
        GeneralAssistantChat.id == chat_id,
    ).first()
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return chat


def _begin_account_write(user, db):
    user_id, version = user.id, user.auth_version
    lock_account_write(db, user_id)
    return require_account(db, user_id, version)


def _chat_messages(db, chat_id, user_id, auth_version, generation):
    # A legacy SQLite table may reuse an ID after the ownership check. Bind the
    # message read to the exact authorized conversation in the same SQL query.
    return db.query(GeneralAssistantMessage).join(
        GeneralAssistantChat, GeneralAssistantMessage.chat_id == GeneralAssistantChat.id,
    ).filter(
        GeneralAssistantMessage.chat_id == chat_id,
        GeneralAssistantChat.user_id == user_id,
        GeneralAssistantChat.generation == generation,
        current_account_condition(user_id, auth_version),
    )


@router.get("/chats")
def list_chats(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chats = owned_query(db, GeneralAssistantChat, user).order_by(
        GeneralAssistantChat.is_pinned.desc(), GeneralAssistantChat.updated_at.desc(),
        GeneralAssistantChat.id.desc(),
    ).all()
    return [_chat_payload(chat) for chat in chats]


@router.post("/chats", status_code=201)
def create_chat(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user = _begin_account_write(user, db)
    chat = GeneralAssistantChat(user_id=user.id, title="New chat")
    db.add(chat)
    db.flush()
    db.refresh(chat)
    response = _chat_payload(chat)
    db.commit()
    return response


@router.get("/chats/{chat_id}/messages")
def get_messages(chat_id: ResourceId, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user_id, auth_version = user.id, user.auth_version
    chat = _owned_chat(chat_id, user, db)
    messages = _chat_messages(db, chat_id, user_id, auth_version, chat.generation).order_by(
        GeneralAssistantMessage.id.asc()
    ).all()
    return [_message_payload(message) for message in messages]


@router.post("/chats/{chat_id}/messages")
def send_message(
    chat_id: ResourceId, request: MessageRequest, response: Response,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    started = monotonic()
    user_id, auth_version = user.id, user.auth_version
    chat = _owned_chat(chat_id, user, db)
    version, original_title = chat.version, chat.title
    generation = chat.generation
    recent = _chat_messages(db, chat_id, user_id, auth_version, generation).order_by(
        GeneralAssistantMessage.id.desc()
    ).limit(20).all()
    # Bound context size while keeping complete, chronological user/assistant turns.
    context, remaining = [], 32000
    for index in range(0, len(recent), 2):
        pair = recent[index:index + 2]
        size = sum(len(message.content) for message in pair)
        if size > remaining:
            break
        context[0:0] = [{"role": message.role, "content": message.content} for message in reversed(pair)]
        remaining -= size
    context.append({"role": "user", "content": request.message})
    # Avoid holding a SQLite read transaction during the provider request.
    db.rollback()

    save_args = (chat_id, user_id, auth_version, generation, version, original_title, request.message)
    if request.stream:
        # Each streaming worker uses its own session; never retain a request
        # transaction across network I/O or rely on dependency cleanup timing.
        session_factory = sessionmaker(bind=db.get_bind())

        def events():
            def event(payload):
                return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

            try:
                for item in stream_general_reply(context, language=request.language,
                                                 user_id=user_id, auth_version=auth_version,
                                                 cache_scope=(chat_id, generation)):
                    if item["type"] != "complete":
                        yield event(item)
                        continue
                    with session_factory() as write_db:
                        result = _save_reply(write_db, item["content"], *save_args)
                    item["timings"]["api_total_seconds"] = round(monotonic() - started, 4)
                    yield event({"type": "done", **result, "timings": item["timings"]})
            except (GeneralAssistantServiceError, WebVerificationError) as exc:
                yield event({"type": "error", "detail": str(exc), "status": exc.status_code})
            except HTTPException as exc:
                yield event({"type": "error", "detail": exc.detail, "status": exc.status_code})
            except Exception:
                logging.getLogger(__name__).warning("Web Based Assistant stream could not be saved")
                yield event({"type": "error", "detail": "The answer could not be saved. Reopen the chat before retrying.", "status": 503})

        return StreamingResponse(events(), media_type="text/event-stream", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no",
        })

    metrics = {}
    try:
        answer = generate_general_reply(context, language=request.language,
                                        user_id=user_id, auth_version=auth_version,
                                        cache_scope=(chat_id, generation), metrics=metrics)
    except (GeneralAssistantServiceError, WebVerificationError) as exc:
        # These are deliberately sanitized public messages. The global HTTP
        # exception handler masks all 5xx details, including verification warnings.
        return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})

    result = _save_reply(db, answer, *save_args)
    metrics["api_total_seconds"] = round(monotonic() - started, 4)
    response.headers["Server-Timing"] = ", ".join(
        f"{name};dur={metrics.get(key, 0) * 1000:.1f}" for name, key in
        (("search", "search_seconds"), ("groq", "llm_seconds"), ("total", "api_total_seconds"))
    )
    return result


def _save_reply(db, answer, chat_id, user_id, auth_version, generation, version, original_title, question):

    title = original_title
    if version == 0:
        title = " ".join(question.split())
        title = title[:77] + "..." if len(title) > 80 else title

    # A provider call may outlive logout, account deactivation, or deletion.
    lock_account_write(db, user_id)
    user = require_account(db, user_id, auth_version)
    # Claim this version atomically. Deleted/stale chats cannot acquire new messages.
    changed = db.query(GeneralAssistantChat).filter_by(
        id=chat_id, user_id=user_id, version=version, generation=generation,
    ).update({
        "version": version + 1, "title": title, "updated_at": datetime.now(timezone.utc),
    }, synchronize_session=False)
    if not changed:
        db.rollback()
        user = require_account(db, user_id, auth_version)
        _owned_chat(chat_id, user, db)
        raise HTTPException(status_code=409, detail="This chat changed. Reopen it and try again.")

    user_message = GeneralAssistantMessage(chat_id=chat_id, role="user", content=question)
    assistant_message = GeneralAssistantMessage(chat_id=chat_id, role="assistant", content=answer)
    db.add(user_message)
    db.flush()
    db.add(assistant_message)
    db.flush()
    chat = db.query(GeneralAssistantChat).populate_existing().filter_by(
        id=chat_id, user_id=user_id, generation=generation,
    ).first()
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    response = {"chat": _chat_payload(chat), "messages": [
        _message_payload(user_message), _message_payload(assistant_message),
    ]}
    db.commit()
    return response


@router.patch("/chats/{chat_id}/pin")
def toggle_pin(chat_id: ResourceId, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user = _begin_account_write(user, db)
    chat = _owned_chat(chat_id, user, db)
    chat.is_pinned = not chat.is_pinned
    db.flush()
    db.refresh(chat)
    response = _chat_payload(chat)
    db.commit()
    return response


@router.delete("/chats/{chat_id}")
def delete_chat(chat_id: ResourceId, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user = _begin_account_write(user, db)
    chat = _owned_chat(chat_id, user, db)
    db.query(GeneralAssistantMessage).filter_by(chat_id=chat_id).delete(synchronize_session=False)
    db.delete(chat)
    db.commit()
    return {"id": chat_id, "message": "Chat deleted."}
