"""Production regressions using temporary data and no real provider credentials."""

import os
import asyncio
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


_storage = TemporaryDirectory(prefix="gramsevak-security-")
_root = Path(_storage.name)
_environment = patch.dict(os.environ, {
    "APP_ENV": "production",
    "ALLOWED_HOSTS": "tests.example",
    "CORS_ORIGINS": "",
    "SECRET_KEY": secrets.token_urlsafe(48),
    "ADMIN_SECRET_KEY": secrets.token_urlsafe(48),
    "DATABASE_URL": "sqlite:///" + (_root / "app.sqlite3").as_posix(),
    "RATE_LIMIT_DB_PATH": str(_root / "limits.sqlite3"),
    "UPLOADS_DIR": str(_root / "uploads"),
    "REGISTRATION_ENABLED": "false",
    "CAPTCHA_ENABLED": "false",
    "GROQ_API_KEY": "",
    "TAVILY_API_KEY": "",
    "NEO4J_URI": "",
    "ADMIN_BOOTSTRAP_PASSWORD": "",
}, clear=True)
_environment.start()
# Never load the developer's real .env while running isolated tests.
_dotenv = patch("dotenv.load_dotenv", return_value=False)
_dotenv.start()

from fastapi.testclient import TestClient
from app.main import app
from app.auth import create_user_token
from app.core.database import Base, engine, SessionLocal
from app.core.models import User, UserSavedUpload
from app.core.rate_limits import RateLimiter, RateLimitSettings, SQLiteRateStore
from app.core.security import get_password_hash, verify_token
from app.core.deployment import registration_enabled, validate_production_settings
from app.core.scheme_store import select_scheme_collection


def tearDownModule():
    engine.dispose()
    _dotenv.stop()
    _environment.stop()
    _storage.cleanup()


