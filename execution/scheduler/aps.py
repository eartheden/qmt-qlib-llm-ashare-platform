"""全自动交易日调度闭环（APScheduler）。"""

from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler
from loguru import logger


class TradingDayScheduler:
    """盘前/盘中/盘后三段调度。业务函数由阶段五注入。"""

    def __init__(self) -> None:
        self.scheduler = BackgroundScheduler(timezone="Asia/Shanghai")

    def build(self, jobs: dict[str, object]) -> None:
        """注册三段任务。jobs 的键：pre_open / intraday / post_close。"""
        self.scheduler.add_job(jobs["pre_open"], "cron", hour=8, minute=30, id="pre_open")
        self.scheduler.add_job(
            jobs["intraday"], "cron", hour="9-14", minute="*/5", id="intraday",
        )
        self.scheduler.add_job(jobs["post_close"], "cron", hour=15, minute=30, id="post_close")
        logger.info("交易日调度已注册：08:30 盘前 / 09:30-15:00 盘中每5分钟 / 15:30 盘后")

    def start(self) -> None:
        self.scheduler.start()

    def shutdown(self) -> None:
        self.scheduler.shutdown(wait=False)
