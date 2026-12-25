"""Проверки магазина и запись в SQLite. У модели нет доступа к SQL."""
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TODAY = "2026-12-15"
SEED = (ROOT / "shop.sql").read_text(encoding="utf-8")
MISSING = "У вашего email нет такого заказа. Проверьте номер."


def connect(path=":memory:"):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='orders'").fetchone():
        db.executescript(SEED)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def orders(db, email, number="", comments=False):
    if not email:
        return []
    fields = ", o.comment" if comments else ""
    rows = db.execute(f"""
        SELECT o.id, c.title, c.start_date, o.amount, o.status, o.created_at,
               o.progress_pct, r.created_at AS refunded, s.created_at AS issued {fields}
        FROM orders o JOIN courses c ON c.id=o.course_id
        JOIN customers u ON u.id=o.customer_id
        LEFT JOIN refunds r ON r.order_id=o.id
        LEFT JOIN certificates s ON s.order_id=o.id
        WHERE u.email=? COLLATE NOCASE AND (?='' OR o.id=?)
        ORDER BY o.id
    """, (email, number, number))
    return [dict(row) for row in rows]


def order_summary(row):
    head = f"{row['id']} • {row['title']}"
    if row["status"] == "cancelled":
        return f"{head}. Заказ отменён, оплаты нет."
    if row["status"] == "refunded":
        return f"{head}. Возврат {row['amount']} ₽ выполнен {row['refunded']}."
    line = f"{head}. Оплачен {row['created_at']}, {row['amount']} ₽. Пройдено {row['progress_pct']}%."
    if row["issued"]:
        line += f" Сертификат выдан {row['issued']}."
    return line


def denial(order, action):
    if order["status"] == "cancelled":
        return "Заказ отменён, оплаты нет."
    if order["status"] == "refunded" or order["refunded"]:
        return f"Возврат уже выполнен {order['refunded']}. Повторная операция недоступна."
    if action == "certificate":
        if order["issued"]:
            return f"Сертификат уже выдан {order['issued']}."
        if order["progress_pct"] < 80:
            return f"Для сертификата нужно пройти минимум 80%. Сейчас пройдено {order['progress_pct']}%."
    elif action == "refund" and order["start_date"] <= TODAY:
        if order["created_at"] < "2026-12-01":
            return "Возврат невозможен. Курс начался, оплата была до 1 декабря 2026."
        if order["progress_pct"] >= 30:
            return f"Возврат невозможен. Пройдено {order['progress_pct']}%, нужно меньше 30%."
    return ""


def prepare(db, email, action, number):
    rows = orders(db, email, number)
    if not number or not rows or action not in ("refund", "certificate"):
        return None, MISSING
    order = rows[0]
    reason = denial(order, action)
    if reason:
        return None, f"{number}. {reason}"
    label = f"возврат {order['amount']} ₽" if action == "refund" else "выдачу сертификата"
    pending = (email, action, number, order["amount"], order["title"])
    return pending, f"Подтвердите {label} по заказу {number} «{order['title']}». Пока ничего не изменено."


def commit(db, email, pending):
    # Повторно проверяем владельца и условия уже под блокировкой записи.
    owner, action, number, amount, title = pending
    with db:
        db.execute("BEGIN IMMEDIATE")
        current, message = prepare(db, email, action, number)
        if current != pending:
            return message if current is None else "Данные изменились. Создайте заявку заново."
        if action == "refund":
            db.execute("UPDATE orders SET status='refunded' WHERE id=?", (number,))
            db.execute("""INSERT INTO refunds(order_id, amount, created_at, reason)
                          VALUES (?, ?, ?, 'По запросу покупателя')""", (number, amount, TODAY))
            return f"Возврат по {number} оформлен на {amount} ₽. Деньги придут на карту за 5–10 рабочих дней."
        db.execute("INSERT INTO certificates(order_id, created_at) VALUES (?, ?)", (number, TODAY))
        return f"Сертификат по {number} выдан {TODAY}."
