import sqlite3
import unittest
from datetime import datetime, timezone

from core.services.stock.legacy_settlement import preview_legacy_settlement


class LegacySettlementTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE users (user_id TEXT PRIMARY KEY);
            CREATE TABLE commodities (commodity_id TEXT PRIMARY KEY);
            CREATE TABLE exchange_prices (
                price_id INTEGER, commodity_id TEXT, price INTEGER, created_at TEXT
            );
            CREATE TABLE user_commodities (
                instance_id INTEGER, user_id TEXT, commodity_id TEXT,
                quantity INTEGER, expires_at TEXT
            );
            CREATE TABLE market (
                market_id INTEGER, user_id TEXT, item_type TEXT, item_id INTEGER,
                quantity INTEGER, expires_at TEXT
            );
            INSERT INTO users VALUES ('u1');
            INSERT INTO commodities VALUES ('fish');
            INSERT INTO exchange_prices VALUES
                (1, 'fish', 20, '2026-11-22 00:00:00'),
                (2, 'fish', 25, '2026-11-22T08:00:00+00:00'),
                (3, 'fish', 50, '2026-11-22T09:00:00+00:00');
            INSERT INTO user_commodities VALUES
                (1, 'u1', 'fish', 2, '2026-11-22 00:00:00'),
                (2, 'u1', 'fish', 3, '2026-11-22 01:00:00');
            INSERT INTO market VALUES
                (2, 'u1', 'commodity', 'fish', 4, '2026-11-22T09:00:00Z'),
                (3, 'u1', 'rod', 10, 1, NULL);
        """)
        self.cutoff = datetime(2026, 11, 22, 8, tzinfo=timezone.utc)
        self.conn.execute("BEGIN")

    def test_preview_prices_batches_without_writing(self):
        changes = self.conn.total_changes
        rows = preview_legacy_settlement(self.conn, self.cutoff)
        self.assertEqual(
            [(row.source, row.source_id, row.amount) for row in rows],
            [("inventory", 1, 0), ("inventory", 2, 75), ("market", 2, 100)],
        )
        self.assertEqual(self.conn.total_changes, changes)

    def test_rejects_missing_expiry_or_price(self):
        self.conn.execute("UPDATE market SET expires_at = NULL WHERE market_id = 2")
        with self.assertRaisesRegex(ValueError, "market/2"):
            preview_legacy_settlement(self.conn, self.cutoff)
        self.conn.execute("DELETE FROM exchange_prices")
        with self.assertRaisesRegex(ValueError, "inventory/2"):
            preview_legacy_settlement(self.conn, self.cutoff)
