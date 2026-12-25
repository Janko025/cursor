"""Лексический поиск по разделам Markdown. Заголовок важнее текста."""
import math
import re
from collections import Counter

from shop import ROOT


def words(text):
    # Начала слов позволяют найти «сертификат» по запросу «сертификаты».
    tokens = re.findall(r"[a-zа-яё0-9]+", text.lower().replace("ё", "е"))
    stop = {"как", "кто", "где", "что", "для", "мне", "его", "или", "это",
            "курс", "сколь", "какой", "какая", "какие", "есть", "про", "мой", "всего"}
    return {t[:5] for t in tokens if len(t) >= 3 and t[:5] not in stop and not t.startswith("курс")}


def sections():
    for path in ("rules.md", "courses.md"):
        text = (ROOT / path).read_text(encoding="utf-8")
        for part in text.split("\n## ")[1:]:
            title, body = part.strip().split("\n", 1)
            yield f"{path} / {title}", body.strip(), words(title), words(body)


INDEX = list(sections())
FREQ = Counter(w for _, _, title, body in INDEX for w in title | body)


def search(query, k=3):
    terms = words(query)
    matches = []
    for source, text, title, body in INDEX:
        score = sum((4 if w in title else 1) * math.log(1 + len(INDEX) / FREQ[w])
                    for w in sorted(terms & (title | body)))
        if score:
            matches.append((score, source, text))
    return [{"source": s, "text": t} for _, s, t in sorted(matches, reverse=True)[:k]]