class ProductionSecurityTests(unittest.TestCase):
    def setUp(self):
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        # High quotas keep unrelated tests independent; quota enforcement has
        # its own test with a deliberately small store.
        settings = RateLimitSettings(rules={
            group: ((10000, 60),) for group in RateLimitSettings().rules
        })
        app.state.rate_limiter = RateLimiter(SQLiteRateStore(_root / "limits.sqlite3"), settings)
        self.client = TestClient(app, base_url="https://tests.example")
        with SessionLocal() as db:
            self.user = User(username="citizen", hashed_password=get_password_hash("a-test-password-123"), is_admin=False, is_active=True)
            self.other = User(username="other", hashed_password=get_password_hash("another-test-password"), is_admin=False, is_active=True)
            self.admin = User(username="administrator", hashed_password=get_password_hash("admin-test-password-123"), is_admin=True, is_active=True)
            db.add_all([self.user, self.other, self.admin])
            db.flush()
            self.token = create_user_token(self.user)
            self.other_token = create_user_token(self.other)
            self.admin_token = create_user_token(self.admin)
            self.user_id, self.other_id = self.user.id, self.other.id
            db.commit()

    def auth(self, token=None):
        return {"Authorization": "Bearer " + (token or self.token)}

    def test_http_and_unexpected_host_rejected(self):
        self.assertEqual(self.client.get("http://tests.example/health").status_code, 400)
        self.assertEqual(self.client.get("https://evil.example/health").status_code, 400)
        self.assertEqual(self.client.get("http://tests.example/health", headers={"X-Forwarded-Proto": "https"}).status_code, 400)

    def test_production_headers_and_disabled_docs(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("max-age=31536000", response.headers["strict-transport-security"])
        self.assertIn("script-src-attr 'none'", response.headers["content-security-policy"])
        for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_private_apis_require_bearer_header(self):
        for path in ("/api/documents/library", "/api/personal-document/chats", "/api/general-assistant/chats", "/users", "/documents"):
            self.assertEqual(self.client.get(path).status_code, 401, path)
        self.assertEqual(self.client.get("/api/auth/me", params={"token": self.token}).status_code, 401)

    def test_citizen_cannot_administer_users(self):
        self.assertEqual(self.client.get("/users", headers=self.auth()).status_code, 403)
        self.assertEqual(self.client.get("/users", headers=self.auth(self.admin_token)).status_code, 200)

    def test_public_registration_disabled_by_default(self):
        with patch.dict(os.environ, {"REGISTRATION_ENABLED": "false"}):
            response = self.client.post("/api/auth/register", json={"username": "attacker", "password": "a-long-test-password"})
        self.assertEqual(response.status_code, 403)

    def test_registration_cannot_assign_admin(self):
        response = self.client.post("/api/auth/register", json={"username": "attacker", "password": "a-long-test-password", "is_admin": True})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("a-long-test-password", response.text)

    def test_revoked_token_cannot_read_private_data(self):
        self.assertEqual(self.client.post("/api/auth/logout", headers=self.auth()).status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=self.auth()).status_code, 401)

    def test_tampered_jwt_rejected(self):
        head, payload, signature = self.token.split(".")
        altered = ("A" if signature[0] != "A" else "B") + signature[1:]
        self.assertIsNone(verify_token(".".join((head, payload, altered))))

    def test_account_deactivation_revokes_access(self):
        response = self.client.put(f"/users/{self.user_id}/status", headers=self.auth(self.admin_token), json={"is_active": False})
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.client.get("/api/auth/me", headers=self.auth()).status_code, (401, 403))

    def test_private_download_is_owner_only(self):
        filename = "private-test.txt"
        directory = _root / "uploads" / "private"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / filename).write_text("private citizen data", encoding="utf-8")
        with SessionLocal() as db:
            db.add(UserSavedUpload(user_id=self.user_id, stored_filename=filename, original_filename="test.txt"))
            db.commit()
        path = "/data/uploads/" + filename
        self.assertEqual(self.client.get(path, headers=self.auth(self.other_token)).status_code, 404)
        self.assertEqual(self.client.get(path, headers=self.auth(self.admin_token)).status_code, 404)
        self.assertEqual(self.client.get(path, headers=self.auth()).status_code, 200)

    def test_other_users_cannot_read_or_delete_chat(self):
        created = self.client.post("/api/general-assistant/chats", headers=self.auth())
        self.assertEqual(created.status_code, 201)
        path = f'/api/general-assistant/chats/{created.json()["id"]}'
        self.assertEqual(self.client.get(path + "/messages", headers=self.auth(self.other_token)).status_code, 404)
        self.assertEqual(self.client.delete(path, headers=self.auth(self.other_token)).status_code, 404)
        self.assertEqual(self.client.get(path + "/messages", headers=self.auth()).status_code, 200)

    def test_streaming_cache_uses_verified_account_and_chat_identity(self):
        created = self.client.post("/api/general-assistant/chats", headers=self.auth())
        self.assertEqual(created.status_code, 201)
        chat_id = created.json()["id"]
        with patch("app.general_assistant.stream_general_reply", return_value=iter([
            {"type": "complete", "content": "Synthetic test answer", "timings": {}},
        ])) as generate:
            response = self.client.post(f"/api/general-assistant/chats/{chat_id}/messages",
                                       headers=self.auth(), json={"message": "Synthetic question", "stream": True})
        self.assertEqual(response.status_code, 200)
        self.assertIn('"type": "done"', response.text)
        self.assertEqual(generate.call_args.kwargs["user_id"], self.user_id)
        self.assertIsInstance(generate.call_args.kwargs["auth_version"], int)
        scope = generate.call_args.kwargs["cache_scope"]
        self.assertEqual(scope[0], chat_id)
        self.assertIsInstance(scope[1], str)
        self.assertEqual(len(scope[1]), 32)

    def test_body_limit_rejects_oversized_credentials(self):
        response = self.client.post("/api/auth/login", content=b"x" * 9000, headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)

    def test_invalid_upload_not_retained(self):
        response = self.client.post("/api/documents/upload", headers=self.auth(), files={"file": ("fake.pdf", b"<script>evil</script>", "application/pdf")})
        self.assertEqual(response.status_code, 400)
        with SessionLocal() as db:
            self.assertEqual(db.query(UserSavedUpload).count(), 0)
        self.assertFalse(list((_root / "uploads").rglob("*.upload")))

    def test_login_is_rate_limited(self):
        settings = RateLimitSettings(rules={**RateLimitSettings().rules, "login_ip": ((1, 60),)})
        with TemporaryDirectory() as directory:
            app.state.rate_limiter = RateLimiter(SQLiteRateStore(Path(directory) / "limits.sqlite3"), settings)
            payload = {"username": "unknown", "password": "incorrect"}
            self.assertEqual(self.client.post("/api/auth/login", json=payload).status_code, 401)
            denied = self.client.post("/api/auth/login", json=payload)
            self.assertEqual(denied.status_code, 429)
            self.assertIn("retry-after", denied.headers)


