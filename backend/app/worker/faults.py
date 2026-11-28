import os

import structlog

from app.config import FaultInjection, Settings

logger = structlog.get_logger(__name__)

CRASH_EXIT_CODE = 137


def crash_point(settings: Settings, point: FaultInjection, *, attempt: int) -> None:
    """Kill the worker process at a named point on a job's first attempt to rehearse a crash."""
    if settings.fault_injection is point and attempt == 1:
        logger.critical("fault.injected_crash", point=point)
        os._exit(CRASH_EXIT_CODE)
