import importlib
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_hextech_fishing import Fish, FishingService, make_service
from core.database.nine_star_pool import EXISTING, POOL_NAME, provision


class NineStarFishingTests(unittest.TestCase):
    def test_overflow_probability_and_limits(self):
        formula = FishingService._overflow_breakthrough_chance
        self.assertEqual(formula(0.8, 4), 0)
        self.assertAlmostEqual(formula(1.06, 3.916), 0.02867725339433902)
        self.assertAlmostEqual(formula(1.3462, 5.0242744), 0.05247503744107174)
        self.assertLess(formula(100, 1000000), 0.0976)

    def test_overflow_bypasses_exhausted_quota_without_a_card(self):
        fish3, fish4 = Fish(1, "普通鱼", 3, 50, 10, 10), Fish(2, "稀有鱼", 4, 100, 10, 10)
        service, _, zone, _ = make_service(None, [fish3, fish4], [0, 0, .5, .5, 0, 0], quota=0)
        service.config["fishing"] = {"overflow_breakthrough_enabled": True}
        service.buff_repo.get_all_active_by_user = lambda _: [SimpleNamespace(
            buff_type="RARE_FISH_BOOST", payload='{"multiplier": 1.06}')]
        with patch("core.services.fishing_service.random.random", side_effect=[0.0, 0.0]), \
                patch("core.services.fishing_service.random.choices", return_value=[3]):
            result = service.go_fish("u1")
        self.assertEqual(result["fish"]["rarity"], 4)
        self.assertEqual(zone.rare_fish_caught_this_cycle, 1)

    def test_disabled_overflow_keeps_quota_exhausted(self):
        fish3, fish4 = Fish(1, "普通鱼", 3, 50, 10, 10), Fish(2, "稀有鱼", 4, 100, 10, 10)
        service, _, _, _ = make_service(None, [fish3, fish4], [0, 0, .5, .5, 0, 0], quota=0)
        service.buff_repo.get_all_active_by_user = lambda _: [SimpleNamespace(
            buff_type="RARE_FISH_BOOST", payload='{"multiplier": 1.06}')]
        with patch("core.services.fishing_service.random.random", return_value=0.0), \
                patch("core.services.fishing_service.random.choices", return_value=[2]):
            result = service.go_fish("u1")
        self.assertEqual(result["fish"]["rarity"], 3)

    def test_overflow_does_not_create_missing_zone_fish(self):
        fish3 = Fish(1, "普通鱼", 3, 50, 10, 10)
        service, _, _, _ = make_service(None, [fish3], [0, 0, .5, .5, 0, 0], quota=0)
        service.config["fishing"] = {"overflow_breakthrough_enabled": True}
        service.buff_repo.get_all_active_by_user = lambda _: [SimpleNamespace(
            buff_type="RARE_FISH_BOOST", payload='{"multiplier": 1.06}')]
        with patch("core.services.fishing_service.random.random", return_value=0.0), \
                patch("core.services.fishing_service.random.choices", return_value=[2]):
            result = service.go_fish("u1")
        self.assertEqual(result["fish"]["rarity"], 3)

    def test_equipment_species_reroll_selects_higher_value_same_star(self):
        low, high = Fish(1, "便宜鱼", 3, 50, 10, 10), Fish(2, "贵鱼", 3, 100, 10, 10)
        service, _, _, _ = make_service(None, [low, high], [0, 0, 1, 0, 0, 0])
        service.inventory_repo.get_user_equipped_rod = lambda _, **kwargs: SimpleNamespace(rod_id=1, refine_level=1)
        service.item_template_repo.get_rod_by_id = lambda _: SimpleNamespace(
            rarity=9, bonus_fish_quality_modifier=1, bonus_fish_quantity_modifier=1,
            bonus_rare_fish_chance=0, bonus_species_reroll_chance=1)
        with patch("core.services.fishing_service.random.random", side_effect=[0, 0]), \
                patch("core.services.fishing_service.random.choices", return_value=[2]), \
                patch.object(service.fish_weight_service, "choose_fish", side_effect=[low, high]):
            result = service.go_fish("u1")
        self.assertEqual(result["fish"]["name"], "贵鱼")


class NineStarProvisionTests(unittest.TestCase):
    def make_db(self):
        db = sqlite3.connect(":memory:")
        db.executescript("""
        CREATE TABLE rods (rod_id INTEGER PRIMARY KEY, name TEXT UNIQUE, description TEXT, rarity INTEGER,
            source TEXT, bonus_fish_quality_modifier REAL, bonus_fish_quantity_modifier REAL,
            bonus_rare_fish_chance REAL, durability INTEGER);
        CREATE TABLE accessories (accessory_id INTEGER PRIMARY KEY, name TEXT UNIQUE, description TEXT, rarity INTEGER,
            slot_type TEXT, bonus_fish_quality_modifier REAL, bonus_fish_quantity_modifier REAL,
            bonus_rare_fish_chance REAL, bonus_coin_modifier REAL);
        CREATE TABLE gacha_pools (gacha_pool_id INTEGER PRIMARY KEY, name TEXT UNIQUE, description TEXT,
            cost_coins INTEGER, cost_premium_currency INTEGER, is_limited_time INTEGER, open_until TEXT);
        CREATE TABLE gacha_pool_items (gacha_pool_item_id INTEGER PRIMARY KEY, gacha_pool_id INTEGER,
            item_type TEXT, item_id INTEGER, quantity INTEGER, weight INTEGER,
            FOREIGN KEY(gacha_pool_id) REFERENCES gacha_pools(gacha_pool_id));
        """)
        migration = importlib.import_module("core.database.migrations.072_add_equipment_species_reroll")
        migration.up(db.cursor())
        for (kind, rarity), names in EXISTING.items():
            table = "rods" if kind == "rod" else "accessories"
            db.executemany("INSERT INTO {} (name,rarity) VALUES (?,?)".format(table), [(name, rarity) for name in names])
        db.commit()
        return db

    def test_dry_run_rollback_and_transactional_apply(self):
        db = self.make_db()
        result = provision(db)
        self.assertEqual((result["entries"], result["weight"]), (22, 10000))
        self.assertEqual(db.execute("SELECT count(*) FROM gacha_pools").fetchone()[0], 0)
        result = provision(db, apply=True)
        self.assertEqual(db.execute("SELECT cost_coins FROM gacha_pools WHERE name=?", (POOL_NAME,)).fetchone()[0], 1200000)
        self.assertEqual(db.execute("SELECT sum(weight),count(*) FROM gacha_pool_items").fetchone(), (10000, 22))
        with self.assertRaises(ValueError):
            provision(db, apply=True)
        self.assertEqual(db.execute("SELECT count(*) FROM gacha_pools").fetchone()[0], 1)

    def test_missing_existing_item_aborts_without_partial_data(self):
        db = self.make_db()
        db.execute("DELETE FROM rods WHERE name='深渊主宰'")
        db.commit()
        with self.assertRaises(ValueError):
            provision(db, apply=True)
        self.assertEqual(db.execute("SELECT count(*) FROM gacha_pools").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT count(*) FROM rods WHERE rarity=9").fetchone()[0], 0)
