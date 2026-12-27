"""Bilibili files a submission sent to a top-level zone under 日常, so never offer one."""
import unittest

from modules.ai_enhancer import _rule_based_partition_fallback, flatten_bilibili_partitions
from modules.bilibili_zones import get_zone_list_sub


class BilibiliLeafPartitionTests(unittest.TestCase):
    def setUp(self):
        self.zones = get_zone_list_sub()
        self.partitions = flatten_bilibili_partitions(self.zones)
        self.ids = [partition['id'] for partition in self.partitions]

    def test_only_sub_zones_are_offered_once(self):
        subs = {str(sub['tid']) for zone in self.zones if zone.get('tid') != 202
                for sub in zone.get('sub') or [] if sub.get('tid')}
        self.assertEqual(set(self.ids), subs)
        self.assertEqual(len(self.ids), len(set(self.ids)))
        for top_level in ('4', '36', '160', '188', '217'):
            self.assertNotIn(top_level, self.ids)

    def test_news_zone_for_certified_accounts_is_not_offered(self):
        news = next(zone for zone in self.zones if zone.get('tid') == 202)
        self.assertEqual({sub['tid'] for sub in news['sub']}, {203, 204, 205, 206})
        self.assertFalse({'202', '203', '204', '205', '206'} & set(self.ids))
        # Entertainment, film and animation news are ordinary zones.
        for open_zone in ('184', '170', '51'):
            self.assertIn(open_zone, self.ids)

    def test_zones_listed_at_both_levels_stay_available(self):
        parents = {partition['id']: partition['parent_name'] for partition in self.partitions}
        self.assertEqual((parents['17'], parents['138']), ('游戏', '生活'))

    def test_keyword_fallback_still_finds_a_sub_zone(self):
        for text in ('翻唱', '舞蹈', '电影', '电竞', '游戏', '数码', '科技', 'vlog', '美食', '旅行', '宠物', '生活',
                     '教程', '科普', '知识'):
            with self.subTest(text):
                self.assertIn(_rule_based_partition_fallback(text, '', self.partitions), self.ids)


if __name__ == '__main__':
    unittest.main()
