"""Scheduler — службовий компонент без БД: періодично публікує scheduler.tick і scheduler.week-ended."""
import asyncio
import os
from datetime import datetime, timedelta, timezone

from common.bus import Bus
from common.log import get_logger

log = get_logger()
TICK_SEC = int(os.getenv("TICK_SEC", "300"))
WEEK_ENDED_SEC = int(os.getenv("WEEK_ENDED_SEC", "3600"))
REPORT_WEEK = os.getenv("REPORT_WEEK", "previous")

def week_label() -> str:
    d = datetime.now(timezone.utc).date()
    if REPORT_WEEK == "previous":
        d -= timedelta(days=7)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"

async def main():
    bus = Bus()
    await bus.connect()
    elapsed = 0
    while True:
        try:
            await bus.publish("scheduler.tick", {"at": datetime.now(timezone.utc).isoformat()})
            if elapsed % WEEK_ENDED_SEC < TICK_SEC:
                await bus.publish("scheduler.week-ended", {"week": week_label()})
        except Exception as e:
            log.warning("tick skipped: %s", e.__class__.__name__)
        await asyncio.sleep(TICK_SEC)
        elapsed += TICK_SEC

if __name__ == "__main__":
    asyncio.run(main())
