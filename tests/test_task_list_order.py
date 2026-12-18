import sqlite3
import unittest
from unittest.mock import patch

from modules import task_manager as tm


class _NoCloseConnection:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


class TaskListOrderTests(unittest.TestCase):
    """Tasks admitted in the same second must keep their admission order."""

    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('CREATE TABLE tasks (id TEXT PRIMARY KEY, youtube_url TEXT, status TEXT, '
                          'created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)')
        # UUID-like IDs whose lexical order disagrees with insertion order.
        self.ids = ['f3', 'a1', 'c7', '0b', '9e', '5d']
        self.conn.execute("INSERT INTO tasks VALUES ('older', 'u', 'pending', '2026-01-01 00:00:00')")
        for i in self.ids:
            self.conn.execute("INSERT INTO tasks VALUES (?, 'u', 'pending', '2026-01-01 00:00:05')", (i,))
        self.conn.commit()
        self.patcher = patch.object(tm, 'get_db_connection', return_value=_NoCloseConnection(self.conn))
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.conn.close()

    def test_list_shows_newest_admission_first_within_same_second(self):
        expected = list(reversed(self.ids)) + ['older']
        self.assertEqual([t['id'] for t in tm.get_all_tasks()], expected)
        page = tm.get_tasks_paginated(page=1, per_page=4)
        self.assertEqual([t['id'] for t in page['tasks']], expected[:4])
        # Status lookups keep same-second ties in admission order so the queue can stably sort them.
        self.assertEqual([t['id'] for t in tm.get_tasks_by_status('pending')], self.ids + ['older'])

    def test_queue_sort_starts_with_first_admitted(self):
        pending = tm.get_tasks_by_status('pending')
        pending.sort(key=lambda x: x['created_at'])  # same sort the processor applies
        self.assertEqual([t['id'] for t in pending], ['older'] + self.ids)


if __name__ == '__main__':
    unittest.main()
