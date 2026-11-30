import logging
import sys

from . import config

def get_logger() -> logging.Logger:
    log = logging.getLogger(config.SERVICE_NAME)
    if not log.handlers:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(logging.Formatter(
            f"%(asctime)s %(levelname)s [{config.SERVICE_NAME}/{config.INSTANCE_ID}] %(message)s"))
        log.addHandler(h)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log
