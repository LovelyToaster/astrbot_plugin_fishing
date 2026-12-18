"""第六版制卡、统计及选卡回归。"""
import importlib
import random
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_hextech_fishing import Fish, make_service
from tests import test_hextech_selection as selection
from core.services import hextech_stats_service as stats
from core.services.deep_sea_map import abyss_bonus
from core.services.hextech_effects import _v4_params, describe_card
from core.services.hextech_gacha_balance import draw_probabilities
from core.services.hextech_v6 import apply_balance, price_after_cap
from core.services.hextech_service import HextechService
from manager.server import create_app


def make_card(tier, key):
    return apply_balance({"tier": tier, "effects": [
        {"id": key, "tier": tier, "params": _v4_params(key, tier, random.Random(13))}
    ]}, side=True)


def setup_stats(conn):
    importlib.import_module("core.database.migrations.085_hextech_stats").up(conn.cursor())
    conn.execute("CREATE TABLE users(user_id TEXT, is_ai INTEGER, is_system INTEGER)")
    conn.execute("INSERT INTO users VALUES ('u1',0,0)")
    conn.commit()


class Rules(unittest.TestCase):
    def test_probabilities(self):
        for tier, base in zip(("silver", "gold", "prismatic"), (.014, .017, .020)):
            for key in ("C34", tier[0].upper()+"17"):
                card = make_card(tier, key)
                self.assertIn("付费竿", describe_card(card, [1, 4]))
                service, user, _, _ = make_service(card, [], [])
                service.config["cooldown_seconds"] = 120
                for paid, star, matched in [(0, 4, False), (10, 1, False), (10, 4, True)]:
                    context = dict(paid=paid, rarity=star, top_rarity=4, quality_level=1)
                    condition = "empty" if key == "S17" and matched else "caught"
                    with patch("random.random", return_value=.99) as roll:
                        service._evaluate_hextech_premium(user, card["effects"], condition, context)
                    self.assertEqual(roll.call_count, int(bool(paid)))
                    self.assertAlmostEqual(context.get("expected", 0),
                                           base + .0018*matched if paid else 0)

    def test_segment_and_coverage(self):
        loader = selection.HextechSelectionTests()
        loader.setUp()
        self.addCleanup(loader.tearDown)
        conn = loader.repo._get_connection()
        setup_stats(conn)
        service = HextechService(loader.repo, rng=random.Random(71), daily_reset_hour=4, clock=lambda: loader.fixed_now,
                                 config=dict(stats_enabled=True, direction_experiment=True))
        first, _ = service.ensure_daily_state("u1")
        from core.services.hextech_effects import EFFECTS
        self.assertTrue(any(EFFECTS[e["id"]]["operation"] not in ("fishing", "bonus")
                            for c in first["offers"] for e in c["effects"]))
        service.choose("u1", 1)
        from datetime import timedelta
        loader.fixed_now += timedelta(minutes=10)
        service.ensure_daily_state("u1")
        minutes = [v for _, _, v in stats.active_minutes(service, 7, False)]
        self.assertEqual(sorted(minutes), [1, 9])
        with patch("core.services.hextech_effects.roll_card", side_effect=ValueError()):
            from core.services.hextech_v6 import diversify
            card = make_card("silver", "C05")
            self.assertIs(diversify(card, service.rng, False, {}, {}, set(), .15), card)

    def test_attribution(self):
        card = {"effects": [{"id": "C01", "params": {"cost_discount": .2}},
                            {"id": "C05", "params": {}}, {"id": "C06", "params": {}}],
                "gift_ids": ["C06"]}
        parts = stats.fishing_parts(card, {"price": 11, "discount": 12}, {"C05": .3, "C06": .2})
        self.assertEqual(sum(p[2]["price"] for p in parts), 11)
        self.assertEqual(parts[0][2]["discount"], 12)
        self.assertEqual(parts[2][1], "赠卡")

    def test_first_steal(self):
        from tests import test_hextech_expansion_games as games
        item = SimpleNamespace(fish_id=1, quality_level=0, quantity=2, unit_value=1000)
        thief = games.make_user("thief")
        service = games.make_service([thief, games.make_user("victim")],
            {"victim": [item]}, [SimpleNamespace(fish_id=1, name="鱼", base_value=1000, rarity=1)],
            make_card("gold", "C23"), config={"steal": {"cooldown_seconds": 0}})
        service.hextech_service.get_game_day = lambda now=None: "2026-12-18"
        with patch("random.random", return_value=0):
            self.assertEqual(service.steal_fish("thief", "victim")["first_bonus"], 220)
            self.assertEqual(service.steal_fish("thief", "victim")["first_bonus"], 0)

    def test_price_and_gift(self):
        self.assertAlmostEqual(price_after_cap(.63, "gold", 3), .4328)
        self.assertAlmostEqual(price_after_cap(.05, "gold", 6), .05)
        card = make_card("gold", "G05")
        gift = {"tier": "gold", "effects": [{"id": "G05", "params": {}}]}
        apply_balance(gift, gift=True)
        self.assertEqual(gift["effects"][0]["params"]["lucky_chance"], .1)
        self.assertEqual(card["effects"][0]["params"]["lucky_price_1_5"], .63)

    def test_deep(self):
        state = {"zone": "深渊区", "visited": list(range(6)),
                 "hextech_snapshot": {"abyss_rewards": {"DS02": 6000, "DS03": 5000, "DS04": 1200}}}
        self.assertEqual(abyss_bonus(state, False), 14600)
        self.assertEqual(abyss_bonus(state, True), 9600)
        self.assertEqual(abyss_bonus(dict(state, zone="深海区"), False), 0)

    def test_free_pool(self):
        items = [dict(weight=1, rarity=star, value=value, item_type="bait")
                 for star, value in [(1, 40), (2, 5)]]
        for key in ("C27", "P13"):
            probs = draw_probabilities(items, lambda x: x["rarity"], key, 1,
                                       value_floor=lambda x: x["value"])
            self.assertEqual(probs[id(items[0])], .5)

    def test_keep_and_stale(self):
        setup = selection.HextechSelectionTests()
        setup.setUp()
        self.addCleanup(setup.tearDown)
        db = setup.repo._get_connection()
        setup_stats(db)
        service = HextechService(setup.repo, rng=random.Random(17),
                                 config=dict(balance_v6=True, keep_enabled=True, stats_enabled=True))
        first, _ = service.ensure_daily_state("u1")
        second, status = service.reroll("u1", keep=2)
        self.assertEqual(status, "rerolled")
        self.assertEqual(second["offers"][1], first["offers"][1])
        self.assertTrue(all(c["balance_version"] == 6 for c in second["offers"]))
        self.assertEqual(setup.repo.reroll_daily_offers(
            "u1", first["game_day"], first["offers"], expected_state=first)[1], "conflict")
        count = sum(len(c["effects"]) for c in first["offers"]+second["offers"]) - len(first["offers"][1]["effects"])
        self.assertEqual(db.execute("SELECT sum(amount) FROM hextech_stats WHERE metric='shown'").fetchone()[0], count)
        self.assertEqual(service.choose("u1", 2)[1], "selected")
        self.assertEqual(service.reroll("u1", keep=1)[1], "selected")

    def test_stats_in_transaction(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        setup_stats(db)
        card = make_card("gold", "C34")
        fish = Fish(fish_id=1, name="鱼", rarity=1, min_weight=10, max_weight=20, base_value=10)
        service, user, _, _ = make_service(card, [fish], [1,0,0,0])
        hs = service.hextech_service
        hs.repository = SimpleNamespace(_get_connection=lambda: db)
        hs.stats_enabled = True
        hs.get_game_day = lambda: "2026-12-18"
        service.config["cooldown_seconds"] = 120
        with patch("random.random", side_effect=[.99, .001]):
            service.go_fish("u1", conn=db, postcommit_actions=[])
        text = stats.personal(hs, "u1", "")
        self.assertIn("高级货币到账 1", text)
        self.assertIn("高级货币期望 0.017", text)
        db.rollback()
        self.assertEqual(db.execute("SELECT count(*) FROM hextech_stats").fetchone()[0], 0)
        for _ in range(2):
            stats.write(db, "u1", hs.get_game_day(), card, "深海", {"bonus": 5}, event="same")
        self.assertIn("直接奖励 5", stats.personal(hs, "u1", "7天"))


class Admin(unittest.IsolatedAsyncioTestCase):
    async def test_stats_admin(self):
        setup = selection.HextechSelectionTests()
        setup.setUp()
        self.addCleanup(setup.tearDown)
        db = setup.repo._get_connection()
        setup_stats(db)
        service = HextechService(setup.repo, config={"stats_enabled": True})
        with db:
            stats.write(db, "u1", service.get_game_day(), {}, "手动", {"casts": 10})
        app = create_app("secret", {"hextech_service": service})
        client = app.test_client()
        path = "/admin/hextech-stats"
        self.assertEqual((await client.get(path)).status_code, 302)
        async with client.session_transaction() as session:
            session["logged_in"] = True
            session["is_admin"] = True
        self.assertEqual((await client.get(path)).status_code, 200)
        body = await (await client.get(path+"?download=csv")).get_data(as_text=True)
        self.assertIn("手动", body)
        self.assertNotIn("u1", body)

