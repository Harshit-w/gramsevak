import os
from pathlib import Path
from uuid import uuid4
from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker

load_dotenv(Path(__file__).resolve().parents[2] / ".env")
# An explicit URL also lets security tests use an isolated database.
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./gramsevak.db")

# Create engine
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite:") else {},
    echo=False
)

# Session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for models
Base = declarative_base()


def get_db():
    """Dependency for getting database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    """Initialize database tables"""
    Base.metadata.create_all(bind=engine)
    # SQLite create_all does not add columns to tables created by older versions.
    migrations = {
        "users": [("auth_version", "INTEGER NOT NULL DEFAULT 0")],
        "user_uploads": [("chat_id", "INTEGER")],
        "personal_document_history": [("chat_id", "INTEGER")],
        "personal_document_chats": [
            ("is_pinned", "BOOLEAN NOT NULL DEFAULT 0"),
            ("generation", "VARCHAR(32)"),
        ],
        "general_assistant_chats": [("generation", "VARCHAR(32)")],
    }
    with engine.begin() as connection:
        inspector = inspect(connection)
        for table_name, columns in migrations.items():
            existing = {column["name"] for column in inspector.get_columns(table_name)}
            for column_name, column_type in columns:
                if column_name not in existing:
                    connection.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}"))
        # Numeric IDs may be reused by legacy SQLite tables. Give each existing
        # conversation a stable identity without replacing populated generations.
        for table_name in ("personal_document_chats", "general_assistant_chats"):
            row_ids = connection.execute(text(
                f"SELECT id FROM {table_name} WHERE generation IS NULL OR generation = ''"
            )).scalars().all()
            for row_id in row_ids:
                connection.execute(text(
                    f"UPDATE {table_name} SET generation = :generation "
                    "WHERE id = :row_id AND (generation IS NULL OR generation = '')"
                ), {"generation": uuid4().hex, "row_id": row_id})
        # Apply the current retention policy to databases created by older versions.
        from app.core.audit_log import prune_audit_events
        with Session(bind=connection) as db:
            prune_audit_events(db)


def seed_default_admin():
    """Bootstrap only with an explicitly supplied password; never seed a default."""
    from sqlalchemy import select
    from app.core.models import User
    from app.core.security import get_password_hash, verify_password

    db = SessionLocal()
    try:
        admins = db.execute(select(User).where(User.is_admin == True)).scalars().all()
        production = os.getenv("APP_ENV", "development").lower() in {"production", "staging"}
        if production and any(verify_password("admin123", admin.hashed_password) for admin in admins):
            raise RuntimeError("An administrator still uses the legacy default password. Run python -m app.manage_admin before production startup.")
        if not admins:
            password = os.getenv("ADMIN_BOOTSTRAP_PASSWORD", "")
            if not password:
                return
            if len(password) < 12 or password.lower() in {"admin123", "changeme", "change-me"}:
                raise RuntimeError("ADMIN_BOOTSTRAP_PASSWORD must be a unique password of at least 12 characters.")
            default_admin = User(
                username=os.getenv("ADMIN_BOOTSTRAP_USERNAME", "admin"),
                email=os.getenv("ADMIN_BOOTSTRAP_EMAIL") or None,
                hashed_password=get_password_hash(password),
                is_admin=True,
                is_active=True,
            )
            db.add(default_admin)
            from app.core.audit_log import record_maintenance_event
            record_maintenance_event(db, default_admin, source="bootstrap")
            db.commit()
    finally:
        db.close()
