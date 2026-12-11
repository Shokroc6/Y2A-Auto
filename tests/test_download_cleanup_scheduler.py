import ast
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import Queue

import pytest
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED
from apscheduler.schedulers.background import BackgroundScheduler


@pytest.mark.parametrize(
    'delay, outcome, retention_calls',
    [(3, EVENT_JOB_EXECUTED, [6]), (301, EVENT_JOB_MISSED, [])],
    ids=['three-seconds-late', 'over-five-minutes-late'],
)
def test_download_cleanup_misfire(delay, outcome, retention_calls):
    # Importing app.py would initialize unrelated production services.
    path = Path(__file__).resolve().parents[1] / 'app.py'
    function = next(
        node for node in ast.parse(path.read_bytes()).body
        if isinstance(node, ast.FunctionDef) and node.name == 'schedule_download_cleanup'
    )
    calls = []
    events = Queue()
    created = []

    class PausedScheduler(BackgroundScheduler):
        def __init__(self):
            super().__init__()
            created.append(self)

        def start(self):
            super().start(paused=True)

    scope = {
        'BackgroundScheduler': PausedScheduler,
        'load_config': lambda: {
            'DOWNLOAD_CLEANUP_ENABLED': True,
            'DOWNLOAD_CLEANUP_INTERVAL': 3,
            'DOWNLOAD_CLEANUP_HOURS': 6,
        },
        'cleanup_downloads': calls.append,
        'logger': logging.getLogger(__name__),
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), 'exec'), scope)
    try:
        scheduler = scope['schedule_download_cleanup']()
        assert scheduler is created[0]
        job = scheduler.get_job('download_cleanup')
        assert job.trigger.interval == timedelta(hours=3)
        scheduler.add_listener(events.put, EVENT_JOB_EXECUTED | EVENT_JOB_MISSED | EVENT_JOB_ERROR)
        scheduled = datetime.now(timezone.utc) - timedelta(seconds=delay)
        job.modify(next_run_time=scheduled)
        scheduler.resume()
        event = events.get(timeout=5)
        assert (event.job_id, event.scheduled_run_time, event.code) == (job.id, scheduled, outcome)
    finally:
        for scheduler in created:
            if scheduler.running:
                scheduler.shutdown()
    assert calls == retention_calls
    assert events.empty()
