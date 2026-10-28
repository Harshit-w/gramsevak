from pathlib import Path
from datetime import datetime
from typing import List
import time as time_module

from fastapi import APIRouter, FastAPI, Depends, HTTPException, UploadFile, File, Form, Request, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session
from app.auth import router as auth_router
from app.general_assistant import router as general_assistant_router
from app.auth import AdminUserResponse, get_current_user, get_current_admin
from app.core.database import init_db, seed_default_admin, get_db
from app.core.models import AdminAuditEvent, Document, User, UserUpload, UserSavedUpload, PersonalDocumentHistory, PersonalDocumentChat
from app.core.llm import GroqLLM
from app.core.personal_document_context import build_document_prompt, load_document_conversation
from app.core.scheme_startup import scheme_assistant_lifespan
from app.core.http_security import configure_http_security, get_http_security_settings
from app.core.uploads import get_uploads_directory, resolve_upload_path
from app.core.upload_service import ensure_personal_chat_capacity, store_user_document, store_library_document
from app.core.api_models import AdminUserCreate, AdminUserUpdate, UserStatusUpdate, ResourceId, JsonResourceId, MAX_RESOURCE_ID, QuestionText
from app.core.input_validation import validate_single_line
from app.core.authorization import lock_account_write, require_account, owned_query
from app.core.query_cache import cached_scheme_query, scheme_knowledge_revision, bump_scheme_knowledge_revision
from app.core.rate_limits import configure_rate_limiting
from app.core.audit_log import AUDIT_RETENTION_LIMIT, AdminAuditRoute, audit_payload, prune_audit_events, record_admin_success
from app.core.captcha import configure_captcha
from app.core.deployment import validate_production_settings

import os
import re

SERVER_START_TIME = time_module.time()

personal_document_llm = GroqLLM()

# Initialize database
validate_production_settings()
init_db()
seed_default_admin()

http_settings = get_http_security_settings()
app = FastAPI(
    debug=False,
    lifespan=scheme_assistant_lifespan,
    docs_url=None if http_settings.production else "/docs",
    redoc_url=None if http_settings.production else "/redoc",
    openapi_url=None if http_settings.production else "/openapi.json",
)
# Put application data routes on these routers so future endpoints inherit auth.
user_api = APIRouter(dependencies=[Depends(get_current_user)])
admin_api = APIRouter(dependencies=[Depends(get_current_admin)], route_class=AdminAuditRoute)

cors_origins = [origin.strip() for origin in os.getenv("CORS_ORIGINS", "").split(",") if origin.strip()]
if http_settings.production and any(not origin.startswith("https://") or "*" in origin for origin in cors_origins):
    raise RuntimeError("Production CORS_ORIGINS must contain explicit HTTPS origins.")

