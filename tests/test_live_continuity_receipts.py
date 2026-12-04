import os
import unittest
from unittest import mock

os.environ.setdefault("TELEGRAM_BOT_TOKEN","123456:test-token")
os.environ["PROACTIVE_ENABLED"]="false"
os.environ["PROACTIVE_BACKGROUND_ENABLED"]="false"
os.environ["GIST_HISTORY_IO_ENABLED"]="false"
os.environ["MEMORY_RECALL_ENABLED"]="false"

import bot
import session_boundary


class LiveContinuityReceipts(unittest.TestCase):
    def setUp(self):
        patches = [
            mock.patch.object(bot,"MEMORY_HUB_URL","https://hub.invalid"),
            mock.patch.object(bot,"MEMORY_HUB_SECRET","test"),
            mock.patch.object(bot,"AI_ID","lucien"),
            mock.patch.object(session_boundary,"STARTS",{}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_existing_window_gets_token_without_prompt(self):
        res=mock.Mock(status_code=200)
        res.json.return_value={"inject_text":"synthetic blue hat","continuity":{"delivery_token":"opaque"}}
        ack_res=mock.Mock()
        ack_res.json.return_value={"acknowledged":True}
        with mock.patch.object(bot.requests,"post",side_effect=[res,ack_res]) as post:
            text,_,receipt=bot._hub_get_context_network("red then",chat_id="123",chat_type="private")
            self.assertIn("blue hat",text)
            self.assertTrue(post.call_args.kwargs["json"]["defer_continuity"])
            self.assertEqual(post.call_count,1)
            self.assertEqual(receipt,{"ai_id":"lucien","chat_id":"123","platform":"telegram",
                                     "chat_type":"private","delivery_token":"opaque"})
            self.assertTrue(bot.hub_ack_continuity(receipt))
            self.assertEqual(post.call_args.kwargs["json"],receipt)

    def test_background_or_public_does_not_request_or_ack_receipt(self):
        res=mock.Mock(status_code=200)
        res.json.return_value={"inject_text":"synthetic","continuity":{"delivery_token":"opaque"}}
        for chat_type,background in [("private",True),("big_group",False),("",False)]:
            with self.subTest(chat_type=chat_type,background=background), mock.patch.object(bot.requests,"post",return_value=res) as post:
                _,_,ack=bot._hub_get_context_network("red",chat_id="123",chat_type=chat_type,background=background)
                self.assertIsNone(ack)
                self.assertFalse(post.call_args.kwargs["json"]["defer_continuity"])
                self.assertEqual(post.call_args.kwargs["json"]["background"],background)

    def test_fresh_background_does_not_fetch_raw(self):
        res=mock.Mock()
        res.json.return_value={"results":[]}
        with mock.patch.object(session_boundary,"STARTS",{"123":100.0}), mock.patch.object(bot.requests,"post") as post, mock.patch.object(bot.requests,"get",return_value=res):
            _,_,ack=bot._hub_get_context_network("red",chat_id="123",chat_type="private",background=True)
            self.assertIsNone(ack)
            post.assert_not_called()

    def test_old_gateway_without_receipt_still_returns_memory(self):
        res=mock.Mock(status_code=200)
        res.json.return_value={"inject_text":"legacy text","continuity":{"last_id":321}}
        with mock.patch.object(bot.requests,"post",return_value=res):
            text,_,ack=bot._hub_get_context_network("red",chat_id="123",chat_type="private")
            self.assertEqual(text,"legacy text")
            self.assertIsNone(ack)

    def test_invalid_receipt_is_not_sent(self):
        with mock.patch.object(bot.requests,"post") as post:
            for change in [{"ai_id":"other"},{"chat_type":"big_group"},{"delivery_token":""},{"delivery_token":"x"*129}]:
                data={"ai_id":"lucien","chat_id":"123","platform":"telegram",
                      "chat_type":"private","delivery_token":"opaque"}
                data.update(change)
                self.assertFalse(bot.hub_ack_continuity(data))
            post.assert_not_called()
