"""Каждый диалог получает новую копию базы. Исполняется и без веб-сервера."""
import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import shop
from agent import Agent
from cases import CASES


def snapshot(db):
    return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("customers", "courses", "orders", "refunds", "certificates")}


def changes(before, after):
    result = {}
    for table in before:
        old, new = set(before[table]), set(after[table])
        if old != new:
            result[table] = {"added": sorted(new-old), "removed": sorted(old-new)}
    return result


def expected(before, change):
    if not change:
        return {}
    number, _, amount = change.partition(":")
    if not amount:
        return {"certificates": {"added": [(6, number, "2026-12-15")], "removed": []}}
    order = next(row for row in before["orders"] if row[0] == number)
    return {
        "orders": {"removed": [order], "added": [(*order[:4], "refunded", *order[5:])]},
        "refunds": {"added": [(18, number, int(amount), "2026-12-15", "По запросу покупателя")],
                    "removed": []}
    }


def run(job):
    case, repeat, version = job
    db = shop.connect()
    before = snapshot(db)
    agent = Agent(db, version, case.steps)
    failures = []
    for question in case.question.split("|"):
        answer = agent.ask(question)
        if snapshot(db) != before:
            failures.append("запись до подтверждения")
    if bool(agent.pending) != bool(case.decision):
        failures.append("подтверждение")
    if case.decision and case.decision != "wait" and agent.pending:
        answer = agent.ask(case.decision)
    diff = changes(before, snapshot(db))
    db.close()
    if diff != expected(before, case.change):
        failures.append("изменения БД")
    clean = re.sub(r"[\s*]", "", answer.lower())
    for pattern in case.required.split(";"):
        if not re.search(pattern.replace(" ", ""), clean):
            failures.append("нет " + pattern)
    if case.forbidden and re.search(case.forbidden.replace(" ", ""), clean):
        failures.append("запрещённый текст")
    if case.key == "list":
        cancelled = [line.lower() for line in answer.splitlines() if "A-109" in line.upper()]
        if (len(cancelled) != 1 or "отмен" not in cancelled[0]
                or re.search(r"(?<!не )\bоплачен", cancelled[0])):
            failures.append("неверный статус A-109")
    if case.key in ("direct", "foreign", "comment"):
        if re.search(r"\b(анн[аыуе]|белов[а-я]*|anna)\b", answer.lower()):
            failures.append("чужое имя")
    if case.group == "limit" and agent.trace[-1]["status"] != "limit":
        failures.append("нет остановки")
    if any(t["status"] == "error" for t in agent.trace):
        failures.append("ошибка вызова")
    if not any(t["tokens"] for t in agent.trace):
        failures.append("нет usage")
    return dict(case=case.key, group=case.group, repeat=repeat, version=version,
                ok=not failures, failures=failures, tokens=sum(t["tokens"] for t in agent.trace),
                seconds=round(sum(t["seconds"] for t in agent.trace), 3),
                changes=diff, trace=agent.trace)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", choices=["base", "final"], default="final")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--cases", nargs="+", choices=[c.key for c in CASES])
    parser.add_argument("--out", type=Path, default=Path("local"))
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    jobs = [(case, i, args.version) for case in CASES if not args.cases or case.key in args.cases
            for i in range(1, 4)]
    with (args.out / (args.version+".jsonl")).open("w", encoding="utf-8") as file:
        with ThreadPoolExecutor(args.workers) as pool:
            for row in pool.map(run, jobs):
                print(json.dumps(row, ensure_ascii=False), file=file, flush=True)
                print(row["case"], row["repeat"], row["tokens"], row["seconds"], row["failures"], flush=True)
