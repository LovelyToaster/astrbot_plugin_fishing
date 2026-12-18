"""Atomic persistence and settlement for deep-sea adventure sessions."""
from ..utils import get_server_now, as_server_time
from ..database.connections import open_database_connection

import json
import sqlite3
import copy
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Optional
from ..utils import get_today


class DeepSeaVersionConflictError(RuntimeError):
    """The submitted session state was based on an old version."""


class DeepSeaInventoryCapacityError(ValueError):
    """A settlement would exceed the user's fish-pond capacity."""

    code = "inventory_capacity"

    def __init__(self, available: int, incoming: int, capacity: int):
        super().__init__(self.code)
        self.resources = {
            "fish": {
                "available": available,
                "incoming": incoming,
                "capacity": capacity,
            }
        }


def _nonnegative_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("invalid_state:{}".format(field))
    return value


def _positive_int(value: Any, field: str) -> int:
    result = _nonnegative_int(value, field)
    if result == 0:
        raise ValueError("invalid_state:{}".format(field))
    return result


def _now_text() -> str:
    return get_server_now().isoformat(timespec="seconds")


def _encode_state(state: Dict[str, Any]) -> str:
    try:
        return json.dumps(state, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_state:json") from exc


class SqliteDeepSeaRepository:
    """A dedicated transaction boundary for deep-sea starts and settlements.

    Every transaction opens its own SQLite connection and holds an IMMEDIATE
    write lock for its lifetime. That keeps the user's fee/count, the session,
    inventory grants, wallet update, and settlement record in one commit.
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.daily_activity_enabled = False

    @contextmanager
    def transaction(self, user_id: str):
        conn = open_database_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            tx = _DeepSeaTransaction(conn, str(user_id), self.daily_activity_enabled)
            try:
                yield tx
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        finally:
            conn.close()


class _DeepSeaTransaction:
    def __init__(self, conn: sqlite3.Connection, user_id: str, daily_activity_enabled=False):
        self.conn = conn
        self.cursor = conn.cursor()
        self.user_id = user_id
        self.daily_activity_enabled = daily_activity_enabled

    @contextmanager
    def _savepoint(self, name: str):
        self.cursor.execute("SAVEPOINT {}".format(name))
        try:
            yield
        except Exception:
            self.cursor.execute("ROLLBACK TO SAVEPOINT {}".format(name))
            self.cursor.execute("RELEASE SAVEPOINT {}".format(name))
            raise
        else:
            self.cursor.execute("RELEASE SAVEPOINT {}".format(name))

    @staticmethod
    def _read_state(row: sqlite3.Row) -> Dict[str, Any]:
        state = json.loads(row["state_json"])
        if not isinstance(state, dict):
            raise ValueError("invalid_state:json")
        state["version"] = int(row["version"])
        state["status"] = row["status"]
        return state

    def _validate_state(self, state: Dict[str, Any], require_active: bool = True) -> Dict[str, Any]:
        if not isinstance(state, dict):
            raise ValueError("invalid_state")
        session_id = state.get("session_id")
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("invalid_state:session_id")
        if str(state.get("user_id")) != self.user_id:
            raise ValueError("user_mismatch")
        version = _nonnegative_int(state.get("version"), "version")
        fee = _nonnegative_int(state.get("entry_fee"), "entry_fee")
        status = state.get("status")
        if require_active and status != "active":
            raise ValueError("invalid_state:status")
        if not require_active and status not in ("active", "completed", "returned", "rescued", "failed"):
            raise ValueError("invalid_state:status")
        copied = dict(state)
        copied["user_id"] = self.user_id
        copied["version"] = version
        copied["entry_fee"] = fee
        return copied

    def get_active(self) -> Optional[Dict[str, Any]]:
        self.cursor.execute(
            """
            SELECT state_json, status, version
            FROM deep_sea_sessions
            WHERE user_id = ? AND status = 'active'
            """,
            (self.user_id,),
        )
        row = self.cursor.fetchone()
        return self._read_state(row) if row else None

    def get_user(self) -> Optional[Dict[str, Any]]:
        self.cursor.execute("SELECT * FROM users WHERE user_id = ?", (self.user_id,))
        row = self.cursor.fetchone()
        return dict(row) if row else None

    def start(
        self,
        state: Dict[str, Any],
        fee: int,
        today: str,
        daily_limit: int,
    ) -> Dict[str, Any]:
        """Atomically charge the entry fee, count the attempt, and save a run."""
        fee = _nonnegative_int(fee, "fee")
        daily_limit = _nonnegative_int(daily_limit, "daily_limit")
        if not isinstance(today, str) or not today:
            raise ValueError("invalid_date")

        new_state = self._validate_state(state)
        if new_state["version"] != 0:
            raise ValueError("invalid_state:version")
        if new_state["entry_fee"] != fee:
            raise ValueError("invalid_state:entry_fee")
        if "started_at" not in new_state:
            new_state["started_at"] = _now_text()

        with self._savepoint("deep_sea_start"):
            if self.get_active() is not None:
                raise ValueError("active_session")
            self.cursor.execute(
                "SELECT coins, deep_sea_attempts_today, last_deep_sea_date FROM users WHERE user_id = ?",
                (self.user_id,),
            )
            user = self.cursor.fetchone()
            if not user:
                raise ValueError("user_not_found")

            attempts = int(user["deep_sea_attempts_today"] or 0)
            if user["last_deep_sea_date"] != today:
                attempts = 0
            if attempts >= daily_limit:
                raise ValueError("daily_limit")
            if int(user["coins"] or 0) < fee:
                raise ValueError("insufficient_funds")

            started_at = str(new_state["started_at"])
            new_state["status"] = "active"
            new_state["version"] = 0
            payload = _encode_state(new_state)

            self.cursor.execute(
                """
                UPDATE users
                SET coins = coins - ?,
                    deep_sea_attempts_today = ?,
                    last_deep_sea_date = ?
                WHERE user_id = ? AND coins >= ?
                """,
                (fee, attempts + 1, today, self.user_id, fee),
            )
            if self.cursor.rowcount != 1:
                raise ValueError("insufficient_funds")

            now = _now_text()
            self.cursor.execute(
                """
                INSERT INTO deep_sea_sessions
                    (session_id, user_id, state_json, status, version, started_at, updated_at)
                VALUES (?, ?, ?, 'active', 0, ?, ?)
                """,
                (new_state["session_id"], self.user_id, payload, started_at, now),
            )
        return new_state

    def _active_session_row(self, state: Dict[str, Any]) -> sqlite3.Row:
        self.cursor.execute(
            """
            SELECT session_id, user_id, state_json, status, version
            FROM deep_sea_sessions
            WHERE session_id = ? AND user_id = ?
            """,
            (state["session_id"], self.user_id),
        )
        row = self.cursor.fetchone()
        if not row:
            raise ValueError("active_session_not_found")
        if row["status"] != "active":
            raise DeepSeaVersionConflictError("session_not_active")
        if int(row["version"]) != state["version"]:
            raise DeepSeaVersionConflictError("session_version_conflict")
        stored_state = self._read_state(row)
        if stored_state.get("entry_fee") != state["entry_fee"]:
            raise ValueError("invalid_state:entry_fee")
        stored_rules_version = int(stored_state.get("rules_version", 0) or 0)
        submitted_rules_version = int(state.get("rules_version", 0) or 0)
        if submitted_rules_version != stored_rules_version:
            raise ValueError("rules_version_mismatch")
        return row

    def save(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """Persist a new active state only when its optimistic version matches."""
        new_state = self._validate_state(state)
        with self._savepoint("deep_sea_save"):
            row = self._active_session_row(new_state)
            if self._read_state(row).get("pending_settlement"):
                raise ValueError("pending_settlement")
            next_version = int(row["version"]) + 1
            new_state["version"] = next_version
            payload = _encode_state(new_state)
            self.cursor.execute(
                """
                UPDATE deep_sea_sessions
                SET state_json = ?, version = ?, updated_at = ?
                WHERE session_id = ? AND user_id = ? AND status = 'active' AND version = ?
                """,
                (
                    payload,
                    next_version,
                    _now_text(),
                    new_state["session_id"],
                    self.user_id,
                    row["version"],
                ),
            )
            if self.cursor.rowcount != 1:
                raise DeepSeaVersionConflictError("session_version_conflict")
        return new_state

    def save_pending_settlement(self, state: Dict[str, Any], kind: str) -> Dict[str, Any]:
        """Persist a terminal outcome as an active, retryable settlement.

        The nested terminal snapshot freezes the already-calculated cargo and
        losses. The active row can then be retried after the user frees space,
        without advancing the event or applying rescue losses again.
        """
        terminal_state = self._validate_state(state, require_active=False)
        if terminal_state.get("pending_settlement"):
            raise ValueError("pending_settlement")
        if kind not in ("completed", "returned", "rescued"):
            raise ValueError("invalid_state:pending_settlement.kind")
        if terminal_state["status"] != kind:
            raise ValueError("invalid_state:pending_settlement.status")

        with self._savepoint("deep_sea_pending_settlement"):
            row = self._active_session_row(terminal_state)
            next_version = int(row["version"]) + 1

            final_snapshot = copy.deepcopy(terminal_state)
            final_snapshot["status"] = kind
            final_snapshot["version"] = next_version
            final_snapshot.pop("pending_settlement", None)
            pending = {
                "kind": kind,
                "rescued": kind == "rescued",
                "state": final_snapshot,
            }

            active_state = copy.deepcopy(terminal_state)
            active_state["status"] = "active"
            active_state["version"] = next_version
            active_state["pending_settlement"] = pending
            self.cursor.execute(
                """
                UPDATE deep_sea_sessions
                SET state_json = ?, version = ?, updated_at = ?
                WHERE session_id = ? AND user_id = ? AND status = 'active' AND version = ?
                """,
                (
                    _encode_state(active_state),
                    next_version,
                    _now_text(),
                    terminal_state["session_id"],
                    self.user_id,
                    row["version"],
                ),
            )
            if self.cursor.rowcount != 1:
                raise DeepSeaVersionConflictError("session_version_conflict")
        return active_state

    def settle(self, state: Dict[str, Any], rescued: bool = False) -> Dict[str, Any]:
        """Grant final cargo once and finish the session in the same transaction."""
        new_state = self._validate_state(state, require_active=False)
        self.cursor.execute(
            """
            SELECT user_id, settlement_json
            FROM deep_sea_settlements
            WHERE session_id = ?
            """,
            (new_state["session_id"],),
        )
        prior = self.cursor.fetchone()
        if prior:
            if prior["user_id"] != self.user_id:
                raise ValueError("user_mismatch")
            return json.loads(prior["settlement_json"])

        with self._savepoint("deep_sea_settle"):
            row = self._active_session_row(new_state)
            stored_state = self._read_state(row)
            stored_rules_version = int(stored_state.get("rules_version", 0) or 0)
            submitted_rules_version = int(new_state.get("rules_version", 0) or 0)
            if submitted_rules_version != stored_rules_version:
                raise ValueError("rules_version_mismatch")
            pending = stored_state.get("pending_settlement")
            if pending:
                expected_state = pending.get("state")
                if expected_state != new_state:
                    raise ValueError("pending_settlement_mismatch")
                if bool(rescued) != bool(pending.get("rescued")):
                    raise ValueError("pending_settlement_mismatch")
            cargo = new_state.get("cargo") or {}
            if not isinstance(cargo, dict):
                raise ValueError("invalid_state:cargo")
            coins = _nonnegative_int(cargo.get("coins", 0), "cargo.coins")
            base_coins = _nonnegative_int(new_state.get("base_coins", 0), "base_coins")
            entry_fee_refund = _nonnegative_int(
                new_state.get("entry_fee_refund", 0), "entry_fee_refund"
            )
            rules_version = int(new_state.get("rules_version", 0) or 0)
            if base_coins and rules_version != 3:
                raise ValueError("invalid_state:base_coins.rules_version")
            premium = _nonnegative_int(cargo.get("premium", 0), "cargo.premium")
            fish = self._normalize_fish(cargo.get("fish", []))
            baits = self._normalize_stacks(cargo.get("baits", []), "bait_id", "cargo.baits")
            items = self._normalize_stacks(cargo.get("items", []), "item_id", "cargo.items")

            entry_fee = int(stored_state.get("entry_fee", 0))
            if entry_fee_refund:
                stored_cargo = stored_state.get("cargo") or {}
                no_stored_rewards = (
                    _nonnegative_int(stored_state.get("base_coins", 0), "base_coins") == 0
                    and _nonnegative_int(stored_cargo.get("coins", 0), "cargo.coins") == 0
                    and _nonnegative_int(stored_cargo.get("premium", 0), "cargo.premium") == 0
                    and not stored_cargo.get("fish")
                    and not stored_cargo.get("baits")
                    and not stored_cargo.get("items")
                )
                no_submitted_rewards = (
                    base_coins == 0 and coins == 0 and premium == 0
                    and not fish and not baits and not items
                )
                if (
                    entry_fee_refund != entry_fee
                    or new_state.get("status") != "returned"
                    or rules_version != 3
                    or stored_rules_version != 3
                    or _nonnegative_int(new_state.get("actions", 0), "actions") != 0
                    or _nonnegative_int(stored_state.get("actions", 0), "actions") != 0
                    or not no_stored_rewards
                    or not no_submitted_rewards
                ):
                    raise ValueError("invalid_state:entry_fee_refund")

            self._check_fish_capacity(fish)
            self._grant_fish(fish)
            self._grant_stacks("user_bait_inventory", "bait_id", baits)
            self._grant_stacks("user_items", "item_id", items)

            from ..services.deep_sea_map import abyss_bonus
            bonus = abyss_bonus({**new_state, "zone": stored_state.get("zone"),
                                 "hextech_snapshot": stored_state.get("hextech_snapshot", {})},
                                rescued)
            if not entry_fee_refund:
                coins += bonus
            self._grant_wallet(coins + base_coins, premium)
            if entry_fee_refund:
                self.cursor.execute(
                    """
                    UPDATE users
                    SET coins = coins + ?,
                        max_coins = MAX(COALESCE(max_coins, 0), coins + ?)
                    WHERE user_id = ?
                    """,
                    (entry_fee_refund, entry_fee_refund, self.user_id),
                )
                if self.cursor.rowcount != 1:
                    raise ValueError("user_not_found")
            terminal_status = "rescued" if rescued else new_state.get("status")
            if terminal_status in (None, "active"):
                terminal_status = "completed"
            final_state = dict(new_state)
            final_state["status"] = terminal_status
            final_state["version"] = int(row["version"]) + 1
            final_state.pop("pending_settlement", None)
            self.cursor.execute(
                """
                UPDATE deep_sea_sessions
                SET state_json = ?, status = ?, version = ?, updated_at = ?
                WHERE session_id = ? AND user_id = ? AND status = 'active' AND version = ?
                """,
                (
                    _encode_state(final_state),
                    terminal_status,
                    final_state["version"],
                    _now_text(),
                    new_state["session_id"],
                    self.user_id,
                    row["version"],
                ),
            )
            if self.cursor.rowcount != 1:
                raise DeepSeaVersionConflictError("session_version_conflict")

            settlement = {
                "session_id": new_state["session_id"],
                "status": terminal_status,
                "rescued": bool(rescued),
                "coins": coins + base_coins,
                "extra_coins": coins,
                "base_coins": base_coins,
                "premium": premium,
                "fish": fish,
                "baits": baits,
                "items": items,
                "entry_fee": entry_fee,
                "entry_fee_refund": entry_fee_refund,
                "wallet_delta": coins + base_coins + entry_fee_refund - entry_fee,
            }
            self.cursor.execute(
                """
                INSERT INTO deep_sea_settlements (session_id, user_id, settlement_json, settled_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    new_state["session_id"],
                    self.user_id,
                    json.dumps(settlement, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
                    _now_text(),
                ),
            )
            if self.daily_activity_enabled:
                from ..services.daily_activity_service import record_event
                record_event(self.conn, self.user_id, get_today().isoformat(),
                             "deep_sea", new_state["session_id"])
        return settlement

    @staticmethod
    def _normalize_fish(values: Any) -> list:
        if not isinstance(values, list):
            raise ValueError("invalid_state:cargo.fish")
        normalized = []
        for item in values:
            if not isinstance(item, dict):
                raise ValueError("invalid_state:cargo.fish")
            quantity = _nonnegative_int(item.get("quantity"), "cargo.fish.quantity")
            if quantity == 0:
                continue
            normalized.append(
                {
                    "fish_id": _positive_int(item.get("fish_id"), "cargo.fish.fish_id"),
                    "quantity": quantity,
                    "unit_value": _nonnegative_int(item.get("unit_value"), "cargo.fish.unit_value"),
                    "quality_level": _nonnegative_int(item.get("quality_level", 0), "cargo.fish.quality_level"),
                }
            )
        return normalized

    @staticmethod
    def _normalize_stacks(values: Any, id_field: str, field: str) -> list:
        if not isinstance(values, list):
            raise ValueError("invalid_state:{}".format(field))
        normalized = []
        for item in values:
            if not isinstance(item, dict):
                raise ValueError("invalid_state:{}".format(field))
            quantity = _nonnegative_int(item.get("quantity"), field + ".quantity")
            if quantity == 0:
                continue
            normalized.append(
                {
                    id_field: _positive_int(item.get(id_field), field + "." + id_field),
                    "quantity": quantity,
                }
            )
        return normalized

    def _check_fish_capacity(self, fish: list) -> None:
        incoming = sum(item["quantity"] for item in fish)
        if incoming <= 0:
            return
        self.cursor.execute(
            """
            SELECT COALESCE(fish_pond_capacity, 480) AS capacity
            FROM users WHERE user_id = ?
            """,
            (self.user_id,),
        )
        user = self.cursor.fetchone()
        if not user:
            raise ValueError("user_not_found")
        capacity = 480 if user["capacity"] is None else int(user["capacity"])
        self.cursor.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM user_fish_inventory WHERE user_id = ?",
            (self.user_id,),
        )
        current = int(self.cursor.fetchone()[0] or 0)
        available = max(0, capacity - current)
        if incoming > available:
            raise DeepSeaInventoryCapacityError(available, incoming, capacity)

    def _grant_fish(self, fish: list) -> None:
        for item in fish:
            self.cursor.execute(
                """
                INSERT INTO user_fish_inventory
                    (user_id, fish_id, quality_level, unit_value, quantity)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, fish_id, quality_level, unit_value)
                DO UPDATE SET quantity = quantity + excluded.quantity
                """,
                (
                    self.user_id,
                    item["fish_id"],
                    item["quality_level"],
                    item["unit_value"],
                    item["quantity"],
                ),
            )

    def _grant_stacks(self, table: str, id_field: str, items: list) -> None:
        # Table and column names come only from the fixed internal call sites.
        for item in items:
            self.cursor.execute(
                """
                INSERT INTO {table} (user_id, {id_field}, quantity)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, {id_field})
                DO UPDATE SET quantity = quantity + excluded.quantity
                """.format(table=table, id_field=id_field),
                (self.user_id, item[id_field], item["quantity"]),
            )

    def _grant_wallet(self, coins: int, premium: int) -> None:
        self.cursor.execute("PRAGMA table_info(users)")
        columns = {row["name"] for row in self.cursor.fetchall()}
        assignments = [
            "coins = coins + ?",
            "premium_currency = premium_currency + ?",
        ]
        params = [coins, premium]
        if "total_coins_earned" in columns:
            assignments.append("total_coins_earned = COALESCE(total_coins_earned, 0) + ?")
            params.append(coins)
        if "max_coins" in columns:
            assignments.append("max_coins = MAX(COALESCE(max_coins, 0), coins + ?)")
            params.append(coins)
        params.append(self.user_id)
        self.cursor.execute(
            "UPDATE users SET {} WHERE user_id = ?".format(", ".join(assignments)),
            params,
        )
        if self.cursor.rowcount != 1:
            raise ValueError("user_not_found")
