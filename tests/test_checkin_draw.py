import unittest
from unittest.mock import patch

from draw import checkin


class TestCheckinDraw(unittest.TestCase):
    def assert_calendar_rows(self, data, rows):
        with patch.object(checkin, '_draw_calendar', wraps=checkin._draw_calendar) as draw_calendar:
            image = checkin.draw_sign_in_image(data, '')
        _, calendar_y, first_column, days, *_ = draw_calendar.call_args.args
        self.assertEqual(image.width, checkin.WIDTH)
        self.assertEqual((first_column + days + 6) // 7, rows)
        grid_bottom = (calendar_y + checkin.WEEKDAY_HEIGHT
                       + rows * (checkin.CELL_HEIGHT + checkin.CELL_GAP) - checkin.CELL_GAP)
        self.assertGreater(image.height, grid_bottom)
        return image.height

    def test_dynamic_height_four_rows(self):
        """测试4行日历（如2021年2月，周一开始，28天）"""
        data = {
            "year": 2021,
            "month": 2,
            "days_in_month": 28,
            "signed_dates": [1, 2],
            "consecutive_days": 2,
            "today": 2,
            "reward": {
                "coins_base": 1000,
                "total_coins": 1000,
            }
        }
        self.assert_calendar_rows(data, 4)

    def test_dynamic_height_five_rows(self):
        """测试5行日历（如2026年9月，30天）"""
        data = {
            "year": 2026,
            "month": 9,
            "days_in_month": 30,
            "signed_dates": [1, 2, 3],
            "consecutive_days": 3,
            "today": 3,
            "reward": {
                "coins_base": 1000,
                "coins_linear": 300,
                "prem_base": 5,
                "total_coins": 1300,
                "total_premium": 5,
            }
        }
        self.assert_calendar_rows(data, 5)

    def test_dynamic_height_six_rows(self):
        """测试6行日历（如2026年8月，周六开始，31天），确保不会发生裁剪"""
        data = {
            "year": 2026,
            "month": 8,
            "days_in_month": 31,
            "signed_dates": [1, 5, 10, 15, 31],
            "consecutive_days": 5,
            "today": 15,
            "reward": {
                "coins_base": 1200,
                "coins_linear": 600,
                "coins_milestone": 2000,
                "prem_base": 1,
                "prem_linear": 1,
                "prem_milestone": 2,
                "total_coins": 3800,
                "total_premium": 4,
            }
        }
        normal = self.assert_calendar_rows(data, 6)
        data['reward']['coins_milestone'] = 987_654_321_000
        data['reward']['total_coins'] = 987_654_322_800
        self.assertGreaterEqual(self.assert_calendar_rows(data, 6), normal)

    def test_no_reward_rendering(self):
        """测试未附带奖励详情时的渲染（紧凑自适应高度）"""
        data = {
            "year": 2026,
            "month": 8,
            "days_in_month": 31,
            "signed_dates": [15],
            "consecutive_days": 1,
            "today": 15,
            "reward": {}
        }
        without_reward = self.assert_calendar_rows(data, 6)
        data['reward'] = {'coins_base': 1000, 'total_coins': 1000}
        self.assertGreater(self.assert_calendar_rows(data, 6), without_reward)


if __name__ == "__main__":
    unittest.main()
