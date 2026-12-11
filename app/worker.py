import asyncio
import logging
from contextlib import asynccontextmanager
from threading import Event, Thread

from .db import init
from .notify import tick


def run_checks(stop):
    while not stop.is_set():
        try:
            tick(stop)
        except Exception:
            logging.exception("库存提醒检查失败")
        stop.wait(60)


@asynccontextmanager
async def reminder_lifespan(app):
    stop = Event()
    worker = Thread(target=run_checks, args=(stop,), name="stock-reminders")
    worker.start()
    try:
        yield
    finally:
        stop.set()
        await asyncio.get_running_loop().run_in_executor(None, worker.join)


def main():
    logging.basicConfig(level=logging.INFO)
    init()
    run_checks(Event())


if __name__ == "__main__":
    main()
