import asyncio
import importlib
import os
import sys
import tempfile
import types
import unittest
from dataclasses import fields
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch


if "astrbot" not in sys.modules:
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = SimpleNamespace(
        debug=lambda *args, **kwargs: None,
        info=lambda *args, **kwargs: None,
        warning=lambda *args, **kwargs: None,
        error=lambda *args, **kwargs: None,
    )
    astrbot.api = api
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api


from core.repositories.sqlite_statistics_repo import SqliteStatisticsRepository
from core.repositories.sqlite_user_repo import SqliteUserRepository
from core.domain.models import User
from core.services.statistics_service import get_period_range
from draw.statistics import draw_period_report_image, draw_period_report_image_async, format_number


class PeriodStatisticsTests(unittest.TestCase):
    def test_coin_format_preserves_negative_sign_and_magnitude(self):
        for value, expected in ((-81703563, "-81.7M"), (-10000, "-10K"),
                                (-9999, "-9999"), (81703563, "81.7M")):
            with self.subTest(value=value):
                self.assertEqual(format_number(value), expected)

    def test_scheduled_report_delivery_survives_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "reports.db")
            first = SqliteStatisticsRepository(path)
            second = SqliteStatisticsRepository(path)
            migration = importlib.import_module(
                "core.database.migrations.078_add_scheduled_report_deliveries"
            )
            with first._get_connection() as conn:
                migration.up(conn.cursor())
            slot = datetime(2026, 11, 8, 22)
            try:
                self.assertTrue(first.claim_report_delivery("today", slot))
                self.assertFalse(second.claim_report_delivery("today", slot))
                first.finish_report_delivery("today", slot, "sent")
                self.assertFalse(second.claim_report_delivery("today", slot))
                self.assertTrue(second.claim_report_delivery("week", slot))
                status = second._get_connection().execute(
                    "SELECT status FROM scheduled_report_deliveries WHERE report_kind = 'today'"
                ).fetchone()[0]
                self.assertEqual(status, "sent")
            finally:
                first._get_connection().close()
                second._get_connection().close()

    def setUp(self):
        self.repo = SqliteStatisticsRepository(":memory:")
        conn = self.repo._get_connection()
        conn.executescript(
            """
            CREATE TABLE users (
                user_id TEXT PRIMARY KEY,
                nickname TEXT,
                is_system INTEGER DEFAULT 0
            );
            CREATE TABLE statistics_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                target_id TEXT,
                action_type TEXT NOT NULL,
                success INTEGER NOT NULL DEFAULT 1,
                fish_count INTEGER NOT NULL DEFAULT 0,
                coin_amount INTEGER NOT NULL DEFAULT 0,
                details TEXT,
                created_at TIMESTAMP NOT NULL
            );
            """
        )
        conn.executemany(
            "INSERT INTO users(user_id, nickname, is_system) VALUES (?, ?, ?)",
            [("u1", "甲", 0), ("u2", "乙", 0), ("SYSTEM", "系统", 1)],
        )

    def test_report_aggregates_each_requested_leader(self):
        self.repo.add_log("u1", "coin_earn", coin_amount=1000)
        self.repo.add_log("u2", "coin_earn", coin_amount=2000)
        self.repo.add_log("u1", "coin_spend", coin_amount=-300)
        self.repo.add_log("u2", "coin_spend", coin_amount=-500)
        self.repo.add_log("u1", "fish", fish_count=4, coin_amount=400)
        self.repo.add_log("u2", "fish", fish_count=2, coin_amount=1000)
        self.repo.add_log("u1", "steal", fish_count=4, coin_amount=80)
        self.repo.add_log("u2", "steal", fish_count=1, coin_amount=20)
        self.repo.add_log("u2", "electric_fish", fish_count=3, coin_amount=120)

        start, end = get_period_range("today")
        report = self.repo.get_period_report(start, end)

        self.assertEqual(report["coins_earned"]["nickname"], "乙")
        self.assertEqual(report["coins_spent"]["amount"], 500)
        self.assertEqual(report["coins_net"]["nickname"], "乙")
        self.assertEqual(report["coins_net"]["earned"], 2000)
        self.assertEqual(report["coins_net"]["spent"], 500)
        self.assertEqual(report["coins_net"]["amount"], 1500)
        self.assertEqual(report["fishing"]["nickname"], "甲")
        self.assertEqual(report["fishing"]["count"], 4)
        self.assertEqual(report["steal"]["nickname"], "甲")
        self.assertEqual(report["steal"]["count"], 4)
        self.assertEqual(report["electric_fish"]["nickname"], "乙")
        self.assertEqual(report["electric_fish"]["count"], 3)
        self.assertEqual(report["totals"]["fish_count"], 6)
        self.assertEqual(report["totals"]["steal_count"], 5)
        self.assertEqual(report["totals"]["electric_fish_count"], 3)

    def test_report_counts_sale_proceeds_once_and_excludes_fish_estimates(self):
        self.repo.add_log("u1", "coin_earn", coin_amount=20)
        self.repo.add_log("u1", "sell_fish", details={"sold_value": 20})
        self.repo.add_log("u1", "coin_spend", coin_amount=-40)
        self.repo.add_log("u1", "sell_fish", fish_count=2,
                          details={"sold_value": 100, "sold_premium": 50})
        self.repo.add_log("u1", "sell_fish", fish_count=3, coin_amount=60,
                          details={"sold_value": 60, "sold_premium": 0})
        self.repo.add_log("u2", "sell_fish", details={"sold_value": 0, "sold_premium": 999})
        self.repo.add_log("u2", "sell_fish", success=False, coin_amount=500)
        self.repo.add_log("u2", "fish", fish_count=5, coin_amount=1000)
        self.repo.add_log("SYSTEM", "sell_fish", coin_amount=1000)
        with self.repo._get_connection() as conn:
            conn.execute("UPDATE statistics_logs SET details='broken' WHERE action_type='fish'")
            conn.execute(
                """INSERT INTO statistics_logs (user_id, action_type, details, created_at)
                   SELECT 'u2', 'sell_fish', 'broken', MAX(created_at) FROM statistics_logs"""
            )

        start, end = get_period_range("today")
        report = self.repo.get_period_report(start, end)

        self.assertEqual(report["coins_earned"]["amount"], 180)
        self.assertEqual(report["coins_net"], {
            "user_id": "u1", "nickname": "甲", "earned": 180, "spent": 40, "amount": 140,
        })
        self.assertEqual(report["totals"]["coins_earned"], 180)
        self.assertEqual(report["fishing"]["value"], 1000)
        self.assertEqual(self.repo.get_user_summary("u1", start, end)["sell_fish_cnt"], 5)

    def test_report_image_is_written(self):
        data = {
            "period_label": "今天",
            "coins_net": {
                "nickname": "甲",
                "earned": 1000,
                "spent": 81704563,
                "amount": -81703563,
            },
            "fishing": {"nickname": "甲", "count": 4, "value": 400},
            "steal": None,
            "electric_fish": None,
            "totals": {
                "coins_earned": 1000,
                "coins_spent": 0,
                "fish_count": 4,
                "steal_count": 0,
                "electric_fish_count": 0,
            },
        }
        fd, output_path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        os.remove(output_path)
        try:
            draw_period_report_image(data, output_path)
            from PIL import Image

            with Image.open(output_path) as image:
                self.assertEqual(image.width, 800)
                self.assertGreater(image.height, 380)
                self.assertIn((214, 231, 245), {color for _, color in image.getcolors(65536)})
        finally:
            if os.path.exists(output_path):
                os.remove(output_path)

    def test_user_summary_excludes_fishing_and_balance_logs(self):
        self.repo.add_log("u1", "fish", fish_count=20, coin_amount=500)
        self.repo.add_log("u1", "coin_earn", coin_amount=500)
        self.repo.add_log("u1", "coin_spend", coin_amount=-100)
        self.repo.add_log("u1", "steal", fish_count=2, success=True)
        self.repo.add_log("u1", "electric_fish", fish_count=0, success=False)
        self.repo.add_log("u1", "sell_fish", fish_count=3)

        start, end = get_period_range("today")
        summary = self.repo.get_user_summary("u1", start, end)

        self.assertEqual(summary["total_actions"], 3)
        self.assertEqual(summary["steal_count"], 1)
        self.assertEqual(summary["electric_fish_count"], 1)
        self.assertEqual(summary["sell_fish_count"], 1)
        self.assertEqual(summary["success_count"], 1)
        self.assertEqual(summary["fail_count"], 1)
        self.assertEqual(summary["fish_count"], 5)

    def test_statistics_leaderboard_excludes_fishing_and_balance_logs(self):
        self.repo.add_log("u1", "fish", fish_count=100)
        self.repo.add_log("u1", "coin_earn", coin_amount=1000)
        self.repo.add_log("u1", "steal", fish_count=1)
        self.repo.add_log("u2", "steal", fish_count=2)
        self.repo.add_log("u2", "electric_fish", fish_count=3)

        start, end = get_period_range("today")
        leaderboard = self.repo.get_leaderboard(start, end, limit=5)

        self.assertEqual([row["user_id"] for row in leaderboard], ["u2", "u1"])
        self.assertEqual(leaderboard[0]["total_actions"], 2)
        self.assertEqual(leaderboard[0]["fish_count"], 5)
        self.assertEqual(leaderboard[1]["total_actions"], 1)
        self.assertEqual(leaderboard[1]["fish_count"], 1)

    def test_async_report_fetches_avatar_before_drawing(self):
        data = {
            "period_label": "今天",
            "coins_earned": {"user_id": "u1", "nickname": "甲", "amount": 100},
            "coins_spent": None,
            "fishing": {"user_id": "u1", "nickname": "甲", "count": 2, "value": 50},
            "steal": None,
            "electric_fish": None,
        }
        fd, output_path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        os.remove(output_path)
        calls = []

        async def fake_get_user_avatar(user_id, data_dir, avatar_size, avatar_config):
            calls.append((user_id, data_dir, avatar_size, avatar_config))
            from PIL import Image

            return Image.new("RGBA", (avatar_size, avatar_size), (80, 140, 220, 255))

        try:
            with patch("draw.statistics.get_user_avatar", side_effect=fake_get_user_avatar):
                asyncio.run(
                    draw_period_report_image_async(
                        data, output_path, "avatar-data", {"source": "qq"}
                    )
                )
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "u1")
            self.assertEqual(calls[0][1], "avatar-data")
            self.assertEqual(calls[0][2], 46)
            self.assertEqual(calls[0][3], {"source": "qq"})
            from PIL import Image

            with Image.open(output_path) as image:
                self.assertIn((80, 140, 220), {color for _, color in image.getcolors(65536)})
        finally:
            if os.path.exists(output_path):
                os.remove(output_path)

    def test_user_repository_records_balance_delta(self):
        class StatsRecorder:
            def __init__(self):
                self.logs = []

            def add_log(self, **kwargs):
                self.logs.append(kwargs)

        stats = StatsRecorder()
        repo = SqliteUserRepository(":memory:", statistics_repo=stats)
        columns = [field.name for field in fields(User)]
        definition = ", ".join(
            ["user_id TEXT PRIMARY KEY"]
            + [f"{column} TEXT" for column in columns if column != "user_id"]
        )
        repo._get_connection().execute(f"CREATE TABLE users ({definition})")
        user = User(user_id="u1", created_at=datetime.now(), nickname="甲", coins=10)
        repo.add(user)
        self.assertTrue(repo.adjust_balance(user.user_id, coins_delta=32))

        self.assertEqual(len(stats.logs), 1)
        self.assertEqual(stats.logs[0]["action_type"], "coin_earn")
        self.assertEqual(stats.logs[0]["coin_amount"], 32)


if __name__ == "__main__":
    unittest.main()
