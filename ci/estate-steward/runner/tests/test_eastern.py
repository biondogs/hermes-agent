import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import runner_common as rc  # noqa: E402


def dt(iso):
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


class EasternTest(unittest.TestCase):
    def test_rule_offsets(self):
        cases = [
            ("2026-01-15T12:00:00Z", -5, "EST"),
            ("2026-07-04T12:00:00Z", -4, "EDT"),
            ("2026-03-08T06:59:59Z", -5, "EST"),   # one second before the spring gap
            ("2026-03-08T07:00:00Z", -4, "EDT"),   # 02:00 EST -> 03:00 EDT
            ("2026-11-01T05:59:59Z", -4, "EDT"),
            ("2026-11-01T06:00:00Z", -5, "EST"),
        ]
        for iso, hours, name in cases:
            off, nm = rc._eastern_rule_offset(dt(iso))
            self.assertEqual((off.total_seconds() / 3600, nm), (hours, name), iso)

    def test_quiet_hours_edges(self):
        # 23:00 EST = 04:00Z next day; 22:59:59 EST is not quiet yet
        self.assertTrue(rc.is_quiet_hours(rc.eastern_now(dt("2026-11-27T04:00:00Z"))))
        self.assertFalse(rc.is_quiet_hours(rc.eastern_now(dt("2026-11-27T03:59:59Z"))))
        self.assertFalse(rc.is_quiet_hours(rc.eastern_now(dt("2026-11-27T12:00:00Z"))))
        self.assertTrue(rc.is_quiet_hours(rc.eastern_now(dt("2026-11-27T11:59:59Z"))))
        # 22:59 EDT (UTC-4) is 02:59Z — not quiet; 23:00 EDT is 03:00Z — quiet
        self.assertFalse(rc.is_quiet_hours(rc.eastern_now(dt("2026-07-15T02:59:00Z"))))
        self.assertTrue(rc.is_quiet_hours(rc.eastern_now(dt("2026-07-15T03:00:00Z"))))


if __name__ == "__main__":
    unittest.main()
