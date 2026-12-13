import json
import os
import sqlite3
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import httplib2

from modules import youtube_monitor as ym
from modules.youtube_monitor import YouTubeMonitor

CHANNEL = 'UCIfAvpeIWGHb0duCkMkmm2Q'


class RecordingHttp:
    """Stub transport: records which threads use it and echoes the requested channel ID."""

    instances = []
    fail_first_with_ssl = 0
    lock = threading.Lock()

    def __init__(self):
        self.threads = set()
        with RecordingHttp.lock:
            RecordingHttp.instances.append(self)
            self.fail = RecordingHttp.fail_first_with_ssl > 0
            if self.fail:
                RecordingHttp.fail_first_with_ssl -= 1

    def request(self, uri, method='GET', body=None, headers=None, **_kwargs):
        self.threads.add(threading.get_ident())
        if self.fail:
            raise ssl.SSLError('injected')
        time.sleep(0.002)
        channel_id = uri.split('id=')[1].split('&')[0]
        payload = json.dumps({'items': [{'id': channel_id}]}).encode()
        return httplib2.Response({'status': 200, 'content-type': 'application/json'}), payload


class MonitorFixture(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch('modules.youtube_monitor.get_app_subdir',
                                side_effect=lambda n: os.path.join(self.temp, n)))
        RecordingHttp.instances = []
        RecordingHttp.fail_first_with_ssl = 0

    def new_monitor(self):
        with patch.object(YouTubeMonitor, '_init_youtube_api', return_value=(False, 'missing_api_key')):
            return YouTubeMonitor()


class SharedTransportTests(MonitorFixture):
    def setUp(self):
        super().setUp()
        self.monitor = self.new_monitor()
        self.enterContext(patch.object(YouTubeMonitor, '_build_youtube_http',
                                       side_effect=lambda _config: RecordingHttp()))
        ok, _status = self.monitor._init_youtube_api({'YOUTUBE_API_KEY': 'test-key'})
        self.assertTrue(ok)

    def test_concurrent_requests_never_share_a_transport(self):
        barrier = threading.Barrier(3)
        mismatches = []

        def worker(n):
            barrier.wait()
            for i in range(5):
                channel_id = f'UC{n}x{i}'
                request = self.monitor.youtube.channels().list(part='id', id=channel_id)
                response = self.monitor._execute_with_retry(request, 'channels.list', backoff_seconds=0)
                if response['items'][0]['id'] != channel_id:
                    mismatches.append((channel_id, response))

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(mismatches, [])
        used = [h for h in RecordingHttp.instances if h.threads]
        self.assertEqual(len(used), 15)
        self.assertTrue(all(len(h.threads) == 1 for h in used))

    def test_ssl_retry_rebuilds_only_the_callers_transport(self):
        shared_client = self.monitor.youtube
        RecordingHttp.fail_first_with_ssl = 1
        request = self.monitor.youtube.channels().list(part='id', id='UCretry')
        failed_http = request.http
        with patch.object(self.monitor, '_init_youtube_api') as reinit:
            response = self.monitor._execute_with_retry(request, 'channels.list', backoff_seconds=0)
        self.assertEqual(response['items'][0]['id'], 'UCretry')
        reinit.assert_not_called()
        self.assertIs(self.monitor.youtube, shared_client)
        self.assertIsNot(request.http, failed_http)

    def test_reload_never_exposes_a_missing_client_while_rebuilding(self):
        previous = self.monitor.youtube
        seen = []
        real_build = ym.build

        def observing_build(*args, **kwargs):
            seen.append(self.monitor.youtube)
            return real_build(*args, **kwargs)

        with patch('modules.youtube_monitor.build', side_effect=observing_build):
            ok, _status = self.monitor.reload_api_client({'YOUTUBE_API_KEY': 'test-key'})
        self.assertTrue(ok)
        self.assertEqual(seen, [previous])
        self.assertIsNotNone(self.monitor.youtube)


class SerializedRunTests(MonitorFixture):
    def test_concurrent_runs_wait_instead_of_overlapping(self):
        monitor = self.new_monitor()
        monitor.youtube = object()
        ids = [monitor.create_monitor_config({
            'name': f'rule-{n}', 'schedule_type': 'manual', 'channel_mode': 'latest',
            'channel_ids': CHANNEL, 'video_types': 'video,short,live',
        }) for n in range(3)]
        active = []
        peak = []
        guard = threading.Lock()

        def fetch(_config):
            with guard:
                active.append(1)
                peak.append(len(active))
            time.sleep(0.05)
            with guard:
                active.pop()
            return []

        results = []
        barrier = threading.Barrier(3)

        def run(config_id):
            barrier.wait()
            results.append(monitor.run_monitor(config_id))

        with patch.object(monitor, '_fetch_trending_videos', side_effect=fetch):
            threads = [threading.Thread(target=run, args=(cid,)) for cid in ids]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(max(peak), 1)
        self.assertEqual(len(results), 3)
        self.assertTrue(all(ok for ok, _message in results), results)


class StaleClaimRecoveryTests(MonitorFixture):
    def claims(self, monitor):
        with sqlite3.connect(monitor.db_path) as conn:
            return dict(conn.execute('SELECT config_id, owner_token FROM monitor_run_claim').fetchall())

    def insert_claim(self, monitor, config_id, claimed_at):
        with sqlite3.connect(monitor.db_path) as conn:
            conn.execute('INSERT INTO monitor_run_claim(config_id, owner_token, claimed_at) VALUES (?, ?, ?)',
                         (config_id, f'token-{config_id}', claimed_at))

    def test_claim_from_previous_process_is_cleared_on_startup(self):
        monitor = self.new_monitor()
        self.insert_claim(monitor, 1, ym._PROCESS_STARTED_AT - 60)
        self.new_monitor()
        self.assertEqual(self.claims(monitor), {})

    def test_claim_from_current_process_is_kept_on_startup(self):
        monitor = self.new_monitor()
        self.insert_claim(monitor, 2, time.time())
        self.new_monitor()
        self.assertEqual(self.claims(monitor), {2: 'token-2'})


if __name__ == '__main__':
    unittest.main()
