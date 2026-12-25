"""Локальный чат. Один процесс, общая база и отдельная история на каждый чат."""
import argparse
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock

import model
from agent import Agent
from shop import ROOT, connect

LOCAL = ROOT / "local"
SESSIONS = {}
LOCK = Lock()


def ask(session, text, on_text=None):
    with LOCK:
        if session and session not in SESSIONS:
            return {"error": "Сессия истекла. Начните новый чат."}
        if not session:
            session = secrets.token_urlsafe(24)
            if len(SESSIONS) >= 100:
                SESSIONS.pop(next(iter(SESSIONS)))
            SESSIONS[session] = (Agent(None), Lock())
        agent, lock = SESSIONS[session]
    with lock:
        agent.db = connect(LOCAL / "shop.db")
        try:
            agent.ask(text, on_text)
            turn = agent.trace[-1]
            with (LOCAL / "chat.jsonl").open("a", encoding="utf-8") as file:
                file.write(json.dumps(turn, ensure_ascii=False) + "\n")
            return {"session": session, "turn": turn, "pending": bool(agent.pending)}
        finally:
            agent.db.close()


class Handler(BaseHTTPRequestHandler):
    def send(self, data, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/":
            return self.send_error(404)
        self.send((ROOT / "index.html").read_bytes(), "text/html")

    def do_POST(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        if (self.path != "/chat" or self.headers.get("Origin") != origin or
                self.headers.get_content_type() != "application/json"):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length < 16000:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            text = data["text"].strip()
            session = data.get("session")
            if not text or len(text) > 2000 or not isinstance(session, (str, type(None))):
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.send_error(400)
        if self.headers.get("Accept") != "application/x-ndjson":
            return self.send(json.dumps(ask(session, text)).encode(), "application/json")

        # По одному JSON-событию на строку. Последнее содержит проверенный итог хода.
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(event):
            line = json.dumps(event, ensure_ascii=False) + "\n"
            self.wfile.write(line.encode("utf-8"))
            self.wfile.flush()

        try:
            result = ask(session, text, lambda piece: emit({"delta": piece}))
            emit(result)
        except ConnectionError:
            # Пользователь закрыл вкладку. Заново отправлять запрос нельзя.
            return


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8501)
    args = parser.parse_args()
    if not model.api_key():
        raise SystemExit("Задайте QWEN_TOKEN в .env рядом с app.py")
    LOCAL.mkdir(exist_ok=True, mode=0o700)
    connect(LOCAL / "shop.db").close()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Откройте http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Чат остановлен.")
    finally:
        server.server_close()
