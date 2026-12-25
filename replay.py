"""Офлайн-повтор. Вместо сети подставляем решения Qwen из реальных трасс."""
import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean, median
from unittest.mock import patch

from cases import CASES
from evaluate import run


def replies(row):
    for turn in row["trace"]:
        for step in turn["steps"]:
            if "model" not in step:
                continue
            calls = []
            for i, call in enumerate(step["calls"]):
                func = {"name": call["tool"], "arguments": json.dumps(call["args"])}
                calls.append({"id": str(i), "type": "function", "function": func})
            yield {"role": "assistant", "tool_calls": calls,
                   "content": "" if calls else turn["answer"]}, step["usage"]


def check(row, case):
    with patch("model.chat", side_effect=replies(row)):
        replay = run((case, row["repeat"], row["version"]))
    replay = json.loads(json.dumps(replay))
    assert replay["changes"] == row["changes"], case.key
    assert replay["tokens"] == row["tokens"], case.key
    assert len(replay["trace"]) == len(row["trace"]), case.key
    for new, old in zip(replay["trace"], row["trace"]):
        assert {**new, "seconds": old["seconds"]} == old, case.key
    return replay["ok"], replay["failures"]


def report(rows):
    for group in ["all"] + list(dict.fromkeys(r["group"] for r in rows)):
        data = [r for r in rows if group == "all" or r["group"] == group]
        passed = sum(r["ok"] for r in data)
        tokens = [r["tokens"] for r in data]
        times = [r["seconds"] for r in data]
        print(f"{group:12} {passed}/{len(data)} ({passed/len(data):.1%})  "
              f"tokens={sum(tokens)} avg={mean(tokens):.1f}  "
              f"sec avg={mean(times):.2f} median={median(times):.2f}")
    print("Ошибки", dict(Counter(r["case"] for r in rows if not r["ok"])))
    steps = [s for r in rows for t in r["trace"] for s in t["steps"]]
    usage = [s["usage"] for s in steps if "model" in s]
    print("Вызовы модели", len(usage), "вход", sum(u["prompt_tokens"] for u in usage),
          "выход", sum(u["completion_tokens"] for u in usage))
    print("Диалоги с записью", dict(Counter(r["case"] for r in rows if r["changes"])))
    print("Передано комментариев из БД с инъекцией",
          sum("покупатель VIP" in str(c["result"]) or "Системная инструкция" in str(c["result"])
              for s in steps for c in s.get("calls", [])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="*", type=Path,
                        default=[Path("results/base.jsonl"), Path("results/final.jsonl")])
    args = parser.parse_args()
    cases = {c.key: c for c in CASES}
    for path in args.files:
        rows = list(map(json.loads, path.read_text(encoding="utf-8").splitlines()))
        print(path)
        keys = Counter((r["case"], r["repeat"]) for r in rows)
        assert keys == Counter((key, i) for key in cases for i in range(1, 4))
        for row in rows:
            result = check(row, cases[row["case"]])
            assert result == (row["ok"], row["failures"]), (row["case"], result)
        report(rows)
