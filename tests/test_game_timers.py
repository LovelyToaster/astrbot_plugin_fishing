import asyncio
import logging
import sys
import types
import unittest
from dataclasses import fields
from unittest.mock import patch

if "astrbot.api" not in sys.modules:
    astrbot = sys.modules.setdefault("astrbot", types.ModuleType("astrbot"))
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger(__name__)
    astrbot.api = sys.modules["astrbot.api"] = api

from core.domain.models import User
from core.repositories.sqlite_user_repo import SqliteUserRepository
from core.scheduling import OneShotTimers
from core.services.ai.broadcast_helper import BroadcastHelper
from core.services.blackjack_service import (
    BlackjackGame, BlackjackGameState, BlackjackPlayer, BlackjackService,
    Card, CardSuit, PlayerState,
)
from core.services.sicbo_service import SicboService
from core.utils import get_now


class GameTimerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.repo = SqliteUserRepository(":memory:")
        self.conn = self.repo._get_connection()
        self.addCleanup(self.conn.close)
        columns = [field.name for field in fields(User) if field.name != "user_id"]
        self.conn.execute(f"CREATE TABLE users (user_id TEXT PRIMARY KEY, {', '.join(columns)})")
        for user_id in ("first", "second"):
            self.repo.add(User(user_id=user_id, nickname=user_id, coins=1000, created_at=get_now()))
        self.timers = OneShotTimers()

    async def test_manual_sicbo_settlement_cannot_cancel_new_round_or_pay_twice(self):
        game = SicboService(self.repo, None, {}, timers=self.timers)
        announced = asyncio.Event()
        release = asyncio.Event()

        async def announce(_session, _result):
            announced.set()
            await release.wait()

        game.set_message_callback(announce)
        game.start_new_game("group", {"origin": "group"})
        old_round = game.games["group"]
        self.assertTrue(game.place_bet("first", "大", 100, "group")["success"])
        with patch("core.services.sicbo_service.random.randint", side_effect=[6, 5, 4, 6, 5, 4]):
            settlement = asyncio.create_task(game.force_settle_game("group"))
            await asyncio.wait_for(announced.wait(), timeout=1)
            self.assertFalse((await game._finish_round("group", old_round))["success"])
            self.assertTrue(game.start_new_game("group")["success"])
            new_round = game.games["group"]
            release.set()
            self.assertTrue((await settlement)["success"])
            self.timers.begin_draining()
            self.assertTrue(await self.timers.drain(timeout=1))
        self.assertTrue(new_round.is_settled)
        self.assertEqual(self.repo.get_by_id("first").coins, 1100)

    async def test_sicbo_failed_payout_rolls_back_and_keeps_same_dice_on_retry(self):
        game = SicboService(self.repo, None, {}, timers=self.timers)
        game.start_new_game("group")
        for user_id in ("first", "second"):
            self.assertTrue(game.place_bet(user_id, "大", 100, "group")["success"])
        self.conn.execute("""
            CREATE TRIGGER reject_payout BEFORE UPDATE OF coins ON users
            WHEN OLD.user_id = 'second'
            BEGIN SELECT RAISE(ABORT, 'injected payout failure'); END
        """)
        with patch("core.services.sicbo_service.random.randint", side_effect=[6, 5, 4]) as roll:
            self.assertFalse((await game.force_settle_game("group"))["success"])
            self.assertEqual(self.repo.get_by_id("first").coins, 900)
            self.assertEqual(self.repo.get_by_id("second").coins, 900)
            self.assertFalse(game.start_new_game("group")["success"])
            self.conn.execute("DROP TRIGGER reject_payout")
            self.timers.begin_draining()
            self.assertTrue(await self.timers.drain(timeout=1))
            self.assertEqual(roll.call_count, 3)
        self.assertTrue(game.games["group"].is_settled)
        self.assertEqual(self.repo.get_by_id("first").coins, 1100)
        self.assertEqual(self.repo.get_by_id("second").coins, 1100)

    async def test_blackjack_stale_main_hand_timer_cannot_act_on_split_hand(self):
        service = BlackjackService(self.repo, None, {}, timers=self.timers)
        self.assertTrue(self.repo.adjust_balance("first", coins_delta=-200))
        player = BlackjackPlayer(
            "first", "first", 100,
            hand=[Card(CardSuit.SPADE, "10"), Card(CardSuit.HEART, "8")],
            state=PlayerState.STOOD,
            is_split=True, split_bet=100, playing_split_hand=True, split_state=PlayerState.PLAYING,
            split_hand=[Card(CardSuit.SPADE, "10"), Card(CardSuit.HEART, "9")],
        )
        dealer = BlackjackPlayer(
            "SYSTEM", "dealer", 0, hand=[Card(CardSuit.SPADE, "10"), Card(CardSuit.HEART, "7")],
        )
        now = get_now()
        game = BlackjackGame(
            "round", "group", now, now, state=BlackjackGameState.IN_PROGRESS,
            players=[player], dealer=dealer,
        )
        service.games["group"] = game
        await service._expire_action("group", game, 0, False)
        self.assertEqual(player.split_state, PlayerState.PLAYING)
        service._start_action_timeout("group")
        service.accepting_actions = False
        self.timers.begin_draining()
        self.assertTrue(await self.timers.drain(timeout=1))
        self.assertEqual(player.split_state, PlayerState.STOOD)
        self.assertTrue(game.settled)
        self.assertEqual(self.repo.get_by_id("first").coins, 1200)

    async def test_blackjack_failed_settlement_rolls_back_winners_and_streaks(self):
        service = BlackjackService(self.repo, None, {}, timers=self.timers)
        players = []
        for uid in ("first", "second"):
            self.assertTrue(self.repo.adjust_balance(uid, coins_delta=-100))
            service.streaks[uid] = {"wins": 2, "losses": 0}
            players.append(BlackjackPlayer(
                uid, uid, 100, hand=[Card(CardSuit.SPADE, "10"), Card(CardSuit.HEART, "8")],
                state=PlayerState.STOOD,
            ))
        dealer = BlackjackPlayer(
            "SYSTEM", "dealer", 0, hand=[Card(CardSuit.SPADE, "10"), Card(CardSuit.HEART, "7")],
        )
        now = get_now()
        game = BlackjackGame(
            "round", "group", now, now, state=BlackjackGameState.IN_PROGRESS,
            players=players, dealer=dealer,
        )
        service.games["group"] = game
        self.conn.execute("""
            CREATE TRIGGER reject_blackjack BEFORE UPDATE OF coins ON users
            WHEN OLD.user_id = 'second'
            BEGIN SELECT RAISE(ABORT, 'injected blackjack failure'); END
        """)
        self.assertFalse((await service._dealer_play_and_settle("group"))["success"])
        self.assertEqual(self.repo.get_by_id("first").coins, 900)
        self.assertEqual(service.streaks["first"]["wins"], 2)
        self.assertEqual(game.state, BlackjackGameState.SETTLING)
        self.assertFalse(service.start_game("group", "first", 100)["success"])
        self.conn.execute("DROP TRIGGER reject_blackjack")
        self.timers.begin_draining()
        self.assertTrue(await self.timers.drain(timeout=1))
        self.assertTrue(game.settled)
        self.assertEqual(self.repo.get_by_id("first").coins, 1110)
        self.assertEqual(self.repo.get_by_id("second").coins, 1110)
        self.assertEqual(service.streaks["first"]["wins"], 3)
        self.assertFalse((await service._dealer_play_and_settle("group"))["success"])

    async def test_worker_broadcast_replaces_stale_aggregation_timer(self):
        sent = []
        broadcast = BroadcastHelper("AI", sent.append)
        loop = asyncio.get_running_loop()
        broadcast.attach_timers(self.timers, loop)

        def send_twice():
            broadcast.send("one", aggregate_key="item")
            broadcast.send("two", mention_ids=["first"], aggregate_key="item")

        await loop.run_in_executor(None, send_twice)
        self.timers.begin_draining()
        self.assertTrue(await self.timers.drain(timeout=1))
        broadcast.flush()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].text, "two（本窗口累计 2 次）")
        self.assertEqual(sent[0].mention_ids, ("first",))
