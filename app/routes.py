from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from app.auth import get_current_user
from typing import List
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.core.models import Document, User
from app.core.api_models import QuestionText
from app.core.query_cache import cached_scheme_query, scheme_knowledge_revision
from datetime import datetime

router = APIRouter(prefix="/api", tags=["schemes"], dependencies=[Depends(get_current_user)])


class DocumentListResponse(BaseModel):
    id: int
    title: str
    description: str
    filename: str
    category: str
    created_at: datetime

    class Config:
        from_attributes = True


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: QuestionText
    language: str = Field(default="auto", pattern="^(en|hi|auto)$")
    use_keyword_search: StrictBool = False


@router.post("/query")
def query_api(q: Query, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """
    Query endpoint for scheme information.
    
    Uses Multi-Agent LangGraph workflow by default (vector + graph RAG).
    Set use_keyword_search=True to fall back to keyword search only.
    
    Args:
        q: Query object with 'query' string field and optional 'language' and 'use_keyword_search' fields
        
    Returns:
        dict: Response with query, route, context, and final_answer
        
    Raises:
        HTTPException: If query is empty or processing fails
    """
    try:
        if not q.query or not isinstance(q.query, str):
            raise HTTPException(status_code=400, detail="Query must be a non-empty string")
        
        q.query = q.query.strip()
        if not q.query:
            raise HTTPException(status_code=400, detail="Query cannot be empty")
        
        # Pass language preference to workflow
        # use_langgraph = not q.use_keyword_search (True by default unless explicitly disabled)
        result = cached_scheme_query(
            q.query, q.language, use_langgraph=not q.use_keyword_search,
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
