"""Partition choice sees the source channel and YouTube category, as hints only."""
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from modules import ai_enhancer as ai
from modules import task_manager as tm

ZONES = [{'tid': 4, 'name': '游戏', 'sub': [{'tid': 65, 'name': '网络游戏', 'desc': ''},
                                          {'tid': 17, 'name': '单机游戏', 'desc': ''}]}]
SOURCE = {'channel': '3kliksphilip', 'youtube_category': 'Gaming'}


class PartitionSourceContextTests(unittest.TestCase):
    def _payloads(self, **kwargs):
        seen = []

        def fake(**call):
            seen.append(call['payload']['source_metadata'])
            if len(seen) == 1:
                return {'domain': 'game', 'game_mode': 'online', 'confidence': 0.9}
            return {'bilibili': {'id': '65', 'confidence': 0.9}}

        with patch.object(ai, 'get_openai_client'), patch.object(ai, '_request_json_object', side_effect=fake), \
                patch.object(ai, 'setup_task_logger', return_value=logging.getLogger('partition-test')), \
                patch.object(ai, 'flatten_bilibili_partitions', return_value=[
                    {'id': '65', 'name': '网络游戏', 'parent_name': '游戏', 'description': ''}]):
            result = ai.recommend_bilibili_partition(
                "This Fire Extinguisher isn't Real.", 'But it looks a bit like one.', ZONES,
                openai_config={'OPENAI_API_KEY': 'offline'}, **kwargs)
        self.assertEqual(result['id'], '65')
        self.assertEqual(len(seen), 2)
        return seen

    def test_both_requests_receive_channel_and_category(self):
        for payload in self._payloads(source_info=SOURCE):
            self.assertEqual(payload['channel'], '3kliksphilip')
            self.assertEqual(payload['youtube_category'], 'Gaming')

    def test_missing_source_info_adds_no_empty_hints(self):
        for payload in self._payloads():
            self.assertNotIn('channel', payload)
            self.assertNotIn('youtube_category', payload)

    def test_channel_name_never_drives_keyword_fallback(self):
        metadata = ai._build_partition_metadata(title='t', description='d',
                                                source_info={'channel': 'Music Game Mods', 'youtube_category': 'Music'})
        self.assertNotIn('Music', json.dumps(ai._build_rule_fallback_inputs(metadata)))


class TaskSourceInfoTests(unittest.TestCase):
    def _recommend(self, metadata_text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'metadata.json'
            if metadata_text is not None:
                path.write_text(metadata_text, encoding='utf-8')
            task = {'id': 'offline', 'upload_target': 'bilibili', 'video_title_original': 'Title',
                    'metadata_json_path_local': str(path)}
            processor = tm.TaskProcessor.__new__(tm.TaskProcessor)
            processor.config = {'RECOMMEND_PARTITION': True}
            with patch.object(tm, 'get_task', return_value=task), patch.object(tm, 'update_task'), \
                    patch.object(ai, 'recommend_bilibili_partition', return_value={}) as recommend:
                processor._recommend_partition('offline', logging.getLogger('partition-test'))
            recommend.assert_called_once()
            return recommend.call_args.kwargs['source_info']

    def test_downloaded_metadata_is_used(self):
        self.assertEqual(self._recommend(json.dumps(
            {'uploader': '3kliksphilip', 'categories': ['Gaming'], 'channel': 'ignored'})), SOURCE)
        self.assertEqual(self._recommend(json.dumps({'channel': 'Only Channel', 'categories': None})),
                         {'channel': 'Only Channel', 'youtube_category': ''})

    def test_unreadable_metadata_does_not_block_recommendation(self):
        for text in (None, '{broken', '[]'):
            with self.subTest(text=text):
                self.assertEqual(self._recommend(text), {})


if __name__ == '__main__':
    unittest.main()
