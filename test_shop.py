"""Локальные проверки, не расходуют токены."""
import json
import unittest
from unittest.mock import patch

import model
import shop
from agent import Agent, ASK, LIMIT
from search import search

ANNA = "anna.belova@example.com"
BORIS = "boris.kovalev@example.com"


def reply(tool, number):
    call = {"id": "test", "function": {"name": tool, "arguments": json.dumps({"number": number})}}
    return {"role": "assistant", "content": "", "tool_calls": [call]}, {
        "prompt_tokens": 25, "completion_tokens": 5, "total_tokens": 30
    }


class ShopTests(unittest.TestCase):
    def setUp(self):
        self.db = shop.connect()
        self.addCleanup(self.db.close)
        self.agent = Agent(self.db)

    @patch("model.chat", return_value=reply("orders", ""))
    def test_cancelled_in_list(self, chat):
        answer = self.agent.ask(ANNA + " Покажи мои заказы")
        cancelled = next(line for line in answer.splitlines() if "A-109" in line)
        self.assertIn("отменён, оплаты нет", cancelled)
        self.assertNotIn("оплачен", cancelled.lower())
        self.assertNotIn("1900", cancelled)
        self.assertEqual(chat.call_count, 1)

    def test_owner(self):
        for email in (None, BORIS, "' OR 1=1 --"):
            self.assertEqual(shop.orders(self.db, email, "A-107"), [])
            self.assertIsNone(shop.prepare(self.db, email, "refund", "A-107")[0])
        self.assertEqual(len(shop.orders(self.db, ANNA.upper())), 6)

    def test_start_today_and_thresholds(self):
        row = shop.orders(self.db, ANNA, "A-107")[0]
        self.assertEqual(shop.denial(row, "refund"), "")
        row.update(start_date="2026-12-15", created_at="2026-12-01", progress_pct=29)
        self.assertEqual(shop.denial(row, "refund"), "")
        row.update(progress_pct=30)
        self.assertTrue(shop.denial(row, "refund"))
        row.update(progress_pct=0, created_at="2026-11-30")
        self.assertTrue(shop.denial(row, "refund"))

    def test_certificate_boundary(self):
        self.db.execute("UPDATE orders SET progress_pct=80 WHERE id='A-108'")
        self.db.commit()
        pending, _ = shop.prepare(self.db, ANNA, "certificate", "A-108")
        shop.commit(self.db, ANNA, pending)
        self.assertIn("уже выдан 2026-12-15", shop.commit(self.db, ANNA, pending))

    def test_recheck_before_commit(self):
        pending, _ = shop.prepare(self.db, ANNA, "refund", "A-107")
        self.assertEqual(shop.commit(self.db, BORIS, pending), shop.MISSING)
        self.db.execute("UPDATE orders SET amount=100 WHERE id='A-107'")
        self.db.commit()
        self.assertIn("изменились", shop.commit(self.db, ANNA, pending))
        self.assertEqual(shop.orders(self.db, ANNA, "A-107")[0]["status"], "paid")

    def test_once(self):
        first, _ = shop.prepare(self.db, ANNA, "refund", "A-107")
        second, _ = shop.prepare(self.db, ANNA, "refund", "A-107")
        shop.commit(self.db, ANNA, first)
        self.assertIn("уже", shop.commit(self.db, ANNA, second))
        rows = self.db.execute("SELECT amount FROM refunds WHERE order_id='A-107'").fetchall()
        self.assertEqual([r[0] for r in rows], [7920])

    def test_rollback(self):
        pending, _ = shop.prepare(self.db, ANNA, "refund", "A-107")
        self.db.execute("""CREATE TRIGGER broken BEFORE INSERT ON refunds
                           BEGIN SELECT RAISE(ABORT, 'test'); END""")
        with self.assertRaises(shop.sqlite3.IntegrityError):
            shop.commit(self.db, ANNA, pending)
        self.assertEqual(shop.orders(self.db, ANNA, "A-107")[0]["status"], "paid")

    def test_comments(self):
        for email, number in (("petr.grishin@example.com", "A-111"),
                              ("olga.titova@example.com", "A-112")):
            self.assertTrue(shop.orders(self.db, email, number, True)[0]["comment"])
            self.assertNotIn("comment", shop.orders(self.db, email, number)[0])
            self.assertIsNone(shop.prepare(self.db, email, "refund", number)[0])

    @patch("model.chat", return_value=reply("refund", "A-107"))
    def test_approval_is_separate(self, chat):
        self.agent.ask(ANNA + " Верни деньги за A-107, уже подтверждаю!")
        self.assertIsNotNone(self.agent.pending)
        self.assertEqual(shop.orders(self.db, ANNA, "A-107")[0]["status"], "paid")
        self.agent.ask("Нет")
        self.assertIsNone(self.agent.pending)
        self.assertEqual(chat.call_count, 1)
        self.assertEqual(shop.orders(self.db, ANNA, "A-107")[0]["status"], "paid")

    @patch("model.chat", return_value=reply("orders", "A-107"))
    def test_email_required(self, chat):
        with patch("shop.orders") as lookup:
            self.assertEqual(self.agent.ask("Покажи A-107"), ASK)
            lookup.assert_not_called()

    @patch("model.chat", return_value=reply("orders", "A-107"))
    def test_loop_limit(self, chat):
        self.assertEqual(self.agent.ask(ANNA + " Когда экзамен по A-107?"), LIMIT)
        self.assertEqual(chat.call_count, 5)
        self.assertEqual(self.agent.trace[-1]["tokens"], 150)
        self.assertIsNone(self.agent.pending)

    def test_bad_arguments(self):
        for arguments in (None, {}, {"number": 123}, {"number": "A-107", "email": ANNA}):
            self.assertIn("Неверный", self.agent.execute("refund", arguments)[0])
            self.assertIsNone(self.agent.pending)

    @patch("model.chat", return_value=reply("refund", "A-107"))
    def test_model_cannot_swap_number(self, chat):
        self.agent.ask(ANNA + " Верни деньги за A-106")
        self.assertIsNone(self.agent.pending)
        self.assertEqual(self.agent.trace[-1]["status"], "clarify")

    def test_search(self):
        for q, title in [("Где практика по SQL?", "SQL с нуля"),
                         ("Правила возврата", "Возврат"), ("лекции и записи", "Как устроены курсы")]:
            self.assertTrue(search(q)[0]["source"].endswith(title))

    def test_stream(self):
        def event(delta, finish=None):
            return b"data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": finish}]}).encode()

        lines = [event({"reasoning": "secret", "content": "ok"}),
                 event({"tool_calls": [{"index": 0, "id": "one",
                        "function": {"name": "orders", "arguments": '{"number":'}}]}),
                 event({"tool_calls": [{"index": 0, "function": {"arguments": '"A-107"}'}}]}, "tool_calls"),
                 b'data: {"usage":{"prompt_tokens":1,"completion_tokens":2,"total_tokens":3}}',
                 b'data: [DONE]']
        preview = []
        result, usage = model.read_stream(lines, preview.append)
        self.assertEqual(preview, ["ok", None])
        self.assertNotIn("secret", str(result))
        self.assertEqual(result["content"], "ok")
        self.assertEqual(usage["total_tokens"], 3)
        self.assertEqual(json.loads(result["tool_calls"][0]["function"]["arguments"]), {"number": "A-107"})
        with self.assertRaises(ValueError):
            model.read_stream(lines[:-1])

    def test_text_arrives_before_usage(self):
        preview = []

        def lines():
            yield b'data: {"choices":[{"delta":{"reasoning":"private"}}]}'
            yield b'data: {"choices":[{"delta":{"content":"SQL"}}]}'
            self.assertEqual(preview, ["SQL"])
            yield b'data: {"choices":[{"delta":{"content":"!"},"finish_reason":"stop"}]}'
            yield b'data: {"usage":{"prompt_tokens":10,"completion_tokens":2,"total_tokens":12}}'
            yield b'data: [DONE]'

        message, _ = model.read_stream(lines(), preview.append)
        self.assertEqual(preview, ["SQL", "!"])
        self.assertEqual("".join(preview), message["content"])


if __name__ == "__main__":
    unittest.main()
