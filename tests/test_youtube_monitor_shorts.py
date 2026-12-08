import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from modules.youtube_monitor import YouTubeMonitor


CHANNEL = 'UCIfAvpeIWGHb0duCkMkmm2Q'
OTHER_CHANNEL = 'UCmu9PVIZBk-ZCi-Sk2F2utA'
ORDINARY = 'nqytK2xDDmE'
SHORT = '-2Kf-fpYlaY'
LIVE = 'AAAAAAAAAA0'
TAB = f'https://www.youtube.com/channel/{CHANNEL}/shorts'


def raw_video(video_id, seconds=95, *, live=False, channel=CHANNEL, title='A video'):
    video = {
        'id': video_id,
        'snippet': {'title': title, 'channelTitle': 'Test', 'channelId': channel,
                    'publishedAt': '2025-01-01T00:00:00Z', 'liveBroadcastContent': 'none'},
        'contentDetails': {'duration': f'PT{seconds}S'},
        'statistics': {},
    }
    if live:
        video['liveStreamingDetails'] = {'actualStartTime': '2025-01-01T00:00:00Z'}
    return video


def tab_payload(*ids, channel=CHANNEL):
    url = f'https://www.youtube.com/channel/{channel}/shorts'
    return {'_type': 'playlist', 'extractor_key': 'YoutubeTab', 'id': channel,
            'channel_id': channel, 'webpage_url': url, 'original_url': url,
            'playlist_count': len(ids),
            'entries': [{'_type': 'url', 'ie_key': 'Youtube', 'id': id_,
                         'url': f'https://www.youtube.com/shorts/{id_}'} for id_ in ids]}


def completed(payload=None, stderr='', code=0):
    return subprocess.CompletedProcess([], code, '' if payload is None else json.dumps(payload), stderr)


class ChannelShortsTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch('modules.youtube_monitor.get_app_subdir', side_effect=lambda n: os.path.join(temp, n)))
        self.enterContext(patch.object(YouTubeMonitor, '_init_youtube_api'))
        self.monitor = YouTubeMonitor()
        self.monitor.youtube = object()
        self.add = self.enterContext(patch.object(self.monitor, '_add_video_to_tasks', return_value='test-task'))

    def config(self, **overrides):
        return self.monitor.create_monitor_config({
            'name': 'fixture', 'schedule_type': 'manual', 'channel_mode': 'latest',
            'channel_ids': CHANNEL, 'video_types': 'video,live', 'auto_add_to_tasks': True,
            **overrides,
        })

    def rows(self, config_id):
        with sqlite3.connect(self.monitor.db_path) as conn:
            return conn.execute('SELECT video_id, video_type, added_to_tasks FROM monitor_history '
                                'WHERE config_id = ? ORDER BY id', (config_id,)).fetchall()

    def offset(self, config_id):
        config = self.monitor.get_monitor_config(config_id)
        assert config is not None
        return config['historical_offset']

    def scan(self, config_id, videos, *tab_outcomes):
        with patch.object(self.monitor, '_fetch_trending_videos', return_value=videos), \
                patch('modules.youtube_handler._find_yt_dlp_command', return_value=['test-yt-dlp']), \
                patch('subprocess.run', side_effect=tab_outcomes) as command:
            result = self.monitor.run_monitor(config_id)
        return result, command

    def test_channel_uses_exact_tab_ids_and_preserves_normal_and_live_classification(self):
        config_id = self.config()
        # A similarly named ordinary upload and a stream stay; a 95-second
        # official Short is excluded even if the API also calls it a live event.
        videos = [raw_video(ORDINARY, 19, title='Not a #shorts upload'),
                  raw_video(SHORT, live=True), raw_video(LIVE, 19, live=True)]
        (ok, message), command = self.scan(config_id, videos, completed(tab_payload(SHORT)))
        self.assertTrue(ok, message)
        self.assertEqual(self.rows(config_id), [(ORDINARY, 'video', 1), (LIVE, 'live', 1)])
        command.assert_called_once()
        args = command.call_args.args[0]
        self.assertEqual(args[-1], TAB)
        for flag in ('--ignore-config', '--no-plugin-dirs', '--flat-playlist', '--skip-download',
                     '--dump-single-json', '--abort-on-error'):
            self.assertIn(flag, args)
        self.assertTrue(all(not a.startswith(('--cookies', '--username', '--password')) for a in args))
        self.assertGreater(command.call_args.kwargs['timeout'], 0)

    def test_latest_revisits_pre_fetch_watermark_inclusively_after_tab_lookup(self):
        config_id = self.config()
        with sqlite3.connect(self.monitor.db_path) as conn:
            conn.execute('UPDATE monitor_configs SET last_run_time = ? WHERE id = ?',
                         ('2025-01-01 00:00:09', config_id))
        arrival = raw_video(ORDINARY)
        arrival['snippet']['publishedAt'] = '2025-01-01T00:00:10Z'
        item = {'snippet': {'publishedAt': arrival['snippet']['publishedAt'],
                            'resourceId': {'videoId': ORDINARY}}}

        class Clock(datetime):
            second = 10

            @classmethod
            def now(cls, tz=None):
                return cls(2025, 1, 1, 0, 0, cls.second, 500000, tzinfo=tz)

        fetch_candidates = self.monitor._fetch_trending_videos

        def fetch(config):
            Clock.second += 1
            return fetch_candidates(config)

        def request(_request, operation):
            if operation.startswith('channels.list'):
                return {'items': [{'contentDetails': {'relatedPlaylists': {'uploads': 'uploads'}}}]}
            if operation.startswith('playlistItems.list'):
                items = [item] if Clock.second > 11 else [
                    {'snippet': {'publishedAt': '2025-01-01T00:00:09Z', 'resourceId': {'videoId': SHORT}}}]
                return {'items': items}
            return {'items': [arrival if Clock.second > 11 else raw_video(SHORT)]}

        def tab(_channel):
            Clock.second += 5
            return {SHORT}

        with patch('modules.youtube_monitor.datetime', Clock), \
                patch.object(self.monitor, 'youtube', Mock()), \
                patch.object(self.monitor, '_fetch_trending_videos', side_effect=fetch), \
                patch.object(self.monitor, '_execute_with_retry', side_effect=request), \
                patch.object(self.monitor, '_fetch_shorts_tab_ids', side_effect=tab):
            ok, message = self.monitor.run_monitor(config_id)
            self.assertTrue(ok, message)
            self.assertEqual(self.rows(config_id), [])
            first_cursor = self.monitor.get_monitor_config(config_id)['last_run_time']
            ok, message = self.monitor.run_monitor(config_id)
            self.assertTrue(ok, message)
        self.assertEqual(self.rows(config_id), [(ORDINARY, 'video', 1)])
        self.assertEqual(first_cursor, '2025-01-01 00:00:10')

    def test_historical_offset_blocks_when_changed_prefix_has_no_successful_admission(self):
        config_id = self.config(channel_mode='historical', start_date='2025-01-01', historical_offset=1)
        # The old classifier retained SHORT and rejected ORDINARY. The new first
        # retained video is therefore NOT the one represented by offset=1.
        self.assertEqual(self.offset(config_id), 1)
        old_rows = self.monitor._filter_videos([raw_video(SHORT)], self.monitor.get_monitor_config(config_id))
        self.assertTrue(self.monitor._save_video_history(old_rows[0], config_id, auto_add_to_tasks=True))
        self.add.reset_mock()
        before = self.monitor.get_monitor_config(config_id)
        (ok, message), _ = self.scan(config_id, [raw_video(SHORT), raw_video(ORDINARY, 19), raw_video(LIVE)],
                                     completed(tab_payload(SHORT)))
        self.assertFalse(ok, message)
        self.assertIn('偏移', message)
        self.assertEqual(self.monitor.get_monitor_config(config_id), before)
        self.assertEqual(self.rows(config_id), [(SHORT, 'video', 1)])
        self.add.assert_not_called()

    def test_historical_offset_can_resume_when_exact_prefix_has_successful_admission(self):
        config_id = self.config(channel_mode='historical', start_date='2025-01-01', historical_offset=1)
        old_rows = self.monitor._filter_videos([raw_video(ORDINARY)], self.monitor.get_monitor_config(config_id))
        self.assertTrue(self.monitor._save_video_history(old_rows[0], config_id, auto_add_to_tasks=True))
        self.add.reset_mock()
        (ok, message), command = self.scan(config_id, [raw_video(ORDINARY), raw_video(SHORT), raw_video(LIVE, live=True)],
                                           completed(tab_payload(SHORT)))
        self.assertTrue(ok, message)
        self.assertEqual(self.rows(config_id), [(ORDINARY, 'video', 1), (LIVE, 'live', 1)])
        self.assertEqual(self.offset(config_id), 2)
        self.add.assert_called_once()
        command.assert_called_once()

    def test_historical_offset_does_not_accept_history_only_or_a_short_prefix(self):
        for videos in ([raw_video(ORDINARY)], []):
            with self.subTest(videos=videos):
                config_id = self.config(channel_mode='historical', start_date='2025-01-01', historical_offset=1)
                old_rows = self.monitor._filter_videos([raw_video(ORDINARY)], self.monitor.get_monitor_config(config_id))
                self.assertTrue(self.monitor._save_video_history(old_rows[0], config_id, auto_add_to_tasks=False))
                before = self.monitor.get_monitor_config(config_id)
                (ok, message), _ = self.scan(config_id, videos, completed(tab_payload(SHORT)))
                self.assertFalse(ok, message)
                self.assertEqual(self.monitor.get_monitor_config(config_id), before)
                self.assertEqual(self.rows(config_id), [(ORDINARY, 'video', 0)])
        self.add.assert_not_called()

    def test_historical_offset_crosses_later_success_only_after_gap_recovers(self):
        config_id = self.config(channel_mode='historical', start_date='2025-01-01')
        later = 'AAAAAAAAAA1'
        videos = [raw_video(ORDINARY), raw_video(LIVE, live=True), raw_video(later)]
        tab = completed(tab_payload(SHORT))
        self.add.side_effect = ['first-task', None, 'later-task', 'recovered-task']

        with patch('modules.youtube_monitor.logger.info') as first_run:
            (ok, message), _ = self.scan(config_id, videos, tab)
        self.assertTrue(ok, message)
        self.assertEqual(self.rows(config_id), [(ORDINARY, 'video', 1), (LIVE, 'live', 0), (later, 'video', 1)])
        self.assertEqual(self.offset(config_id), 1)
        self.assertFalse(any('历史搬运已完成' in call.args[0] for call in first_run.call_args_list))

        self.add.reset_mock()
        with patch('modules.youtube_monitor.logger.info') as second_run:
            (ok, message), _ = self.scan(config_id, videos, tab)
        self.assertTrue(ok, message)
        self.assertEqual([call.args[0]['id'] for call in self.add.call_args_list], [LIVE])
        self.assertEqual(self.rows(config_id), [(ORDINARY, 'video', 1), (LIVE, 'live', 1), (later, 'video', 1)])
        self.assertEqual(self.offset(config_id), 3)
        self.assertTrue(any('历史搬运已完成' in call.args[0] for call in second_run.call_args_list))

    def test_explicit_absent_tab_keeps_ordinary_short_video_but_still_filters_live(self):
        config_id = self.config(video_types='video')
        absent = f'ERROR: [youtube:tab] {CHANNEL}: This channel does not have a shorts tab'
        (ok, message), command = self.scan(config_id, [raw_video(ORDINARY, 19), raw_video(LIVE, live=True)],
                                           completed(stderr=absent, code=1))
        self.assertTrue(ok, message)
        self.assertEqual(self.rows(config_id), [(ORDINARY, 'video', 1)])
        command.assert_called_once()

    def test_partial_channel_candidate_fetch_is_read_only(self):
        for mode in ('latest', 'historical'):
            with self.subTest(mode=mode):
                config_id = self.config(channel_ids=f'{CHANNEL},{OTHER_CHANNEL}', channel_mode=mode,
                                        start_date='2025-01-01' if mode == 'historical' else '')
                before = self.monitor.get_monitor_config(config_id)
                self.add.reset_mock()
                with patch.object(self.monitor, '_fetch_channel_playlist_videos', side_effect=[
                        [raw_video(ORDINARY)], RuntimeError('second channel unavailable')]) as fetch, \
                        patch.object(self.monitor, '_fetch_shorts_tab_ids', return_value={SHORT}) as tab:
                    ok, message = self.monitor.run_monitor(config_id)
                self.assertFalse(ok, message)
                self.assertIn('不完整', message)
                self.assertEqual([call.args[0] for call in fetch.call_args_list], [CHANNEL, OTHER_CHANNEL])
                self.assertEqual(self.monitor.get_monitor_config(config_id), before)
                self.assertEqual(self.rows(config_id), [])
                self.add.assert_not_called()
                tab.assert_not_called()

    def test_channel_request_cap_requires_visiting_every_channel_only_in_strict_mode(self):
        for mode, video_types, cap, expected_channels, complete in (
                ('latest', 'video,live', 3, [CHANNEL], False),
                ('historical', 'video,live', 3, [CHANNEL], False),
                ('latest', 'video,live', 6, [CHANNEL, OTHER_CHANNEL], True),
                ('historical', 'video,live', 6, [CHANNEL, OTHER_CHANNEL], True),
                ('latest', 'video,short,live', 3, [CHANNEL], True),
                ('historical', 'video,short,live', 3, [CHANNEL], True)):
            with self.subTest(mode=mode, video_types=video_types, cap=cap):
                config_id = self.config(channel_ids=f'{CHANNEL},{OTHER_CHANNEL}', channel_mode=mode,
                                        video_types=video_types, rate_limit_requests=cap,
                                        start_date='2025-01-01')
                before = self.monitor.get_monitor_config(config_id)
                self.add.reset_mock()
                with patch.object(self.monitor, '_fetch_channel_playlist_videos', side_effect=[
                        [raw_video(ORDINARY)], [raw_video(LIVE, live=True, channel=OTHER_CHANNEL)]]) as fetch, \
                        patch.object(self.monitor, '_fetch_shorts_tab_ids', return_value={SHORT}) as tab:
                    ok, message = self.monitor.run_monitor(config_id)
                self.assertEqual([call.args[0] for call in fetch.call_args_list], expected_channels)
                self.assertEqual(ok, complete, message)
                if not complete:
                    self.assertIn('不完整', message)
                    self.assertEqual(self.monitor.get_monitor_config(config_id), before)
                    self.assertEqual(self.rows(config_id), [])
                    self.add.assert_not_called()
                    tab.assert_not_called()
                else:
                    expected_rows = [(ORDINARY, 'video', 1), (LIVE, 'live', 1)][:len(expected_channels)]
                    self.assertEqual(self.rows(config_id), expected_rows)
                    self.assertEqual(self.add.call_count, len(expected_rows))
                    if mode == 'historical':
                        self.assertEqual(self.offset(config_id), len(expected_rows))
                    if 'short' not in video_types.split(','):
                        self.assertEqual([call.args[0] for call in tab.call_args_list], expected_channels)
                    else:
                        tab.assert_not_called()

    def test_second_channel_tab_failure_does_not_admit_first_channel_or_advance(self):
        broken_count = tab_payload(SHORT, channel=OTHER_CHANNEL)
        broken_count['playlist_count'] += 1
        wrong_item = tab_payload(LIVE, channel=OTHER_CHANNEL)
        wrong_item['entries'][0]['url'] = f'https://www.youtube.com/watch?v={LIVE}'
        wrong_entry_type = tab_payload(LIVE, channel=OTHER_CHANNEL)
        wrong_entry_type['entries'][0]['ie_key'] = 'YoutubeTab'
        absent = f'ERROR: [youtube:tab] {OTHER_CHANNEL}: This channel does not have a shorts tab'
        loop = '[debug] [youtube:tab] Detected YouTube feed looping - assuming end of feed.'
        cases = {
            'timeout': subprocess.TimeoutExpired('yt-dlp', 90),
            'process missing': FileNotFoundError(),
            'nonzero exit': completed(stderr='ERROR: Unable to download', code=1),
            'wrong no-tab identity': completed(stderr=absent.replace(OTHER_CHANNEL, CHANNEL), code=1),
            'warning before no-tab': completed(stderr=f'WARNING: Incomplete data received\n{absent}', code=1),
            'pagination loop before no-tab': completed(stderr=f'{loop}\n{absent}', code=1),
            'warning on success': completed(tab_payload(LIVE, channel=OTHER_CHANNEL), stderr='WARNING: incomplete'),
            'pagination loop': completed(tab_payload(LIVE, channel=OTHER_CHANNEL), stderr=loop),
            'truncated JSON': subprocess.CompletedProcess([], 0, '{"entries":[', ''),
            'count mismatch': completed(broken_count),
            'wrong tab identity': completed(tab_payload(LIVE)),
            'non-Shorts URL': completed(wrong_item),
            'wrong flat entry extractor': completed(wrong_entry_type),
            'ambiguous empty playlist': completed(tab_payload(channel=OTHER_CHANNEL)),
        }
        for case, failure in cases.items():
            with self.subTest(case=case):
                config_id = self.config(channel_ids=f'{CHANNEL},{OTHER_CHANNEL}', channel_mode='historical',
                                        start_date='2025-01-01')
                before = self.monitor.get_monitor_config(config_id)
                self.add.reset_mock()
                (ok, message), command = self.scan(config_id, [raw_video(ORDINARY), raw_video(LIVE, channel=OTHER_CHANNEL)],
                                                   completed(tab_payload(SHORT)), failure)
                self.assertFalse(ok, message)
                self.assertIn('Shorts', message)
                self.assertEqual(self.monitor.get_monitor_config(config_id), before)
                self.assertEqual(self.rows(config_id), [])
                self.add.assert_not_called()
                self.assertEqual([call.args[0][-1] for call in command.call_args_list],
                                 [TAB, f'https://www.youtube.com/channel/{OTHER_CHANNEL}/shorts'])

    def test_all_selected_and_search_modes_do_not_lookup_shorts(self):
        for overrides, expected in (
                ({'video_types': 'video, short, live'}, [(ORDINARY, 'short', 1), (SHORT, 'video', 1)]),
                ({'channel_mode': 'search'}, [(SHORT, 'video', 1)]),
                ({'channel_ids': ''}, [(SHORT, 'video', 1)])):
            with self.subTest(overrides=overrides):
                config_id = self.config(**overrides)
                (ok, message), command = self.scan(config_id, [raw_video(ORDINARY, 19), raw_video(SHORT)])
                self.assertTrue(ok, message)
                self.assertEqual(self.rows(config_id), expected)
                command.assert_not_called()
