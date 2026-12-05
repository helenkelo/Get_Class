from datetime import datetime, timedelta, timezone
import unittest

from form_automation.configuration import ConfigError
from form_automation.scheduling import normalize_absolute, parse_absolute


class HumanScheduleTests(unittest.TestCase):
    def test_accepts_familiar_24_hour_format(self):
        expected = datetime(2026, 12, 5, 21, 15, tzinfo=timezone(timedelta(hours=8))).astimezone(timezone.utc)
        for value in (
            "2026-12-05 21:15",
            "2026/12/05 21:15",
            "2026-12-05T21:15:00+08:00",
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_absolute(value, "Asia/Shanghai"), expected)

    def test_normalizes_single_digit_components_and_minutes(self):
        self.assertEqual(normalize_absolute("2026/12/5 2:5", "Asia/Shanghai"), "2026-12-05 02:05")

    def test_rejects_three_digit_hour_with_actionable_message(self):
        with self.assertRaisesRegex(ConfigError, "YYYY-MM-DD HH:MM"):
            parse_absolute("2026-12-05 021:15", "Asia/Shanghai")

    def test_rejects_invalid_24_hour_value(self):
        with self.assertRaisesRegex(ConfigError, "YYYY-MM-DD HH:MM"):
            parse_absolute("2026-12-05 24:00", "Asia/Shanghai")


if __name__ == "__main__":
    unittest.main()
