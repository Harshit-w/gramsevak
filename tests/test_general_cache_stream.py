"""Redis integration contracts without API calls or real account changes."""

import os
import unittest
from unittest.mock import Mock, patch

with patch("dotenv.load_dotenv", return_value=False):
    from app.core import general_cache as cache
    from app.core import general_llm as service


class StreamingCacheTests(unittest.TestCase):
    def setUp(self):
        self.messages = [{"role": "user", "content": "A test question"}]
        self.identity = {"user_id": 42, "auth_version": 3, "cache_scope": (7, "conversation-generation")}
        self.prepared = ([], [{"role": "user", "content": "fresh evidence"}], "test prompt")

    def test_cache_hit_still_checks_fresh_evidence_and_skips_llm(self):
        with patch.object(service, "_prepare", return_value=self.prepared) as prepare, \
             patch.object(service, "read_cached_general_reply", return_value={"content": "cached answer"}), \
             patch.object(service, "_stream_content") as generate, \
             patch.object(service, "publish_streamed_general_reply") as publish:
            events = list(service.stream_general_reply(self.messages, **self.identity))
        prepare.assert_called_once()
        generate.assert_not_called()
        publish.assert_not_called()
        self.assertEqual(events[-1]["content"], "cached answer")
        self.assertTrue(events[-1]["timings"]["cache_hit"])
        self.assertEqual(events[-1]["timings"]["llm_seconds"], 0.0)

    def test_cache_miss_preserves_incremental_drafts_and_publishes_completed_answer(self):
        with patch.object(service, "_prepare", return_value=self.prepared), \
             patch.object(service, "read_cached_general_reply", return_value=None), \
             patch.object(service, "_stream_content", return_value=iter(["partial", "full answer"])), \
             patch.object(service, "_with_citations", side_effect=lambda answer, sources: answer), \
             patch.object(service, "publish_streamed_general_reply") as publish:
            events = list(service.stream_general_reply(self.messages, **self.identity))
        self.assertEqual([e["content"] for e in events if e["type"] == "draft"], ["partial", "full answer"])
        self.assertEqual(events[-1]["type"], "complete")
        parts, value = publish.call_args.args
        self.assertEqual(parts[1], ("private-chat", 42, 3, (7, "conversation-generation")))
        self.assertEqual(value["content"], "full answer")

    def test_failed_stream_is_not_cached(self):
        def fail(*args):
            yield "partial"
            raise RuntimeError("simulated provider interruption")
        with patch.object(service, "_prepare", return_value=self.prepared), \
             patch.object(service, "read_cached_general_reply", return_value=None), \
             patch.object(service, "_stream_content", side_effect=fail), \
             patch.object(service, "publish_streamed_general_reply") as publish:
            with self.assertRaises(service.GeneralAssistantServiceError):
                list(service.stream_general_reply(self.messages, **self.identity))
        publish.assert_not_called()

    def test_cancelled_stream_is_not_cached(self):
        with patch.object(service, "_prepare", return_value=self.prepared), \
             patch.object(service, "read_cached_general_reply", return_value=None), \
             patch.object(service, "_stream_content", return_value=iter(["partial", "complete"])), \
             patch.object(service, "publish_streamed_general_reply") as publish:
            events = service.stream_general_reply(self.messages, **self.identity)
            while next(events)["type"] != "draft":
                pass
            events.close()
        publish.assert_not_called()

    def test_first_question_separates_accounts_sessions_chats_and_evidence(self):
        def parts(user=42, version=3, chat=(7, "generation"), evidence="evidence"):
            return service._reply_cache_parts(user, version, chat, "prompt", [evidence], "en")
        keys = {cache._cache_key(value) for value in [
            parts(), parts(user=43), parts(version=4), parts(chat=(8, "generation")),
            parts(chat=(7, "replacement")), parts(evidence="new evidence"),
        ]}
        self.assertEqual(len(keys), 6)
        self.assertIsNone(parts(user=None))
        self.assertIsNone(parts(user=True))
        self.assertIsNone(parts(version=-1))
        for key in keys:
            self.assertRegex(key, r"^gramsevak:general:groq-web:v3:[0-9a-f]{64}$")


class RedisFailureTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "GENERAL_CACHE_ENABLED": "true", "GENERAL_REDIS_URL": "redis://cache:6379/0",
            "GENERAL_CACHE_TTL_SECONDS": "300",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_read_outage_is_a_cache_miss(self):
        with patch.object(cache, "_redis_client", side_effect=OSError("unreachable")):
            self.assertIsNone(cache.read_cached_general_reply(("test",)))

    def test_publish_outage_does_not_fail_an_answer(self):
        with patch.object(cache, "_redis_client", side_effect=OSError("unreachable")):
            self.assertFalse(cache.publish_streamed_general_reply(("test",), {
                "content": "valid answer", "provider": "groq", "mode": "web", "cacheable": True,
            }))

    def test_disabled_cache_does_not_connect(self):
        with patch.dict(os.environ, {"GENERAL_CACHE_ENABLED": "false"}), \
             patch.object(cache, "_redis_client") as client:
            self.assertIsNone(cache.read_cached_general_reply(("test",)))
            self.assertFalse(cache.publish_streamed_general_reply(("test",), {}))
        client.assert_not_called()

    def test_invalid_or_failed_answers_are_not_published(self):
        with patch.object(cache, "_redis_client") as client:
            self.assertFalse(cache.publish_streamed_general_reply(("test",), {"content": "error"}))
        client.assert_not_called()

    def test_publish_does_not_wait_for_another_writer(self):
        client = Mock()
        client.set.return_value = False
        with patch.object(cache, "_redis_client", return_value=client), \
             patch.object(cache, "_finish_lease") as finish:
            self.assertFalse(cache.publish_streamed_general_reply(("test",), {
                "content": "answer", "provider": "groq", "mode": "web", "cacheable": True,
            }))
        finish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
