from typing import Optional
from datetime import datetime

from fastapi import APIRouter, HTTPException, Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict, Field
from app.core.database import get_db
from app.core.models import User
from app.core.security import verify_password, get_password_hash, create_access_token, verify_token
from app.core.authorization import lock_account_write, require_account
from app.core.rate_limits import enforce_login_rate_limit, enforce_user_rate_limit
from app.core.api_models import EmailInput, UsernameText
from app.core.captcha import public_config, verify_captcha
from app.core.audit_log import run_admin_login
from app.core.deployment import registration_enabled


# Pydantic models
class UserLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: UsernameText
    password: str = Field(strict=True, min_length=1, max_length=1024)
    captcha_token: str | None = Field(default=None, strict=True, min_length=1, max_length=2048, exclude=True, repr=False)


class UserRegister(UserLogin):
    email: EmailInput = None
    password: str = Field(strict=True, min_length=12, max_length=1024)


class Token(BaseModel):
    access_token: str
    token_type: str
    user_id: int
    is_admin: bool


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    is_admin: bool
    created_at: datetime


class AdminUserResponse(UserResponse):
    email: Optional[str] = None
    is_active: bool


class TokenVerification(BaseModel):
    valid: bool
    username: str
    user_id: int
    is_admin: bool


# Create router
router = APIRouter(prefix="/api/auth", tags=["auth"])
bearer = HTTPBearer(auto_error=False)


def _unauthorized(detail: str = "Invalid or expired token") -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def authenticate_user_token(token: str, db: Session, require_admin: bool = False) -> User:
    """Resolve a token to the current active account and recheck its session version."""
    payload = verify_token(token)
    if not payload:
        raise _unauthorized()
    return require_account(db, int(payload["sub"]), payload["ver"], admin=require_admin)


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    """Accept credentials only through the Authorization: Bearer header."""
    if not credentials:
        raise _unauthorized("Authentication required")
    user = authenticate_user_token(credentials.credentials, db)
    if getattr(request.state, "audit_context", None) is not None:
        request.state.audit_identity = (user.id, user.username)
        request.state.audit_db = db
    enforce_user_rate_limit(request, user)
    return user


def get_current_admin(current_user: User = Depends(get_current_user)) -> User:
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin authorization required")
    return current_user


def create_user_token(user: User) -> str:
    return create_access_token(
        data={"sub": str(user.id), "ver": user.auth_version},
        is_admin=bool(user.is_admin),
    )


def _token_response(user: User) -> dict:
    return {
        "access_token": create_user_token(user),
        "token_type": "bearer",
        "user_id": user.id,
        "is_admin": bool(user.is_admin),
    }


@router.post("/register", response_model=Token)
def register(user_data: UserRegister, request: Request, db: Session = Depends(get_db)):
    """Register a new user"""
    if not registration_enabled():
        raise HTTPException(status_code=403, detail="Public registration is disabled.")
    verify_captcha(request, user_data.captcha_token, action="register")
    # Check if username already exists
    existing_user = db.query(User).filter(User.username == user_data.username).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username already exists"
        )
    
    # Check if email already exists (if provided)
    if user_data.email:
        existing_email = db.query(User).filter(User.email == user_data.email).first()
        if existing_email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered"
            )
    
    # Create new user
    hashed_password = get_password_hash(user_data.password)
    new_user = User(
        username=user_data.username,
        email=user_data.email,
        hashed_password=hashed_password,
        is_admin=False
    )
    
    db.add(new_user)
    db.flush()
    # Freeze the exact account we created before commit expires ORM attributes.
    # A deleted/reused numeric ID must never turn this response into a token for
    # a replacement account. That account has a different session version.
    response = _token_response(new_user)
    db.commit()
    return response


@router.post("/login", response_model=Token)
def login(user_data: UserLogin, request: Request, db: Session = Depends(get_db)):
    """Login user and return token"""
    enforce_login_rate_limit(request, user_data.username)
    verify_captcha(request, user_data.captcha_token, action="login", username=user_data.username)
    return _login(user_data, db)


@router.post("/admin/login", response_model=Token)
def admin_login(user_data: UserLogin, request: Request, db: Session = Depends(get_db)):
    def authenticate():
        enforce_login_rate_limit(request, user_data.username)
        verify_captcha(request, user_data.captcha_token, action="login", username=user_data.username)
        return _login(user_data, db, require_admin=True)
    return run_admin_login(request, db, user_data.username, authenticate)


def _login(user_data: UserLogin, db: Session, require_admin: bool = False):
    # Find user
    user = db.query(User).filter(User.username == user_data.username).first()
    if not user:
        raise _unauthorized("Invalid username or password")
    
    # Verify password
    if not verify_password(user_data.password, user.hashed_password):
        raise _unauthorized("Invalid username or password")
    
    # Check if active
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive"
        )
    
    if require_admin and not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin authorization required")
    return _token_response(user)


@router.get("/captcha-config")
def captcha_config(request: Request):
    return public_config(request)


@router.get("/check-username/{username}")
def check_username(username: UsernameText, db: Session = Depends(get_db)):
    """Check if username exists"""
    user = db.query(User).filter(User.username == username).first()
    return {
        "exists": user is not None,
        "message": "Username already exists" if user else "Username available"
    }


@router.get("/me", response_model=UserResponse)
def get_current_user_info(current_user: User = Depends(get_current_user)):
    return current_user


@router.post("/logout")
def logout(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Revoke every access token previously issued to this account."""
    user_id, version = current_user.id, current_user.auth_version
    lock_account_write(db, user_id)
    current_user = require_account(db, user_id, version)
    current_user.auth_version += 1
    db.commit()
    return {"message": "Signed out from all sessions"}


@router.api_route("/verify-token", methods=["GET", "POST"], response_model=TokenVerification)
def verify_user_token(current_user: User = Depends(get_current_user)):
    return {
        "valid": True,
        "username": current_user.username,
        "user_id": current_user.id,
        "is_admin": bool(current_user.is_admin),
    }