configure_rate_limiting(app)
configure_captcha(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
configure_http_security(app, http_settings)

frontend_dir = Path(__file__).resolve().parent / "frontend"
uploads_dir = get_uploads_directory()

assets_dir = frontend_dir / "assets"
assets_dir.mkdir(parents=True, exist_ok=True)

app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")


@app.get("/")
def root():
    return FileResponse(frontend_dir / "index.html")

@app.get("/admin")
@app.get("/admin.html")
def admin_page():
    return FileResponse(frontend_dir / "admin.html")


# ----------------------------------------------
#This part checks system health
# ----------------------------------------------
@admin_api.get("/api/admin/system-health")
def admin_system_health(db: Session = Depends(get_db)):
    
    uptime_seconds = int(time_module.time() - SERVER_START_TIME)
    days, rem = divmod(uptime_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    uptime_str = f"{days}d {hours}h {minutes}m {seconds}s"

    # Disk usage for uploads
    total_upload_bytes = sum(f.stat().st_size for f in uploads_dir.rglob("*") if f.is_file())
    upload_mb = round(total_upload_bytes / (1024 * 1024), 2)

    return {
        "status": "Operational",
        "uptime": uptime_str,
        "database": "Connected",
        "total_storage_mb": upload_mb,
        "total_users": db.query(User).count(),
        "total_saved_uploads": db.query(UserSavedUpload).count(),
        "total_personal_uploads": db.query(UserUpload).count(),
    }

# ----------------------------------------------
#This part checks activity
# ----------------------------------------------
@admin_api.get("/api/admin/users/{user_id}/activity")
def admin_get_user_activity(user_id: ResourceId, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    history = db.query(PersonalDocumentHistory).filter(
        PersonalDocumentHistory.user_id == user_id
    ).order_by(PersonalDocumentHistory.created_at.desc()).limit(50).all()

    uploads = db.query(UserUpload).filter(UserUpload.user_id == user_id).all()

    return {
        "user_id": user.id,
        "username": user.username,
        "uploads_count": len(uploads),
        "history": [
            {
                "question": item.question,
                "answer": item.answer,
                "document_name": item.document_name,
                "date": item.created_at.strftime("%Y-%m-%d %H:%M") if item.created_at else "N/A"
            }
            for item in history if item.question
        ]
    }



# Serve static files at root (CSS, JS, etc)
@app.get("/style_user.css")
def serve_css():
    return FileResponse(frontend_dir / "style_user.css", media_type="text/css")

@app.get("/loader.css")
def serve_loader_css():
    return FileResponse(frontend_dir / "loader.css", media_type="text/css")

@app.get("/style_neo.css")
def serve_style_neo():
    return FileResponse(frontend_dir / "style_neo.css", media_type="text/css")

@app.get("/style_admin.css")
def serve_style_admin():
    return FileResponse(frontend_dir / "style_admin.css", media_type="text/css")

@app.get("/style_assistant.css")
def serve_style_assistant():
    return FileResponse(frontend_dir / "style_assistant.css", media_type="text/css")

@app.get("/script_user.js")
def serve_js():
    return FileResponse(frontend_dir / "script_user.js", media_type="application/javascript")

@app.get("/script.js")
def serve_script():
    return FileResponse(frontend_dir / "script.js", media_type="application/javascript")

@app.get("/script_assistant.js")
def serve_script_assistant():
    return FileResponse(frontend_dir / "script_assistant.js", media_type="application/javascript")


@app.get("/script_general.js")
def serve_script_general():
    return FileResponse(frontend_dir / "script_general.js", media_type="application/javascript")


@app.get("/style_general.css")
def serve_style_general():
    return FileResponse(frontend_dir / "style_general.css", media_type="text/css")

@app.get("/script_admin.js")
def serve_script_admin():
    return FileResponse(frontend_dir / "script_admin.js", media_type="application/javascript")

@app.get("/favicon.ico")
def favicon():
    return FileResponse(assets_dir / "gramsevak_logo.svg", media_type="image/svg+xml")

@user_api.get("/data/uploads/{filename}")
def serve_uploaded_file(
    filename: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Serve a private upload only to the user who owns it."""
    try:
        upload = owned_query(db, UserUpload, current_user).filter(
            UserUpload.stored_filename == filename,
        ).first()
        saved_upload = owned_query(db, UserSavedUpload, current_user).filter(
            UserSavedUpload.stored_filename == filename,
        ).first()
        if not upload and not saved_upload:
            raise HTTPException(status_code=404, detail="File not found")

        file_path = resolve_upload_path(filename, base_dir=uploads_dir)
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="File not found")

        # Map content types so PDFs and text render directly in the browser tab
        suffix = file_path.suffix.lower()
        media_types = {
            ".pdf": "application/pdf",
            ".txt": "text/plain",
            ".csv": "text/plain",
            ".json": "application/json",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
        }
        media_type = media_types.get(suffix, "application/octet-stream")

        return FileResponse(
            path=file_path,
            filename=(upload or saved_upload).original_filename,
            media_type=media_type,
            content_disposition_type="inline" if suffix in {".pdf", ".txt", ".csv", ".png", ".jpg", ".jpeg"} else "attachment",
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="The service could not complete this request.")

# Health check endpoint
@app.get("/health")
def health_check():
    return {"status": "ok"}


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: QuestionText
    language: str = Field(default="en", pattern="^(en|hi|auto)$")


class PersonalDocumentQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: QuestionText
    stored_filename: str = Field(min_length=1, max_length=255)
    chat_id: JsonResourceId | None = None
    language: str = Field(default="en", pattern="^(en|hi|auto)$")

    @field_validator("stored_filename", mode="before")
    @classmethod
    def validate_stored_filename(cls, value):
        return validate_single_line(value, field_name="Document filename", min_length=1, max_length=255)


def get_personal_chat(chat_id: ResourceId, current_user: User, db: Session) -> PersonalDocumentChat:
    """Resolve an existing owned chat; invalid IDs must never create a resource."""
    if type(chat_id) is not int or not 0 < chat_id <= MAX_RESOURCE_ID:
        raise HTTPException(status_code=422, detail="Invalid chat ID")
    chat = owned_query(db, PersonalDocumentChat, current_user).populate_existing().filter(
        PersonalDocumentChat.id == chat_id,
    ).first()
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat


def authorize_current_write(current_user: User, db: Session, *, admin=False) -> User:
    """Serialize writes with permission changes and recheck the original session."""
    user_id, version = current_user.id, current_user.auth_version
    lock_account_write(db, user_id)
    return require_account(db, user_id, version, admin=admin)


def extract_document_text(file_path: Path) -> str:
    """Extract text from common uploads without adding a separate indexing pipeline."""
    suffix = file_path.suffix.lower()

    if suffix in {".txt", ".md", ".csv", ".json"}:
        with file_path.open(encoding="utf-8", errors="ignore") as source:
            return source.read(120000)

    if suffix == ".pdf":
        from pypdf import PdfReader
        pieces, remaining = [], 120000
        for page in PdfReader(str(file_path)).pages:
            piece = (page.extract_text() or "")[:remaining]
            pieces.append(piece)
            remaining -= len(piece) + 1
            if remaining <= 0:
                break
        return "\n".join(pieces)[:120000]

    if suffix == ".doc":
        from app.core.legacy_doc import LegacyDocError, extract_doc_text
        try:
            return extract_doc_text(file_path)
        except LegacyDocError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    if suffix == ".docx":
        from docx import Document as WordDocument
        pieces, remaining = [], 120000
        for paragraph in WordDocument(str(file_path)).paragraphs:
            piece = paragraph.text[:remaining]
            pieces.append(piece)
            remaining -= len(piece) + 1
            if remaining <= 0:
                break
        return "\n".join(pieces)[:120000]

    raise HTTPException(
        status_code=415,
        detail="Supported document types are TXT, MD, CSV, JSON, PDF, DOC, and DOCX.",
    )


def remove_document_attributions(answer: str) -> str:
    """Remove source labels from personal-document answers."""
    cleaned = re.sub(
        r"\s*\*?\(?\s*Document:\s*.*?(?:\)\*|\n|$)",
        "",
        answer,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\s*\[Document(?:,\s*[^\]]+)?\]",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


@user_api.post("/api/personal-document/query")
def personal_document_query(
    req: PersonalDocumentQueryRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Query a document in its owned chat and authorize again before saving a reply."""
    question = req.query.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Query cannot be empty")
    safe_filename = Path(req.stored_filename).name
    if safe_filename != req.stored_filename:
        raise HTTPException(status_code=400, detail="Invalid document filename")
    upload = owned_query(db, UserUpload, current_user).filter(
        UserUpload.stored_filename == safe_filename,
    ).first()
    if upload is None:
        raise HTTPException(status_code=404, detail="Document not found")
    if upload.chat_id is not None and req.chat_id is not None and upload.chat_id != req.chat_id:
        raise HTTPException(status_code=404, detail="Document not found in this chat")
    # Existing documents select their stored chat when the caller omits chat_id.
    # Unassigned legacy documents may be attached to an owned chat after success.
    target_chat_id = upload.chat_id if upload.chat_id is not None else req.chat_id
    chat = get_personal_chat(target_chat_id, current_user, db) if target_chat_id is not None else None
    if upload.chat_id is None and target_chat_id is not None:
        ensure_personal_chat_capacity(db, current_user.id, target_chat_id)
    chat_generation = chat.generation if chat is not None else None
    user_id, version = current_user.id, current_user.auth_version
    upload_id, original_chat_id = upload.id, upload.chat_id
    file_path = resolve_upload_path(safe_filename, base_dir=uploads_dir)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        document_text = extract_document_text(file_path).strip()
        conversation = load_document_conversation(
            db, current_user, target_chat_id, chat_generation, safe_filename,
        )
        # Keep no dirty ORM objects or database locks while the provider runs.
        db.rollback()
        if not document_text:
            return {"final_answer": "I could not find readable text in this document.", "document": safe_filename}
        prompt = build_document_prompt(document_text, question, conversation, req.language)
        answer = remove_document_attributions(personal_document_llm.invoke(prompt))
        lock_account_write(db, user_id)
        user = require_account(db, user_id, version)
        fresh_upload = db.query(UserUpload).populate_existing().filter(
            UserUpload.id == upload_id, UserUpload.user_id == user_id,
            UserUpload.stored_filename == safe_filename,
        ).first()
        if fresh_upload is None or not file_path.is_file():
            raise HTTPException(status_code=404, detail="Document not found")
        if fresh_upload.chat_id != original_chat_id:
            raise HTTPException(status_code=404, detail="Document changed. Select it again.")
        if target_chat_id is not None:
            fresh_chat = get_personal_chat(target_chat_id, user, db)
            if fresh_chat.generation != chat_generation:
                raise HTTPException(status_code=404, detail="Chat not found")
        else:
            fresh_chat = PersonalDocumentChat(user_id=user_id, title="New chat")
            db.add(fresh_chat)
            db.flush()
        if fresh_upload.chat_id is None:
            ensure_personal_chat_capacity(db, user_id, fresh_chat.id)
            fresh_upload.chat_id = fresh_chat.id
        if fresh_upload.chat_id != fresh_chat.id:
            raise HTTPException(status_code=404, detail="Document not found in this chat")
        db.add(PersonalDocumentHistory(
            user_id=user_id, chat_id=fresh_chat.id, stored_filename=safe_filename,
            document_name=fresh_upload.original_filename, action="question",
            question=question, answer=answer,
        ))
        fresh_chat.updated_at = datetime.now()
        fresh_chat.title = f"{question[:55]} · {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        response = {"final_answer": answer, "document": safe_filename,
                    "user": user.username, "chat_id": fresh_chat.id}
        db.commit()
        return response
    except HTTPException:
        db.rollback()
        raise
    except ImportError:
        db.rollback()
        raise HTTPException(status_code=503, detail="Document processing is unavailable.") from None
    except Exception:
        db.rollback()
        raise HTTPException(status_code=502, detail="The document service could not answer right now.") from None


CAPABILITY_KEYWORDS = [
    "what can you do", "who are you", "what are your features",
    "capabilities", "how can you help", "what do you do",
    "आप क्या कर सकते हैं", "तुम कौन हो", "मदद"
]

@user_api.post("/query")
@user_api.post("/api/query")
def query_endpoint(req: QueryRequest, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Query endpoint for scheme information.
    Uses LangGraph multi-agent workflow for RAG-first query processing.
    Falls back to keyword search if LangGraph is unavailable.
    """
    try:
        if not req.query or not isinstance(req.query, str):
            raise HTTPException(status_code=400, detail="Query must be a non-empty string")
        
        cleaned_query = req.query.strip()
        if not cleaned_query:
            raise HTTPException(status_code=400, detail="Query cannot be empty")
        
        # Intercept capability questions before vector retrieval
        norm = cleaned_query.lower().rstrip("?!.")
        if any(kw in norm for kw in CAPABILITY_KEYWORDS):
            if req.language == "hi":
                answer = (
                    "**मैं ग्रामसेवक सहायक हूँ। मैं आपकी इन कार्यों में सहायता कर सकता हूँ:**\n\n"
                    "• **सरकारी योजनाएँ एवं अनुदान:** उत्तराखंड बागवानी एवं कृषि विभाग की योजनाओं, सब्सिडी, दिशा-निर्देशों और पात्रता की सटीक जानकारी।\n"
                    "• **दस्तावेज़ विश्लेषण:** अपने 'Personal Doc Assistant' टैब में दस्तावेज़ अपलोड करें और सीधे उनसे जुड़े सवाल पूछें।\n"
                    "• **नीति पुस्तकालय (Policy Library):** आधिकारिक सरकारी शासनादेश और दिशा-निर्देश देखें व डाउनलोड करें।\n"
                    "• **द्विभाषी सहायता:** आप मुझसे हिंदी या अंग्रेज़ी दोनों में बात कर सकते हैं।"
                )
            else:
                answer = (
                    "**I am the GramSevak Assistant. Here is what I can help you with:**\n\n"
                    "• **Government Schemes & Subsidies:** Look up eligibility criteria, financial assistance, and guidelines for Uttarakhand Horticulture & Agriculture schemes.\n"
                    "• **Personal Document Analysis:** Upload certificates, land records, or scheme applications in the 'Personal Doc Assistant' tab to ask questions directly about them.\n"
                    "• **Official Policy Library:** Search, review, and download official government notifications and gazettes.\n"
                    "• **Bilingual Support:** Ask questions seamlessly in both English and Hindi."
                )
            return {"final_answer": answer}

        # Run workflow with LangGraph (RAG-first) and keyword search fallback
        result = cached_scheme_query(
            cleaned_query, req.language, use_langgraph=True,
            user_id=current_user.id, auth_version=current_user.auth_version,
            knowledge_revision=scheme_knowledge_revision(db),
        )
        
        if result.get("error"):
            raise HTTPException(status_code=500, detail="The scheme service could not answer right now.")
        
        return result
    
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="The service could not complete this request.")


class DocumentListResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    description: str | None = None
    filename: str
    category: str | None = None
    created_at: datetime


@user_api.get("/api/documents/library", response_model=List[DocumentListResponse])
def get_library_documents(db: Session = Depends(get_db)):
    """Get all documents available in the library (public endpoint for users)"""
    try:
        documents = db.query(Document).all()
        return documents
    except Exception as e:
        raise HTTPException(status_code=500, detail="The service could not complete this request.")


@user_api.get("/api/documents/{doc_id}/download")
def download_document(doc_id: ResourceId, db: Session = Depends(get_db)):
    """Download a document from the library"""
    try:
        doc = db.query(Document).filter(Document.id == doc_id).first()
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        
        # Construct file path
        file_path = resolve_upload_path(doc.filename, kind="library", base_dir=uploads_dir)
        
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="File not found on server")
        
        return FileResponse(
            path=file_path,
            filename=doc.filename,
            media_type="application/octet-stream"
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="The service could not complete this request.")


@user_api.post("/api/documents/upload")
def upload_user_document(
    current_user: User = Depends(get_current_user),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    username = current_user.username
    stored = store_user_document(file, current_user, db, uploads_dir)
    return {"message": "File uploaded successfully", "filename": stored.original_filename,
            "stored_filename": stored.stored_filename, "uploaded_by": username}


@user_api.post("/api/personal-document/upload")
def upload_personal_document(
    current_user: User = Depends(get_current_user),
    file: UploadFile = File(...),
    chat_id: ResourceId | None = None,
    db: Session = Depends(get_db),
):
    user = authorize_current_write(current_user, db)
    if chat_id is None:
        # Explicit POST creation stays in the same transaction as upload validation.
        chat = PersonalDocumentChat(user_id=user.id, title=f"Chat {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        db.add(chat)
        db.flush()
    else:
        chat = get_personal_chat(chat_id, user, db)
    username = user.username
    stored = store_user_document(file, user, db, uploads_dir, chat=chat, personal=True)
    return {"message": "File uploaded successfully", "filename": stored.original_filename,
            "stored_filename": stored.stored_filename, "uploaded_by": username}


@user_api.get("/api/documents/saved-uploads")
def get_user_uploads(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Get list of documents uploaded by the current user."""
    try:
        uploaded_files = []
        uploads = owned_query(db, UserSavedUpload, current_user).all()
        for upload in uploads:
            file_path = resolve_upload_path(upload.stored_filename, base_dir=uploads_dir)
            if file_path.is_file():
                uploaded_files.append({
                    "id": str(upload.id),
                    "name": upload.original_filename,
                    "size": file_path.stat().st_size,
                    "date": datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%Y-%m-%d"),
                    "stored_filename": upload.stored_filename,
                })
        return uploaded_files
    except Exception as e:
        raise HTTPException(status_code=500, detail="The service could not complete this request.")


@user_api.delete("/api/documents/saved-uploads/{stored_filename}")
def delete_user_upload(
    stored_filename: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete a document uploaded by the current user."""
    try:
        current_user = authorize_current_write(current_user, db)
        upload = db.query(UserSavedUpload).filter(
            UserSavedUpload.user_id == current_user.id,
            UserSavedUpload.stored_filename == stored_filename,
        ).first()
        if not upload:
            raise HTTPException(status_code=404, detail="File not found")
        
        file_path = resolve_upload_path(stored_filename, base_dir=uploads_dir)
        
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="File not found")
        
        # Delete the file
        file_path.unlink()
        db.delete(upload)
        db.commit()
        return {"message": "File deleted successfully", "filename": stored_filename}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="The service could not complete this request.")


@user_api.get("/api/personal-document/uploads")
def get_personal_document_uploads(
    current_user: User = Depends(get_current_user),
    chat_id: ResourceId | None = None,
    db: Session = Depends(get_db),
):
    query = owned_query(db, UserUpload, current_user)
    if chat_id is not None:
        chat = get_personal_chat(chat_id, current_user, db)
        query = query.filter(UserUpload.chat_id == chat.id)
    result = []
    for upload in query.all():
        path = resolve_upload_path(upload.stored_filename, base_dir=uploads_dir)
        if path.is_file():
            result.append({"id": str(upload.id), "name": upload.original_filename,
                "size": path.stat().st_size,
                "date": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d"),
                "stored_filename": upload.stored_filename})
    return result

@user_api.delete("/api/personal-document/uploads/{stored_filename}")
def delete_personal_document_upload(
    stored_filename: str,
    chat_id: ResourceId | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete a personal document uploaded for My Document queries."""
    try:
        current_user = authorize_current_write(current_user, db)
        query = db.query(UserUpload).filter(
            UserUpload.user_id == current_user.id,
            UserUpload.stored_filename == stored_filename,
        )
        if chat_id is not None:
            query = query.filter(UserUpload.chat_id == chat_id)

        upload = query.first()
        if not upload:
            raise HTTPException(status_code=404, detail="Document not found")

        # 1. Unlink physical file from disk if no other reference exists
        file_path = resolve_upload_path(stored_filename, base_dir=uploads_dir)
        other_references = db.query(UserUpload).filter(
            UserUpload.stored_filename == stored_filename,
            UserUpload.id != upload.id
        ).count()

        if file_path.exists() and other_references == 0:
            file_path.unlink()

        # 2. Clean up associated history entries and delete DB record
        db.query(PersonalDocumentHistory).filter(
            PersonalDocumentHistory.user_id == current_user.id,
            PersonalDocumentHistory.stored_filename == stored_filename,
        ).delete(synchronize_session=False)

        db.delete(upload)
        db.commit()

        return {"message": "Personal document deleted successfully", "filename": stored_filename}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail="The service could not complete this request.")


@user_api.get("/api/personal-document/history")
def get_personal_document_history(
    current_user: User = Depends(get_current_user),
    chat_id: ResourceId | None = None,
    db: Session = Depends(get_db),
):
    query = owned_query(db, PersonalDocumentHistory, current_user)
    if chat_id is not None:
        get_personal_chat(chat_id, current_user, db)
        query = query.filter(PersonalDocumentHistory.chat_id == chat_id)
    history = query.order_by(PersonalDocumentHistory.created_at.asc()).all()
    return [
        {
            "id": item.id,
            "action": item.action,
            "document_name": item.document_name,
            "question": item.question,
            "answer": item.answer,
            "created_at": item.created_at.isoformat() if item.created_at else None,
        }
        for item in history
    ]


@user_api.get("/api/personal-document/chats")
def get_personal_document_chats(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    chats = owned_query(db, PersonalDocumentChat, current_user).order_by(
        PersonalDocumentChat.is_pinned.desc(), PersonalDocumentChat.updated_at.desc(), PersonalDocumentChat.created_at.desc()
    ).all()
    return [{"id": chat.id, "title": chat.title, "is_pinned": chat.is_pinned, "created_at": chat.created_at.isoformat() if chat.created_at else None} for chat in chats]


@user_api.post("/api/personal-document/chats")
def create_personal_document_chat(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user = authorize_current_write(current_user, db)
    chat = PersonalDocumentChat(user_id=user.id, title=f"Chat {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    db.add(chat)
    db.flush()
    response = {"id": chat.id, "title": chat.title}
    db.commit()
    return response


@user_api.patch("/api/personal-document/chats/{chat_id}/pin")
def toggle_personal_document_chat_pin(chat_id: ResourceId, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    current_user = authorize_current_write(current_user, db)
    chat = get_personal_chat(chat_id, current_user, db)
    chat.is_pinned = not chat.is_pinned
    response = {"id": chat.id, "is_pinned": chat.is_pinned}
    db.commit()
    return response


@user_api.delete("/api/personal-document/chats/{chat_id}")
def delete_personal_document_chat(chat_id: ResourceId, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    current_user = authorize_current_write(current_user, db)
    chat = get_personal_chat(chat_id, current_user, db)
    uploads = db.query(UserUpload).filter(UserUpload.user_id == current_user.id, UserUpload.chat_id == chat.id).all()
    for upload in uploads:
        file_path = resolve_upload_path(upload.stored_filename, base_dir=uploads_dir)
        if file_path.is_file():
            file_path.unlink()
        db.delete(upload)
    db.query(PersonalDocumentHistory).filter(
        PersonalDocumentHistory.user_id == current_user.id,
        PersonalDocumentHistory.chat_id == chat.id,
    ).delete(synchronize_session=False)
    db.delete(chat)
    db.commit()
    return {"message": "Chat deleted", "id": chat_id}


@admin_api.get("/users", response_model=List[AdminUserResponse])
def admin_get_users(db: Session = Depends(get_db)):
    return db.query(User).all()

@admin_api.post("/users", response_model=AdminUserResponse)
def admin_create_user(user_data: AdminUserCreate, request: Request, db: Session = Depends(get_db), current_admin: User = Depends(get_current_admin)):
    current_admin = authorize_current_write(current_admin, db, admin=True)
    from app.core.security import get_password_hash
    existing = db.query(User).filter(User.username == user_data.username).first()
    if existing:
        raise HTTPException(status_code=400, detail="Username already exists")
    if user_data.email and db.query(User).filter(User.email == str(user_data.email)).first():
        raise HTTPException(status_code=400, detail="Email already registered")
    new_user = User(username=user_data.username, email=str(user_data.email) if user_data.email else None,
        hashed_password=get_password_hash(user_data.password), is_admin=user_data.is_admin, is_active=True)
    db.add(new_user)
    db.flush()
    record_admin_success(db, request, resource_id=new_user.id, changes={
        "fields": ["username", "email", "credentials", "is_admin", "is_active"],
        "is_admin": (None, new_user.is_admin), "is_active": (None, True),
    })
    db.commit()
    db.refresh(new_user)
    return new_user

@admin_api.put("/users/{user_id}/status")
def admin_update_user_status(user_id: ResourceId, status_data: UserStatusUpdate, request: Request,
    current_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    current_admin = authorize_current_write(current_admin, db, admin=True)
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == current_admin.id and not status_data.is_active:
        raise HTTPException(status_code=400, detail="You cannot deactivate your own admin account")
    previous_active = user.is_active
    if user.is_active != status_data.is_active:
        user.is_active = status_data.is_active
        user.auth_version += 1
    record_admin_success(db, request, changes={
        "fields": ["is_active"] if previous_active != user.is_active else [],
        "is_active": (previous_active, user.is_active),
    })
    db.commit()
    return {"message": "Status updated successfully"}

@admin_api.put("/users/{user_id}", response_model=AdminUserResponse)
def admin_update_user(user_id: ResourceId, user_data: AdminUserUpdate, request: Request,
    current_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    current_admin = authorize_current_write(current_admin, db, admin=True)
    from app.core.security import get_password_hash, verify_password
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    fields = user_data.model_dump(exclude_unset=True)
    previous_admin = user.is_admin
    changed_fields = []
    if fields.get("username") is not None and fields["username"] != user.username:
        if db.query(User).filter(User.username == fields["username"]).first():
            raise HTTPException(status_code=400, detail="Username already taken")
        user.username = fields["username"]
        changed_fields.append("username")
    if "email" in fields:
        email = str(fields["email"]) if fields["email"] else None
        if email and db.query(User).filter(User.email == email, User.id != user.id).first():
            raise HTTPException(status_code=400, detail="Email already registered")
        if user.email != email:
            changed_fields.append("email")
        user.email = email
    sensitive_change = False
    if fields.get("is_admin") is not None and user.is_admin != fields["is_admin"]:
        if user.id == current_admin.id and not fields["is_admin"]:
            raise HTTPException(status_code=400, detail="You cannot remove your own admin privileges")
        user.is_admin = fields["is_admin"]
        changed_fields.append("is_admin")
        sensitive_change = True
    if fields.get("password") is not None and not verify_password(fields["password"], user.hashed_password):
        user.hashed_password = get_password_hash(fields["password"])
        changed_fields.append("credentials")
        sensitive_change = True
    if sensitive_change:
        user.auth_version += 1
    record_admin_success(db, request, changes={"fields": changed_fields, "is_admin": (previous_admin, user.is_admin)})
    db.commit()
    db.refresh(user)
    return user

@admin_api.delete("/users/{user_id}")
def admin_delete_user(user_id: ResourceId, request: Request, current_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    current_admin = authorize_current_write(current_admin, db, admin=True)
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == current_admin.id:
        raise HTTPException(status_code=400, detail="You cannot delete your own admin account")
    private = db.query(UserUpload).filter(UserUpload.user_id == user.id).all()
    saved = db.query(UserSavedUpload).filter(UserSavedUpload.user_id == user.id).all()
    record_admin_success(db, request)
    for upload in private + saved:
        resolve_upload_path(upload.stored_filename, base_dir=uploads_dir).unlink(missing_ok=True)
        db.delete(upload)
    db.query(PersonalDocumentHistory).filter(PersonalDocumentHistory.user_id == user.id).delete(synchronize_session=False)
    db.query(PersonalDocumentChat).filter(PersonalDocumentChat.user_id == user.id).delete(synchronize_session=False)
    db.delete(user)
    db.commit()
    return {"message": "User deleted successfully"}

@admin_api.get("/documents", response_model=List[DocumentListResponse])
def admin_get_documents(db: Session = Depends(get_db)):
    return db.query(Document).all()

@admin_api.get("/documents/{doc_id}/download")
def admin_download_document(doc_id: ResourceId, db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    path = resolve_upload_path(doc.filename, kind="library", base_dir=uploads_dir)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Document file not found")
    return FileResponse(path, filename=doc.filename, media_type="application/octet-stream")

@admin_api.post("/documents", response_model=DocumentListResponse)
def admin_upload_document(
    request: Request,
    title: str = Form("", max_length=255),
    category: str = Form("General", max_length=100),
    description: str = Form("", max_length=1000),
    file: UploadFile = File(...), db: Session = Depends(get_db),
    current_admin: User = Depends(get_current_admin),
):
    return store_library_document(file, db, uploads_dir, title=title, category=category, description=description, administrator=current_admin, request=request)

@admin_api.delete("/documents/{doc_id}")
def admin_delete_document(doc_id: ResourceId, request: Request, db: Session = Depends(get_db), current_admin: User = Depends(get_current_admin)):
    current_admin = authorize_current_write(current_admin, db, admin=True)
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    record_admin_success(db, request)
    file_path = resolve_upload_path(doc.filename, kind="library", base_dir=uploads_dir)
    if file_path.exists():
        file_path.unlink()
    db.delete(doc)
    bump_scheme_knowledge_revision(db)
    db.commit()
    return {"message": "Document deleted successfully"}

@admin_api.get("/api/admin/audit-logs")
def admin_get_audit_logs(
    limit: int = Query(AUDIT_RETENTION_LIMIT, ge=1, le=AUDIT_RETENTION_LIMIT), before_id: ResourceId | None = None,
    db: Session = Depends(get_db),
):
    prune_audit_events(db)
    db.commit()
    query = db.query(AdminAuditEvent)
    if before_id is not None:
        query = query.filter(AdminAuditEvent.id < before_id)
    events = query.order_by(AdminAuditEvent.id.desc()).limit(limit + 1).all()
    return {"events": [audit_payload(event) for event in events[:limit]],
            "next_before_id": events[limit - 1].id if len(events) > limit else None}


app.include_router(auth_router)
app.include_router(general_assistant_router)
app.include_router(user_api)
app.include_router(admin_api)

# Run the server
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=9000, proxy_headers=False, access_log=False, server_header=False)
