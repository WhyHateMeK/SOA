import json
import logging
import sys
import time

from opentelemetry import trace

from . import config


class JsonFormatter(logging.Formatter):
    """Один рядок логу — один JSON-об'єкт; trace_id і span_id беруться з активного спана."""

    def format(self, record: logging.LogRecord) -> str:
        ctx = trace.get_current_span().get_span_context()
        line = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "service": config.SERVICE_NAME,
            "instance": config.INSTANCE_ID,
            "trace_id": format(ctx.trace_id, "032x") if ctx.is_valid else None,
            "span_id": format(ctx.span_id, "016x") if ctx.is_valid else None,
            "message": record.getMessage(),
        }
        return json.dumps(line, ensure_ascii=False)


def get_logger() -> logging.Logger:
    log = logging.getLogger(config.SERVICE_NAME)
    if not log.handlers:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(JsonFormatter())
        log.addHandler(h)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log
