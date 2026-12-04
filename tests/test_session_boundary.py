import os
import unittest
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:test-token")
for flag in ("PROACTIVE_ENABLED", "PROACTIVE_BACKGROUND_ENABLED", "GIST_HISTORY_IO_ENABLED", "MEMORY_RECALL_ENABLED"):
    os.environ[flag] = "false"

import bot
import cross_window
import session_boundary as boundary


class FreshSessionTest(unittest.TestCase):
    def setUp(self):
        self.cutoff = boundary.timestamp("2026-10-27T02:00:00Z")
        patch = mock.patch.object(boundary, "STARTS", {"123": self.cutoff, "-456": self.cutoff})
        patch.start()
        self.addCleanup(patch.stop)

    def event(self, text, stamp, cid="123"):
        return {"role": "user", "chat_id": cid, "created_at": stamp,
                "content": text, "raw_text": text}

    def test_cutoff_retains_new_and_excludes_old_or_undated(self):
        events = [self.event("old", "2026-10-26T12:00:00Z"),
                  self.event("unknown", ""), self.event("naive", "2026-10-28T12:00:00"),
                  self.event("new", "2026-10-27T02:00:00Z")]
        self.assertEqual([e["content"] for e in boundary.filter_events(events)], ["new"])
        self.assertEqual(len(events), 4)
        self.assertEqual(boundary.filter_events(events, "other"), events)

    def test_final_prompt_filters_hub_restored_records(self):
        events = [self.event("OLD_SENTINEL", "2026-10-26T12:00:00Z"),
                  self.event("NEW_SENTINEL", "2026-10-27T03:00:00Z")]
        text = str(bot.build_model_messages(events))
        self.assertNotIn("OLD_SENTINEL", text)
        self.assertIn("NEW_SENTINEL", text)

    def test_cross_window_restored_with_existing_privacy(self):
        self.assertTrue(cross_window.permitted("123", "-456", {"-456"}, "123"))
        self.assertTrue(cross_window.permitted("-789", "123", {"-456"}, "123"))
        self.assertFalse(cross_window.permitted("-456", "-789", {"-456"}, "123"))
        self.assertTrue(cross_window.permitted("-789", "-987", set(), "123"))

    def test_cross_window_filters_source_and_destination_even_cached_legacy_rows(self):
        context = cross_window.CrossWindowContext()
        old = self.event("OLD_SENTINEL", "2026-10-27T01:00:00Z", "-789")
        new = self.event("NEW_SENTINEL", "2026-10-27T03:00:00Z", "-789")
        del old["chat_id"]
        del new["chat_id"]
        def render(events, **kwargs):
            return [{"content": e["content"]} for e in events]
        with mock.patch.object(cross_window.time, "time", return_value=self.cutoff + 7200):
            for source, destination in (("-789", "123"), ("-456", "123"), ("-456", "-999")):
                context.cache = {(source, ""): [old, new]}
                text = context.build(destination, {}, private_chats={"-456", "-999"},
                                     ceci_id="123", render=render)
                self.assertNotIn("OLD_SENTINEL", text)
                self.assertIn("NEW_SENTINEL", text)

    def test_fresh_paths_do_not_read_or_overwrite_remote_archives(self):
        with mock.patch.object(bot.requests, "get") as get, \
                mock.patch.object(bot.requests, "post") as post, \
                mock.patch.object(bot.requests, "patch") as patch, \
                mock.patch.object(bot, "GIST_HISTORY_IO_ENABLED", True), \
                mock.patch.object(bot, "HISTORY_CACHE", {}):
            self.assertEqual(bot.load_history("123"), [])
            bot.save_history([], "123", force=True)
            get.assert_not_called()
            post.assert_not_called()
            patch.assert_not_called()

    def test_memory_only_recall_keeps_only_narrow_cross_platform_raw_context(self):
        memory_response = mock.Mock()
        memory_response.json.return_value = {
            "results": [{"content": "KEPT_MEMORY", "source_context": "OLD_RAW"},
                        {"content": "INACTIVE", "status": "deleted"}],
            "inject_text": "OLD_GATEWAY", "recent_turns": "OLD_RAW"}
        continuity_response = mock.Mock()
        continuity_response.json.return_value = {
            "inject_text": "CROSS_PLATFORM_RAW",
            "continuity": {"platform": "aionshome", "last_id": 321},
        }
        ack_response = mock.Mock()
        ack_response.json.return_value = {"acknowledged": True}
        with mock.patch.object(bot.requests, "get", return_value=memory_response) as get, \
                mock.patch.object(bot.requests, "post", side_effect=[continuity_response, ack_response]) as post, \
                mock.patch.object(bot, "MEMORY_HUB_URL", "https://hub.invalid"), \
                mock.patch.object(bot, "MEMORY_HUB_SECRET", "test"), \
                mock.patch.object(bot, "AI_ID", "lucien"):
            text, _, ack = bot.hub_get_context(
                "hello", chat_id="123", chat_type="private", include_ack=True
            )
            self.assertIn("KEPT_MEMORY", text)
            self.assertIn("CROSS_PLATFORM_RAW", text)
            self.assertNotIn("OLD_", text)
            self.assertNotIn("INACTIVE", text)
            self.assertEqual(get.call_args.kwargs["params"]["ai_id"], "lucien")
            self.assertTrue(get.call_args.args[0].endswith("/api/memory/recall"))
            self.assertEqual(len(post.call_args_list), 1)
            continuity_call = post.call_args_list[0]
            self.assertTrue(continuity_call.args[0].endswith("/api/gateway/continuity"))
            payload = continuity_call.kwargs["json"]
            self.assertEqual(payload["ai_id"], "lucien")
            self.assertEqual(payload["chat_id"], "123")
            self.assertEqual(payload["chat_type"], "private")
            self.assertEqual(payload["platform"], "telegram")
            self.assertEqual(payload["boundary_after"], self.cutoff)
            self.assertEqual(continuity_call.kwargs["timeout"], (1, 2))
            self.assertEqual(get.call_args.kwargs["timeout"], (1, 2))
            self.assertEqual(ack, {
                "ai_id": "lucien", "chat_id": "123", "platform": "telegram", "last_id": 321,
            })
            self.assertTrue(bot.hub_ack_continuity(ack))
            self.assertEqual(len(post.call_args_list), 2)
            ack_call = post.call_args_list[1]
            self.assertTrue(ack_call.args[0].endswith("/api/gateway/continuity/ack"))
            self.assertEqual(ack_call.kwargs["json"], ack)
            self.assertEqual(ack_call.kwargs["timeout"], (0.5, 1))

    def test_fresh_session_can_use_raw_continuity_without_any_memory_object(self):
        memory_response = mock.Mock()
        memory_response.json.return_value = {"results": []}
        continuity_response = mock.Mock()
        continuity_response.json.return_value = {"inject_text": "CROSS_PLATFORM_ONLY"}
        with mock.patch.object(bot.requests, "get", return_value=memory_response), \
                mock.patch.object(bot.requests, "post", return_value=continuity_response), \
                mock.patch.object(bot, "MEMORY_HUB_URL", "https://hub.invalid"), \
                mock.patch.object(bot, "MEMORY_HUB_SECRET", "test"), \
                mock.patch.object(bot, "AI_ID", "lucien"):
            text, _ = bot.hub_get_context("hello", chat_id="123", chat_type="private")
            self.assertIn("CROSS_PLATFORM_ONLY", text)

    def test_fresh_session_continuity_failure_does_not_drop_long_term_memory(self):
        memory_response = mock.Mock()
        memory_response.json.return_value = {"results": [{"content": "KEPT_MEMORY"}]}
        with mock.patch.object(bot.requests, "get", return_value=memory_response), \
                mock.patch.object(bot.requests, "post", side_effect=RuntimeError("continuity unavailable")), \
                mock.patch.object(bot, "MEMORY_HUB_URL", "https://hub.invalid"), \
                mock.patch.object(bot, "MEMORY_HUB_SECRET", "test"), \
                mock.patch.object(bot, "AI_ID", "lucien"):
            text, _ = bot.hub_get_context("hello", chat_id="123", chat_type="private")
            self.assertIn("KEPT_MEMORY", text)
            self.assertNotIn("CROSS_PLATFORM", text)

    def test_continuity_ack_failure_keeps_the_received_context(self):
        memory_response = mock.Mock()
        memory_response.json.return_value = {"results": []}
        continuity_response = mock.Mock()
        continuity_response.json.return_value = {
            "inject_text": "CROSS_PLATFORM_DELIVERED",
            "continuity": {"last_id": 987},
        }
        with mock.patch.object(
                bot.requests, "post",
                side_effect=[continuity_response, RuntimeError("ack lost")]) as post, \
                mock.patch.object(bot.requests, "get", return_value=memory_response), \
                mock.patch.object(bot, "MEMORY_HUB_URL", "https://hub.invalid"), \
                mock.patch.object(bot, "MEMORY_HUB_SECRET", "test"), \
                mock.patch.object(bot, "AI_ID", "lucien"):
            text, _, ack = bot.hub_get_context(
                "hello", chat_id="123", chat_type="private", include_ack=True
            )
            self.assertIn("CROSS_PLATFORM_DELIVERED", text)
            self.assertEqual(len(post.call_args_list), 1)
            self.assertFalse(bot.hub_ack_continuity(ack))
            self.assertEqual(len(post.call_args_list), 2)
            self.assertTrue(post.call_args_list[1].args[0].endswith("/api/gateway/continuity/ack"))

    def test_normal_gateway_context_identifies_telegram_platform(self):
        response = mock.Mock(status_code=200)
        response.json.return_value = {"inject_text": "NORMAL_CONTEXT"}
        with mock.patch.object(boundary, "STARTS", {}), \
                mock.patch.object(bot.requests, "post", return_value=response) as post, \
                mock.patch.object(bot, "MEMORY_HUB_URL", "https://hub.invalid"), \
                mock.patch.object(bot, "MEMORY_HUB_SECRET", "test"), \
                mock.patch.object(bot, "AI_ID", "lucien"):
            text, _, ack = bot._hub_get_context_network("hello", chat_id="123", chat_type="private")
            self.assertIn("NORMAL_CONTEXT", text)
            self.assertIsNone(ack)
            self.assertEqual(post.call_args.kwargs["json"]["platform"], "telegram")

    def test_gist_core_available_without_old_conversation_summaries(self):
        response = mock.Mock(status_code=200)
        response.json.return_value = {"files": {"memory.json": {"content":
            '{"core":{"identity":"CORE_IDENTITY"},"rolling_7days":"OLD_ROLLING",'
            '"summaries_123":[{"content":"OLD_SUMMARY"}]}'}}}
        with mock.patch.object(bot.requests, "get", return_value=response), \
                mock.patch.object(bot, "MEMORY_URL", "https://gist.github.com/test"), \
                mock.patch.object(bot, "GIST_TOKEN", "test"):
            text = bot.fetch_memory("123")
            self.assertIn("CORE_IDENTITY", text)
            self.assertNotIn("OLD_", text)

    def test_proactive_generation_uses_fresh_context_and_existing_completion_guard(self):
        with mock.patch.object(bot, "load_history", return_value=[]) as load, \
                mock.patch.object(bot, "fetch_memory", return_value="CORE_IDENTITY"), \
                mock.patch.object(bot, "hub_get_context", return_value=("KEPT_MEMORY", "", None)), \
                mock.patch.object(bot, "_call_ai_simple", return_value="Hello again.") as call, \
                mock.patch.object(bot, "_proactive_text_complete", return_value=True):
            self.assertEqual(bot.generate_moment_text("123"), "Hello again.")
            load.assert_called_once_with("123")
            self.assertIn("KEPT_MEMORY", call.call_args.args[0])

    def test_proactive_never_acknowledges_live_continuity(self):
        ack = {"ai_id": "lucien", "chat_id": "123", "platform": "telegram", "last_id": 321}
        order = []

        def generate(*args, **kwargs):
            order.append("model")
            return "Hello again."

        def acknowledge(metadata):
            order.append("ack")
            self.assertEqual(metadata, ack)
            return True

        with mock.patch.object(bot, "load_history", return_value=[]), \
                mock.patch.object(bot, "fetch_memory", return_value="CORE_IDENTITY"), \
                mock.patch.object(bot, "hub_get_context", return_value=("KEPT_MEMORY", "", ack)) as recall, \
                mock.patch.object(bot, "_call_ai_simple", side_effect=generate), \
                mock.patch.object(bot, "hub_ack_continuity", side_effect=acknowledge), \
                mock.patch.object(bot, "_proactive_text_complete", return_value=True):
            self.assertEqual(bot.generate_moment_text("123"), "Hello again.")
        self.assertEqual(order, ["model"])
        self.assertTrue(recall.call_args.kwargs["background"])

    def test_proactive_continuity_is_not_acknowledged_when_model_fails(self):
        ack = {"ai_id": "lucien", "chat_id": "123", "platform": "telegram", "last_id": 321}
        with mock.patch.object(bot, "load_history", return_value=[]), \
                mock.patch.object(bot, "fetch_memory", return_value="CORE_IDENTITY"), \
                mock.patch.object(bot, "hub_get_context", return_value=("KEPT_MEMORY", "", ack)), \
                mock.patch.object(bot, "_call_ai_simple", return_value=None), \
                mock.patch.object(bot, "hub_ack_continuity") as acknowledge:
            self.assertEqual(bot.generate_moment_text("123"), "")
        acknowledge.assert_not_called()

    def test_configuration_is_explicit_and_timezone_aware(self):
        with mock.patch.dict(os.environ, {"FRESH_SESSION_STARTS": '{"123":"2026-10-27T10:00:00+08:00"}'}):
            self.assertEqual(boundary.load_starts(), {"123": self.cutoff})
        for raw in ('[]', '{"123":"yesterday"}', '{"123":"2026-10-27T10:00:00"}'):
            with mock.patch.dict(os.environ, {"FRESH_SESSION_STARTS": raw}):
                with self.assertRaises(ValueError):
                    boundary.load_starts()



    def test_fresh_session_untrusted_group_skips_private_memory_and_continuity(self):
        with mock.patch.object(bot.requests, "get") as get:
            with mock.patch.object(bot.requests, "post") as post:
                with mock.patch.object(bot, "MEMORY_HUB_URL", "https://hub.invalid"):
                    with mock.patch.object(bot, "MEMORY_HUB_SECRET", "test"):
                        with mock.patch.object(bot, "AI_ID", "lucien"):
                            text, _ = bot.hub_get_context("hello", chat_id="-456", chat_type="big_group")
        self.assertIsNone(text)
        get.assert_not_called()
        post.assert_not_called()

    def test_fresh_session_small_group_can_use_private_continuity(self):
        response = mock.Mock()
        response.json.return_value = {"inject_text": "PRIVATE_GROUP_CONTINUITY"}
        with mock.patch.object(bot.requests, "post", return_value=response) as post:
            with mock.patch.object(bot.requests, "get") as get:
                with mock.patch.object(bot, "MEMORY_HUB_URL", "https://hub.invalid"):
                    with mock.patch.object(bot, "MEMORY_HUB_SECRET", "test"):
                        with mock.patch.object(bot, "AI_ID", "lucien"):
                            text, _ = bot.hub_get_context("hello", chat_id="-456", chat_type="small_group")
        self.assertIn("PRIVATE_GROUP_CONTINUITY", text)
        self.assertTrue(post.call_args.args[0].endswith("/api/gateway/continuity"))
        self.assertEqual(post.call_args.kwargs["json"]["chat_type"], "small_group")
        get.assert_called_once()
