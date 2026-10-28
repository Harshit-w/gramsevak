"""Recheck account authorization at database reads and serialized writes."""

from fastapi import HTTPException
from sqlalchemy import exists, false, text
from sqlalchemy.orm import Session

from app.core.models import User


def current_account_condition(user_id: int, auth_version: int):
    """Authorize resource reads against the account state in that SQL statement."""
    if type(user_id) is not int or not 0 < user_id <= 2**63 - 1 or type(auth_version) is not int or auth_version < 0:
        return false()
    return exists().where(
        User.id == user_id,
        User.auth_version == auth_version,
        User.is_active.is_(True),
    ).correlate(None)


def owned_query(db: Session, model, current_user: User):
    user_id, auth_version = current_user.id, current_user.auth_version
    return db.query(model).filter(
        model.user_id == user_id,
        current_account_condition(user_id, auth_version),
    )


def require_account(db: Session, user_id: int, auth_version: int, *, admin: bool = False) -> User:
    """Read current account state instead of trusting a previously loaded object."""
    if type(user_id) is not int or not 0 < user_id <= 2**63 - 1 or type(auth_version) is not int or auth_version < 0:
        raise HTTPException(status_code=401, detail="Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    user = db.query(User).populate_existing().filter(User.id == user_id).first()
    if user is None or user.auth_version != auth_version:
        raise HTTPException(status_code=401, detail="Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    if not user.is_active:
        raise HTTPException(status_code=403, detail="User account is inactive")
    if admin and not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin authorization required")
    return user


def lock_account_write(db: Session, user_id: int | None = None) -> None:
    """Serialize account/ownership checks and changes within the same transaction."""
    connection = db.connection()
    if connection.dialect.name == "sqlite":
        if not connection.connection.driver_connection.in_transaction:
            connection.execute(text("BEGIN IMMEDIATE"))
    elif user_id is not None:
        db.query(User).filter(User.id == user_id).with_for_update().first()
