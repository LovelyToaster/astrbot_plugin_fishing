"""SQLite persistence for daily Hextech card selections."""
from ..database.connections import open_database_connection

import json
import sqlite3
import threading
from datetime import date, timedelta
from typing import Any, Dict, Optional, Tuple


class SqliteHextechRepository:
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path, foreign_keys=False)
            self._local.connection = conn
        return conn

    @staticmethod
    def _row_to_state(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        return {
            "actor_id": row["actor_id"],
            "game_day": row["game_day"],
            "tier": row["tier"],  # Legacy compatibility: first offer's tier, not a shared tier.
            "offers": json.loads(row["offers_json"]),
            "reroll_count": row["reroll_count"],
            "selected_index": row["selected_index"],
            "created_at": row["created_at"],
            "selected_at": row["selected_at"],
        }

    def get_daily_state(self, actor_id: str, game_day: str) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM hextech_daily_choices WHERE actor_id = ? AND game_day = ?",
                (str(actor_id), game_day),
            ).fetchone()
        return self._row_to_state(row)

    def get_latest_daily_state(self, actor_id: str, game_day: str) -> Optional[Dict[str, Any]]:
        """The newest offer set is a barrier even when no card was selected."""
        with self._get_connection() as conn:
            return self.get_latest_daily_state_in_transaction(actor_id, game_day, conn)

    def get_latest_daily_state_in_transaction(self, actor_id, game_day, conn):
        """Read without committing or opening another caller's transaction."""
        row = conn.execute(
            """SELECT * FROM hextech_daily_choices
            WHERE actor_id = ? AND game_day <= ?
            ORDER BY game_day DESC LIMIT 1""",
            (str(actor_id), game_day),
        ).fetchone()
        return self._row_to_state(row)

    @staticmethod
    def _has_history_table(conn: sqlite3.Connection) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hextech_offer_history'"
        ).fetchone() is not None

    def get_offer_history_weights(
        self,
        actor_id: str,
        game_day: str,
        window_days: int = 7,
        same_day_weight: float = 0.15,
        recent_weight: float = 0.5,
    ) -> Dict[str, float]:
        """Return the most recent exposure weight for each effect in the window."""
        try:
            end_day = date.fromisoformat(str(game_day))
            window_days = int(window_days)
        except (TypeError, ValueError):
            return {}
        if window_days <= 0:
            return {}
        start_day = (end_day - timedelta(days=window_days - 1)).isoformat()
        with self._get_connection() as conn:
            if not self._has_history_table(conn):
                return {}
            rows = conn.execute(
                """SELECT DISTINCT effect_id, game_day FROM hextech_offer_history
                WHERE actor_id = ? AND game_day BETWEEN ? AND ?""",
                (str(actor_id), start_day, end_day.isoformat()),
            ).fetchall()
        weights: Dict[str, float] = {}
        for row in rows:
            weight = (
                same_day_weight
                if row["game_day"] == end_day.isoformat()
                else recent_weight
            )
            effect_id = str(row["effect_id"])
            weights[effect_id] = min(weights.get(effect_id, 1.0), float(weight))
        return weights

    @staticmethod
    def _record_offer_history(
        conn: sqlite3.Connection,
        actor_id: str,
        game_day: str,
        shown_effect_counts: Optional[Dict[str, int]],
        shown_at: str,
    ) -> None:
        if not shown_effect_counts or not SqliteHextechRepository._has_history_table(conn):
            return
        for effect_id, raw_count in shown_effect_counts.items():
            count = int(raw_count)
            if count <= 0:
                continue
            conn.execute(
                """INSERT INTO hextech_offer_history
                    (actor_id, game_day, effect_id, shown_count, last_shown_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(actor_id, game_day, effect_id) DO UPDATE SET
                    shown_count = shown_count + excluded.shown_count,
                    last_shown_at = excluded.last_shown_at""",
                (str(actor_id), str(game_day), str(effect_id), count, str(shown_at)),
            )

    @staticmethod
    def _prune_offer_history(
        conn: sqlite3.Connection,
        actor_id: str,
        game_day: str,
        window_days: int,
    ) -> None:
        if not SqliteHextechRepository._has_history_table(conn):
            return
        try:
            end_day = date.fromisoformat(str(game_day))
            window_days = int(window_days)
        except (TypeError, ValueError):
            return
        if window_days <= 0:
            return
        cutoff = (end_day - timedelta(days=window_days - 1)).isoformat()
        conn.execute(
            "DELETE FROM hextech_offer_history WHERE actor_id = ? AND game_day < ?",
            (str(actor_id), cutoff),
        )

    def _period(self, conn, actor, timestamp, card=None):
        if not getattr(self, "stats_enabled", False):
            return
        conn.execute("UPDATE hextech_active_periods SET ended=? WHERE actor=? AND ended IS NULL",
                     (timestamp, str(actor)))
        if card:
            conn.execute("INSERT INTO hextech_active_periods VALUES(?,?,NULL,?,?)",
                         (str(actor), timestamp, card["tier"], card.get("balance_version", 1)))
        else:
            conn.execute("DELETE FROM hextech_stats_keys WHERE day < date(?, '-35 days')",
                         (timestamp[:10],))

    def _observe(self, conn, actor, day, cards, metric, keep=None):
        if not getattr(self, "stats_enabled", False):
            return
        from ..services.hextech_stats_service import write
        for index, card in enumerate(cards, 1):
            if index != keep:
                for effect in card["effects"]:
                    write(conn, actor, day, card, "offers", {metric: 1}, effect=effect["id"])

    def create_daily_state(
        self,
        actor_id: str,
        game_day: str,
        tier: str,
        offers: list,
        created_at: str,
        shown_effect_counts: Optional[Dict[str, int]] = None,
        history_window_days: int = 7,
    ) -> Tuple[Dict[str, Any], bool]:
        """Insert once under concurrent requests and return the persisted winner."""
        conn = self._get_connection()
        with conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO hextech_daily_choices
                    (actor_id, game_day, tier, offers_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    str(actor_id),
                    game_day,
                    tier,
                    json.dumps(offers, ensure_ascii=False, separators=(",", ":")),
                    created_at,
                ),
            )
            created = cursor.rowcount == 1
            if created:
                self._period(conn, actor_id, created_at)
                self._observe(conn, actor_id, game_day, offers, "shown")
                self._record_offer_history(
                    conn, actor_id, game_day, shown_effect_counts, created_at
                )
                self._prune_offer_history(conn, actor_id, game_day, history_window_days)
            row = conn.execute(
                "SELECT * FROM hextech_daily_choices WHERE actor_id = ? AND game_day = ?",
                (str(actor_id), game_day),
            ).fetchone()
        state = self._row_to_state(row)
        if state is None:
            raise RuntimeError("failed to persist daily Hextech state")
        return state, created

    def reroll_daily_offers(
        self,
        actor_id: str,
        game_day: str,
        offers: list,
        shown_effect_counts: Optional[Dict[str, int]] = None,
        shown_at: Optional[str] = None,
        history_window_days: int = 7,
        expected_state=None, keep=None,
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        """Atomically replace all offers, enforcing the daily limit and selection lock."""
        conn = self._get_connection()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT * FROM hextech_daily_choices WHERE actor_id = ? AND game_day = ?",
                (str(actor_id), game_day),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None, "missing"
            if row["selected_index"] is not None:
                conn.rollback()
                return self._row_to_state(row), "selected"
            if expected_state is not None and self._row_to_state(row) != expected_state:
                conn.rollback()
                return self._row_to_state(row), "conflict"
            if row["reroll_count"] >= 2:
                conn.rollback()
                return self._row_to_state(row), "limit_reached"

            conn.execute(
                """
                UPDATE hextech_daily_choices
                SET offers_json = ?, tier = ?, reroll_count = reroll_count + 1
                WHERE actor_id = ? AND game_day = ?
                """,
                (
                    json.dumps(offers, ensure_ascii=False, separators=(",", ":")),
                    offers[0]["tier"],
                    str(actor_id),
                    game_day,
                ),
            )
            self._observe(conn, actor_id, game_day, offers, "shown", keep)
            if getattr(self, "stats_enabled", False):
                from ..services.hextech_stats_service import write
                write(conn, actor_id, game_day, {}, "offers", {"keep" if keep else "refresh": 1})
            self._record_offer_history(
                conn,
                actor_id,
                game_day,
                shown_effect_counts,
                shown_at or "",
            )
            self._prune_offer_history(conn, actor_id, game_day, history_window_days)
            updated = conn.execute(
                "SELECT * FROM hextech_daily_choices WHERE actor_id = ? AND game_day = ?",
                (str(actor_id), game_day),
            ).fetchone()
            conn.commit()
            return self._row_to_state(updated), "rerolled"
        except Exception:
            conn.rollback()
            raise

    def select_daily_card(
        self,
        actor_id: str,
        game_day: str,
        selected_index: int,
        selected_at: str,
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        """Atomically lock one of the three offers as today's card."""
        if selected_index not in (0, 1, 2):
            return None, "invalid_index"

        conn = self._get_connection()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT * FROM hextech_daily_choices WHERE actor_id = ? AND game_day = ?",
                (str(actor_id), game_day),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None, "missing"
            if row["selected_index"] is not None:
                conn.rollback()
                return self._row_to_state(row), "already_selected"

            conn.execute(
                """
                UPDATE hextech_daily_choices
                SET selected_index = ?, selected_at = ?
                WHERE actor_id = ? AND game_day = ? AND selected_index IS NULL
                """,
                (selected_index, selected_at, str(actor_id), game_day),
            )
            updated = conn.execute(
                "SELECT * FROM hextech_daily_choices WHERE actor_id = ? AND game_day = ?",
                (str(actor_id), game_day),
            ).fetchone()
            chosen = json.loads(row["offers_json"])[selected_index]
            self._period(conn, actor_id, selected_at, chosen)
            self._observe(conn, actor_id, game_day, [chosen], "chosen")
            conn.commit()
            return self._row_to_state(updated), "selected"
        except Exception:
            conn.rollback()
            raise

    def get_reset_balance(self, actor_id: str) -> int:
        row = self._get_connection().execute(
            "SELECT balance FROM hextech_reset_balances WHERE actor_id=?",
            (str(actor_id),),
        ).fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def _eligible_reset_users(conn, target):
        columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
        ai_clause = "COALESCE(is_ai,0)=0" if "is_ai" in columns else "1=1"
        if target == "全体":
            return [str(row[0]) for row in conn.execute(
                "SELECT user_id FROM users WHERE " + ai_clause)]
        row = conn.execute(
            "SELECT user_id FROM users WHERE user_id=? AND " + ai_clause,
            (str(target),),
        ).fetchone()
        return [str(row[0])] if row else []

    def grant_reset_credits(self, operator_id, target, amount, batch_id, timestamp):
        if type(amount) is not int or not 1 <= amount <= 100:
            raise ValueError("invalid_amount")
        conn = self._get_connection()
        conn.execute("BEGIN IMMEDIATE")
        try:
            # An internal retry reuses its batch, including its original recipients.
            prior = conn.execute(
                "SELECT actor_id,operator_id,delta,reason FROM hextech_reset_ledger WHERE batch_id=?",
                (batch_id,),
            ).fetchall()
            if prior:
                if any(row["operator_id"] != str(operator_id)
                       or row["delta"] != amount or row["reason"] != "grant" for row in prior):
                    raise ValueError("batch_conflict")
                conn.rollback()
                return {"users": len(prior), "amount": amount, "batch_id": batch_id}
            actors = self._eligible_reset_users(conn, target)
            if not actors:
                raise ValueError("no_eligible_users")
            for actor in actors:
                conn.execute("""INSERT INTO hextech_reset_balances(actor_id,balance)
                    VALUES (?,?) ON CONFLICT(actor_id) DO UPDATE
                    SET balance=balance+excluded.balance""", (actor, amount))
                conn.execute("""INSERT INTO hextech_reset_ledger
                    (batch_id,actor_id,operator_id,delta,reason,created_at)
                    VALUES (?,?,?,?,'grant',?)""",
                             (batch_id, actor, str(operator_id), amount, timestamp))
            conn.commit()
            return {"users": len(actors), "amount": amount, "batch_id": batch_id}
        except Exception:
            conn.rollback()
            raise

    def consume_reset_and_replace_today(self, actor_id, game_day, offers,
                                       timestamp, expected_state, batch_id,
                                       history_counts=None, history_window_days=7):
        conn = self._get_connection()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if not self._eligible_reset_users(conn, actor_id):
                conn.rollback()
                return None, "unavailable"
            row = conn.execute("""SELECT * FROM hextech_daily_choices
                WHERE actor_id=? AND game_day<=? ORDER BY game_day DESC LIMIT 1""",
                               (str(actor_id), game_day)).fetchone()
            current = self._row_to_state(row)
            if current != expected_state:
                conn.rollback()
                return None, "conflict"
            changed = conn.execute("""UPDATE hextech_reset_balances
                SET balance=balance-1 WHERE actor_id=? AND balance>=1""",
                                   (str(actor_id),)).rowcount
            if changed != 1:
                conn.rollback()
                return None, "no_credits"
            conn.execute("""INSERT INTO hextech_daily_choices
                (actor_id,game_day,tier,offers_json,created_at)
                VALUES (?,?,?,?,?) ON CONFLICT(actor_id,game_day) DO UPDATE SET
                tier=excluded.tier, offers_json=excluded.offers_json,
                created_at=excluded.created_at, reroll_count=0,
                selected_index=NULL, selected_at=NULL""",
                         (str(actor_id), game_day, offers[0]["tier"],
                          json.dumps(offers, ensure_ascii=False), timestamp))
            self._period(conn, actor_id, timestamp)
            self._observe(conn, actor_id, game_day, offers, "shown")
            self._record_offer_history(conn, actor_id, game_day, history_counts, timestamp)
            self._prune_offer_history(conn, actor_id, game_day, history_window_days)
            conn.execute("""INSERT INTO hextech_reset_ledger
                (batch_id,actor_id,operator_id,delta,reason,game_day,created_at)
                VALUES (?,?,?,-1,'consume',?,?)""",
                         (batch_id, str(actor_id), str(actor_id), game_day, timestamp))
            row = conn.execute("""SELECT * FROM hextech_daily_choices
                WHERE actor_id=? AND game_day=?""", (str(actor_id), game_day)).fetchone()
            conn.commit()
            return self._row_to_state(row), "reset"
        except Exception:
            conn.rollback()
            raise
