import unittest

from backend.time_status import day_time_status, is_no_tech_day, session_counts_toward_elapsed


class NoTechDayTimeStatusTests(unittest.TestCase):
    def test_sunday_is_no_tech_when_gaming_days_are_mon_wed_fri_sat(self):
        # Monday=0 ... Sunday=6. Child rules: Mon, Wed, Fri, Sat.
        self.assertTrue(is_no_tech_day([0, 2, 4, 5], weekday=6))
        self.assertFalse(is_no_tech_day([0, 2, 4, 5], weekday=0))
        self.assertFalse(is_no_tech_day([0, 2, 4, 5], weekday=5))

    def test_no_tech_day_with_no_play_has_zero_time_left_and_no_overtime(self):
        status = day_time_status(elapsed_seconds=0, daily_limit_minutes=150, is_no_tech_day=True)
        self.assertEqual(status["time_left_seconds"], 0.0)
        self.assertEqual(status["over_limit_seconds"], 0.0)

    def test_no_tech_day_play_counts_entirely_as_overtime(self):
        status = day_time_status(elapsed_seconds=12 * 60, daily_limit_minutes=150, is_no_tech_day=True)
        self.assertEqual(status["time_left_seconds"], 0.0)
        self.assertEqual(status["over_limit_seconds"], 12 * 60)

    def test_tech_day_still_uses_daily_limit(self):
        status = day_time_status(elapsed_seconds=30 * 60, daily_limit_minutes=150, is_no_tech_day=False)
        self.assertEqual(status["time_left_seconds"], 120 * 60)
        self.assertEqual(status["over_limit_seconds"], 0.0)

    def test_sessions_before_parent_reset_do_not_count(self):
        self.assertFalse(
            session_counts_toward_elapsed("2026-09-21T10:00:00", "2026-09-21T18:00:00")
        )
        self.assertTrue(
            session_counts_toward_elapsed("2026-09-21T18:01:00", "2026-09-21T18:00:00")
        )
        self.assertTrue(session_counts_toward_elapsed("2026-09-21T10:00:00", ""))

    def test_tech_day_over_limit_still_counts_past_the_daily_cap(self):
        status = day_time_status(elapsed_seconds=180 * 60, daily_limit_minutes=150, is_no_tech_day=False)
        self.assertEqual(status["time_left_seconds"], 0.0)
        self.assertEqual(status["over_limit_seconds"], 30 * 60)


if __name__ == "__main__":
    unittest.main()
