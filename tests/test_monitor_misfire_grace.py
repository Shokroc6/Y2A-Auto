"""A monitor run that starts a few seconds late must still run, not be skipped."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from apscheduler.executors.base import run_job
from apscheduler.schedulers.background import BackgroundScheduler

from modules.youtube_monitor import YouTubeMonitor


class MonitorMisfireGraceTests(unittest.TestCase):
    def setUp(self):
        self.monitor = YouTubeMonitor.__new__(YouTubeMonitor)
        self.monitor.scheduler = BackgroundScheduler()
        self.monitor.scheduler.start(paused=True)
        self.addCleanup(self.monitor.scheduler.shutdown, wait=False)
        self.monitor.get_monitor_config = Mock(return_value={'name': 'test'})
        self.monitor.run_monitor = Mock()
        self.monitor._schedule_monitor(3, 240)
        self.job = self.monitor.scheduler.get_job('monitor_3')

    def run_late(self, seconds):
        due = datetime.now(timezone.utc) - timedelta(seconds=seconds)
        run_job(self.job, 'default', [due], 'test')

    def test_late_run_is_executed_once(self):
        self.run_late(12)
        self.monitor.run_monitor.assert_called_once_with(3)

    def test_run_outside_the_grace_time_is_skipped(self):
        self.run_late(601)
        self.monitor.run_monitor.assert_not_called()

    def test_interval_and_single_instance_are_unchanged(self):
        self.assertEqual(self.job.trigger.interval, timedelta(minutes=240))
        self.assertEqual((self.job.max_instances, self.job.coalesce), (1, True))


if __name__ == '__main__':
    unittest.main()
