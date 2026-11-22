import logging
import sqlite3
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

if "astrbot.api" not in sys.modules:
    astrbot = sys.modules.setdefault("astrbot", types.ModuleType("astrbot"))
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger(__name__)
    astrbot.api = sys.modules["astrbot.api"] = api

from core.database.time_values import server_time_sql
from core.utils import GAME_TIMEZONE, as_game_time, get_naive_now, get_today
from core.domain.bank_models import DepositRecord
from core.domain.loan_models import Loan
from core.domain.models import FestivalEvent
from core.repositories.sqlite_bank_repo import SqliteBankRepository
from core.services.shop_service import ShopService


class BusinessClockTests(unittest.TestCase):
    def test_business_day_crosses_year_at_utc_eight_not_host_midnight(self):
        now = datetime(2026, 12, 31, 16, tzinfo=timezone.utc)
        with patch("core.utils.get_now", return_value=now):
            self.assertEqual(get_today().isoformat(), "2027-01-01")
            self.assertEqual(get_naive_now(), datetime(2027, 1, 1))
        self.assertEqual(as_game_time("2026-12-31T16:00:00Z"), datetime(2027, 1, 1, tzinfo=GAME_TIMEZONE))
        self.assertEqual(as_game_time(b"2027-01-01 00:00:00", naive=True), datetime(2027, 1, 1))

    def test_bank_and_loan_deadlines_use_the_same_instant_for_offset_and_legacy_times(self):
        deadline = datetime(2026, 12, 31, 16, tzinfo=timezone.utc)
        deposit = DepositRecord(end_date=deadline)
        loan = Loan(lender_id="SYSTEM", due_date=deadline)
        parser = SqliteBankRepository.__new__(SqliteBankRepository)
        self.assertEqual(parser._parse_datetime(deadline.isoformat()), datetime(2026, 12, 31, 8))
        with patch("core.utils.get_now", return_value=deadline - timedelta(seconds=1)):
            self.assertFalse(deposit.is_matured())
            self.assertFalse(loan.is_overdue())
        with patch("core.utils.get_now", return_value=deadline):
            self.assertTrue(deposit.is_matured())
            self.assertFalse(loan.is_overdue())
        with patch("core.utils.get_now", return_value=deadline + timedelta(seconds=1)):
            self.assertTrue(loan.is_overdue())

    def test_sql_expiry_treats_legacy_and_offset_values_as_the_same_instant(self):
        with sqlite3.connect(":memory:") as conn:
            conn.execute("CREATE TABLE deadlines(id INTEGER, deadline TEXT)")
            conn.executemany("INSERT INTO deadlines VALUES (?, ?)", [
                (1, "2026-12-31 08:00:00"), (2, "2026-12-31T16:00:00Z"),
                (3, "2027-01-01T00:00:00+08:00"), (4, "2026-12-31 07:59:59"),
                (5, "2026-12-31 08:00:01"),
            ])
            now = "2026-12-31T16:00:00+00:00"
            expired = conn.execute(f"SELECT id FROM deadlines WHERE {server_time_sql('deadline')} < julianday(?)", (now,)).fetchall()
            future = conn.execute(f"SELECT id FROM deadlines WHERE {server_time_sql('deadline')} > julianday(?)", (now,)).fetchall()
            self.assertEqual(expired, [(4,)])
            self.assertEqual(future, [(5,)])
        with self.assertRaises(ValueError):
            server_time_sql("deadline); DROP TABLE users")

    def test_festival_and_shop_windows_normalize_offsets_before_comparison(self):
        start = datetime(2026, 12, 31, 16, tzinfo=timezone.utc)
        event = FestivalEvent(1, "跨年", start_time=start, end_time=start + timedelta(hours=1))
        self.assertTrue(event.is_active(datetime(2027, 1, 1, 0, 30)))
        self.assertFalse(event.is_active(datetime(2026, 12, 31, 23, 59)))
        shop = ShopService(None, None, None)
        item = {"is_active": True, "start_time": start.isoformat(),
                "end_time": (start + timedelta(hours=1)).isoformat()}
        with patch("core.utils.get_now", return_value=start + timedelta(minutes=30)):
            self.assertIsNone(shop._check_item_availability(item))
        with patch("core.utils.get_now", return_value=start - timedelta(seconds=1)):
            self.assertEqual(shop._check_item_availability(item), "商品尚未开售")
