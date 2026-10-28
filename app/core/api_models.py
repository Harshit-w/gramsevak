"""Explicit allowlists for administrator-writable account fields."""

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, StrictBool

from app.core.input_validation import validate_optional_email, validate_question, validate_username


# IDs come from the database; callers may select a resource, never create one by
# supplying an invalid/falsy ID or a number SQLite cannot represent.
MAX_RESOURCE_ID = 2**63 - 1
ResourceId = Annotated[int, Field(gt=0, le=MAX_RESOURCE_ID)]
JsonResourceId = Annotated[int, Field(strict=True, gt=0, le=MAX_RESOURCE_ID)]
UsernameText = Annotated[str, BeforeValidator(validate_username), Field(min_length=1, max_length=255)]
EmailInput = Annotated[Annotated[EmailStr, Field(max_length=255)] | None, BeforeValidator(validate_optional_email)]
QuestionText = Annotated[str, BeforeValidator(validate_question), Field(min_length=1, max_length=8000)]


class AdminUserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: UsernameText
    email: EmailInput = None
    password: str = Field(strict=True, min_length=12, max_length=1024)
    is_admin: StrictBool = False


class AdminUserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: UsernameText | None = None
    email: EmailInput = None
    password: str | None = Field(default=None, strict=True, min_length=12, max_length=1024)
    is_admin: StrictBool | None = None


class UserStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_active: StrictBool
