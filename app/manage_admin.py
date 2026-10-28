"""Create an administrator or rotate its password without putting secrets in argv."""

import argparse
from getpass import getpass

from app.core.database import SessionLocal, init_db
from app.core.models import User  # Register the user and document tables.
from app.core.general_models import GeneralAssistantChat, GeneralAssistantMessage  # noqa: F401
from app.core.security import get_password_hash, verify_password
from app.core.audit_log import record_maintenance_event


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    args = parser.parse_args()
    password = getpass("New administrator password (at least 12 characters): ")
    if len(password) < 12 or password.lower() in {"admin123", "changeme", "change-me"}:
        parser.error("Use a unique password of at least 12 characters.")
    if password != getpass("Confirm password: "):
        parser.error("Passwords do not match.")
    init_db()
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == args.username).first()
        previous_admin = user.is_admin if user is not None else None
        previous_active = user.is_active if user is not None else None
        credentials_changed = user is None or not verify_password(password, user.hashed_password)
        if user is None:
            user = User(username=args.username, hashed_password=get_password_hash(password), is_admin=True, is_active=True)
            db.add(user)
        else:
            if credentials_changed:
                user.hashed_password = get_password_hash(password)
            user.is_admin = True
            user.is_active = True
            if credentials_changed or not previous_admin or not previous_active:
                user.auth_version += 1
        record_maintenance_event(db, user, source="local-cli", previous_admin=previous_admin,
                                 previous_active=previous_active, credentials_changed=credentials_changed)
        db.commit()
    if credentials_changed or not previous_admin or not previous_active:
        print("Administrator credentials updated. Existing sessions were revoked.")
    else:
        print("Administrator account is unchanged.")


if __name__ == "__main__":
    main()
