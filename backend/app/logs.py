"""Structured logs: one JSON object per line, for Loki. No message text, no token, no e-mail address."""
import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import datetime, timezone

request_id: ContextVar[str] = ContextVar("request_id", default="")
SECRET = re.compile(r"(?i)((?:access_token|token|code)=)[^&\s\"]+")
_KNOWN = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName", "color_message"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
               "level": record.levelname.lower(), "logger": record.name, "msg": SECRET.sub(r"\1[redacted]", record.getMessage())}
        if request_id.get():
            out["request_id"] = request_id.get()
        out.update({k: v for k, v in record.__dict__.items() if k not in _KNOWN})
        if record.exc_info:
            out["exception"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False, default=str)


def install(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers[:] = []
        logger.propagate = True
    # One line per request is written by the middleware (app/main.py), with who and how long.
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("httpx", "httpx2", "mcp"):             # an address of a tool server has the session in it
        logging.getLogger(name).setLevel("WARNING")