class DeploymentConfigurationTests(unittest.TestCase):
    def test_missing_production_retrieval_prevents_startup(self):
        from app.core.scheme_startup import scheme_assistant_lifespan
        async def start():
            async with scheme_assistant_lifespan(SimpleNamespace(state=SimpleNamespace())):
                self.fail("Unavailable production retrieval must not start")
        with patch("app.core.scheme_startup._preload_scheme_assistant", return_value={"vector_ready": False}):
            with self.assertRaises(RuntimeError):
                asyncio.run(start())

    def test_ready_production_retrieval_allows_startup(self):
        from app.core.scheme_startup import scheme_assistant_lifespan
        async def start():
            instance = SimpleNamespace(state=SimpleNamespace())
            async with scheme_assistant_lifespan(instance):
                self.assertTrue(instance.state.scheme_assistant_startup["vector_ready"])
        with patch("app.core.scheme_startup._preload_scheme_assistant", return_value={"vector_ready": True}):
            asyncio.run(start())

    def test_production_signup_requires_captcha(self):
        with patch.dict(os.environ, {"REGISTRATION_ENABLED": "true", "CAPTCHA_ENABLED": "false"}):
            with self.assertRaises(RuntimeError):
                validate_production_settings()

    def test_production_default_disables_registration(self):
        with patch.dict(os.environ):
            os.environ.pop("REGISTRATION_ENABLED", None)
            self.assertFalse(registration_enabled())

    def test_neo4j_requires_verified_tls(self):
        for uri in ("bolt://db:7687", "neo4j+ssc://db:7687"):
            with patch.dict(os.environ, {"NEO4J_URI": uri}):
                with self.assertRaises(RuntimeError):
                    validate_production_settings()

    def test_stored_model_code_is_refused_without_loading_it(self):
        collection = SimpleNamespace(_model=SimpleNamespace(configuration_json={
            "embedding_function": {"type": "known", "name": "sentence_transformer", "config": {"kwargs": {"trust_remote_code": True}}},
        }, serialized_schema=None))
        client = Mock()
        client.get_collection.return_value = collection
        with self.assertRaises(ValueError):
            select_scheme_collection(client, "schemes")
        client.get_collection.assert_called_once_with(name="schemes", embedding_function=None)

    def test_default_external_embeddings_remain_usable(self):
        collection = Mock()
        collection._model = SimpleNamespace(configuration_json={"embedding_function": {"type": "known", "name": "default", "config": {}}}, serialized_schema=None)
        collection.count.return_value = 4
        client = Mock()
        client.get_collection.return_value = collection
        self.assertIs(select_scheme_collection(client, "schemes"), collection)

    def test_non_executable_unknown_schema_is_accepted(self):
        collection = Mock()
        collection._model = SimpleNamespace(configuration_json={}, serialized_schema={
            "embedding_function": {"type": "unknown"},
        })
        collection.count.return_value = 4
        client = Mock()
        client.get_collection.return_value = collection
        self.assertIs(select_scheme_collection(client, "schemes"), collection)


if __name__ == "__main__":
    unittest.main()
