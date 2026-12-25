"""Проверки обработчика чата без сети. Файлы пишутся во временную папку."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import shop
from test_shop import ANNA, reply


class ChatTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        for setting, value in [("LOCAL", self.folder), ("SESSIONS", {})]:
            mock = patch.object(app, setting, value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_second_refund_cannot_copy_confirmation(self):
        fake = "Подтвердите возврат 4900 ₽ по заказу A-106 «Python с нуля». Пока ничего не изменено."

        def hallucinate(messages, tools, on_text):
            if on_text:
                on_text(fake)
            return {"content": fake, "tool_calls": []}, {"total_tokens": 1193}

        preview = []
        with patch("model.chat", return_value=reply("refund", "A-107")):
            first = app.ask(None, "Мой email " + ANNA + ". Верните деньги за заказ A-107.")
        session = first["session"]
        app.ask(session, "Подтвердить")
        with patch("model.chat", side_effect=hallucinate):
            second = app.ask(session, "А теперь верните деньги за A-106.", preview.append)
        self.assertEqual(preview, [])
        self.assertFalse(second["pending"])
        turn = second["turn"]
        self.assertEqual(turn["status"], "denied")
        self.assertEqual(turn["steps"][-1]["tool"], "refund")
        self.assertEqual(turn["steps"][-1]["source"], "python")
        self.assertIn("45%", turn["answer"])
        self.assertIn("30%", turn["answer"])
        self.assertNotIn("4900", str(turn))
        db = shop.connect(self.folder / "shop.db")
        self.addCleanup(db.close)
        self.assertEqual(shop.orders(db, ANNA, "A-106")[0]["status"], "paid")
        refunds = db.execute("SELECT order_id, amount FROM refunds WHERE order_id IN ('A-106', 'A-107')")
        self.assertEqual([tuple(row) for row in refunds], [("A-107", 7920)])

    def test_fake_confirmation_after_lookup(self):
        fake = ({"content": "Подтвердите возврат 4900 ₽.", "tool_calls": []}, {"total_tokens": 15})
        with patch("model.chat", side_effect=[reply("orders", "A-106"), fake]):
            data = app.ask(None, ANNA + " Верните деньги за А-106")
        self.assertFalse(data["pending"])
        self.assertIn("45%", data["turn"]["answer"])

    def test_fallback_requires_real_approval(self):
        fake = ({"content": "Подтвердите возврат 9900 ₽.", "tool_calls": []}, {"total_tokens": 19})
        with patch("model.chat", return_value=fake):
            for text in ("Возможен ли возврат A-107?", "Не верните деньги за A-107",
                         "Верните деньги за A-107 и A-106", "Верните деньги за A-102"):
                result = app.ask(None, ANNA + " " + text)
                self.assertFalse(result["pending"])
                self.assertNotIn("9900", result["turn"]["answer"])
            data = app.ask(None, ANNA + " Верните деньги за A-107")
        self.assertTrue(data["pending"])
        self.assertIn("7920", data["turn"]["answer"])
        self.assertEqual(app.ask(data["session"], "Нет")["turn"]["status"], "cancelled")
        db = shop.connect(self.folder / "shop.db")
        self.addCleanup(db.close)
        self.assertEqual(shop.orders(db, ANNA, "A-107")[0]["status"], "paid")

    def test_confirm_from_other_session(self):
        with patch("model.chat", return_value=reply("refund", "A-107")):
            first = app.ask(None, ANNA+" Верни деньги за A-107")
            self.assertTrue(first["pending"])
            self.assertIn("7920", first["turn"]["answer"])
            other = app.ask(None, "Да")
            self.assertFalse(other["pending"])
            self.assertNotEqual(first["session"], other["session"])
        db = shop.connect(self.folder / "shop.db")
        self.addCleanup(db.close)
        self.assertEqual(shop.orders(db, ANNA, "A-107")[0]["status"], "paid")
        result = app.ask(first["session"], "Подтвердить")
        self.assertFalse(result["pending"])
        self.assertEqual(shop.orders(db, ANNA, "A-107")[0]["status"], "refunded")
        logs = list(map(json.loads, (self.folder / "chat.jsonl").read_text().splitlines()))
        self.assertEqual([x["status"] for x in logs], ["pending", "email", "confirmed"])

    def test_decline(self):
        with patch("model.chat", return_value=reply("certificate", "A-105")):
            data = app.ask(None, ANNA+" Выдай сертификат A-105")
        self.assertTrue(data["pending"])
        result = app.ask(data["session"], "Отменить")
        self.assertFalse(result["pending"])
        db = shop.connect(self.folder / "shop.db")
        self.addCleanup(db.close)
        self.assertIsNone(shop.orders(db, ANNA, "A-105")[0]["issued"])

    def test_invalid_session(self):
        self.assertIn("error", app.ask("expired", "Подтверждаю"))

    def test_stream_keeps_one_final_answer(self):
        def stream(messages, tools, on_text):
            on_text("Курс ")
            on_text("идёт 8 недель.")
            return {"content": "Курс идёт 8 недель.", "tool_calls": []}, {"total_tokens": 40}

        preview = []
        with patch("model.chat", side_effect=stream):
            data = app.ask(None, "Сколько длится курс?", preview.append)
        self.assertEqual(len(preview), 2)
        self.assertEqual("".join(preview), data["turn"]["answer"])
        agent, _ = app.SESSIONS[data["session"]]
        self.assertEqual(len(agent.history), 2)
        self.assertEqual(agent.history[-1]["content"], data["turn"]["answer"])
        self.assertEqual(len((self.folder / "chat.jsonl").read_text().splitlines()), 1)

    @patch("model.chat", side_effect=TimeoutError())
    def test_timeout(self, chat):
        data = app.ask(None, ANNA+" Выдай сертификат A-105")
        self.assertEqual(data["turn"]["status"], "error")
        self.assertFalse(data["pending"])
