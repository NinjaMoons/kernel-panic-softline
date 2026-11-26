"""Local SMTP test server. It is the inbox, not a public identity authority."""

from email import message_from_bytes
from email.policy import default
import socketserver
import threading


def _message_id(payload: bytes) -> str:
    parsed = message_from_bytes(payload, policy=default)
    return str(parsed.get("Message-ID") or "").strip()


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 localhost test mailbox\r\n")
        mail_from = ""
        rcpts: list[str] = []
        while True:
            line = self.rfile.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").strip()
            command = text.upper()
            if command.startswith("EHLO") or command.startswith("HELO"):
                self.wfile.write(b"250-localhost\r\n250 OK\r\n")
            elif command.startswith("MAIL FROM"):
                mail_from = text.split(":", 1)[-1].strip().strip("<>")
                self.wfile.write(b"250 OK\r\n")
            elif command.startswith("RCPT TO"):
                rcpts.append(text.split(":", 1)[-1].strip().strip("<>"))
                self.wfile.write(b"250 OK\r\n")
            elif command == "DATA":
                self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                chunks = []
                while True:
                    data = self.rfile.readline()
                    if data in (b".\r\n", b".\n"):
                        break
                    if data.startswith(b".."):
                        data = data[1:]
                    chunks.append(data)
                self.server.sink.accept(mail_from, list(rcpts), b"".join(chunks))
                mail_from, rcpts = "", []
                self.wfile.write(b"250 queued\r\n")
            elif command == "RSET":
                mail_from, rcpts = "", []
                self.wfile.write(b"250 OK\r\n")
            elif command == "QUIT":
                self.wfile.write(b"221 bye\r\n")
                return
            else:
                self.wfile.write(b"250 OK\r\n")


class InactiveSmtpSink:
    """No listening socket. The unified process uses this unless local SMTP is explicitly enabled."""

    host = "127.0.0.1"
    port = 0

    def accept(self, mail_from: str, rcpts: list[str], payload: bytes) -> None:
        return None

    def locate(self, message_id: str) -> dict | None:
        return None

    def messages(self) -> list[dict]:
        return []

    def close(self) -> None:
        return None


class LocalSmtpSink:
    """Speaks SMTP on 127.0.0.1 and keeps the accepted messages in memory."""

    def __init__(self):
        self._messages: list[dict] = []
        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._server.sink = self
        self.host, self.port = self._server.server_address
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def accept(self, mail_from: str, rcpts: list[str], payload: bytes) -> None:
        self._messages.append({
            "mail_from": mail_from,
            "rcpts": rcpts,
            "payload": payload,
            "message_id": _message_id(payload),
        })

    def locate(self, message_id: str) -> dict | None:
        for item in self._messages:
            if item["message_id"] == message_id:
                return {
                    "message_id": message_id,
                    "mail_from": item["mail_from"],
                    "rcpts": list(item["rcpts"]),
                    "payload": item["payload"],
                }
        return None

    def messages(self) -> list[dict]:
        return list(self._messages)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
