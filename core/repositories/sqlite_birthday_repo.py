import calendar
import sqlite3
from contextlib import closing
from datetime import datetime, time, timedelta

from ..database.connection_manager import write_transaction
from ..database.connections import open_database_connection


def birthday_date(profile, year):
    month = profile["month"]
    day = min(profile["day"], calendar.monthrange(year, month)[1])
    return datetime(year, month, day).date()


def batch_status(batch, now):
    if batch["status"] == "sending" and batch["sending_until"] <= now:
        return "unknown"
    if batch["status"] == "ready" and batch["expires_at"] <= now:
        return "expired"
    return batch["status"]


class SqliteBirthdayRepository:
    def __init__(self, db_path, user_repo):
        self.db_path = db_path
        self.user_repo = user_repo

    def _connection(self):
        return closing(open_database_connection(self.db_path))

    def get_settings(self):
        with self._connection() as conn:
            return dict(conn.execute("SELECT coins, premium FROM birthday_rewards").fetchone())

    def set_rewards(self, coins, premium):
        with self._connection() as conn, conn:
            conn.execute("UPDATE birthday_rewards SET coins = ?, premium = ?", (coins, premium))

    def list_profiles(self):
        with self._connection() as conn:
            return [dict(row) for row in conn.execute("""
                SELECT p.*, u.nickname FROM birthday_profiles p
                LEFT JOIN users u ON u.user_id = p.user_id
                ORDER BY p.enabled DESC, p.month, p.day, p.user_id
            """)]

    def search_players(self, keyword):
        with self._connection() as conn:
            return [dict(row) for row in conn.execute("""
                SELECT user_id, nickname FROM users
                WHERE is_ai = 0 AND is_system = 0
                  AND (instr(user_id, ?) > 0 OR instr(COALESCE(nickname, ''), ?) > 0)
                ORDER BY (user_id = ?) DESC, user_id LIMIT 30
            """, (keyword, keyword, keyword))]

    @staticmethod
    def _eligible_player(conn, user_id):
        return conn.execute(
            "SELECT 1 FROM users WHERE user_id = ? AND is_ai = 0 AND is_system = 0",
            (user_id,),
        ).fetchone() is not None

    def save_profile(self, user_id, month, day, greeting, enabled, editing):
        with self._connection() as conn, write_transaction(conn):
            if not self._eligible_player(conn, user_id):
                raise ValueError("请选择已注册的真人钓鱼玩家")
            if editing:
                updated = conn.execute("""
                    UPDATE birthday_profiles SET month = ?, day = ?, greeting = ?, enabled = ?
                    WHERE user_id = ?
                """, (month, day, greeting, enabled, user_id))
                if not updated.rowcount:
                    raise ValueError("生日登记不存在")
            else:
                created = conn.execute("""
                    INSERT INTO birthday_profiles (user_id, month, day, greeting, enabled)
                    VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id) DO NOTHING
                """, (user_id, month, day, greeting, enabled))
                if not created.rowcount:
                    raise ValueError("此玩家已有生日登记，请编辑现有记录")

    def set_enabled(self, user_id, enabled):
        with self._connection() as conn, write_transaction(conn):
            if enabled and not self._eligible_player(conn, user_id):
                raise ValueError("请选择已注册的真人钓鱼玩家")
            updated = conn.execute(
                "UPDATE birthday_profiles SET enabled = ? WHERE user_id = ?", (enabled, user_id),
            )
            if not updated.rowcount:
                raise ValueError("生日登记不存在")

    @staticmethod
    def _birthday_profile(conn, user_id, now):
        last_day = now.day
        if now.month == 2 and now.day == 28 and not calendar.isleap(now.year):
            last_day = 29
        return conn.execute("""
            SELECT p.greeting FROM birthday_profiles p JOIN users u ON u.user_id = p.user_id
            WHERE p.user_id = ? AND p.enabled = 1 AND p.month = ? AND p.day BETWEEN ? AND ?
              AND u.is_ai = 0 AND u.is_system = 0
              AND NOT EXISTS (
                  SELECT 1 FROM birthday_occurrences o
                  WHERE o.user_id = p.user_id AND o.birthday_year = ? AND o.schedule_id IS NULL
              )
              AND NOT EXISTS (
                  SELECT 1 FROM birthday_reward_ledger l
                  WHERE l.user_id = p.user_id AND l.birthday_year = ?
              )
        """, (user_id, now.month, now.day, last_day, now.year, now.year)).fetchone()

    def stage_game_command(self, user_id, origin, now):
        with self._connection() as conn:
            if self._birthday_profile(conn, user_id, now) is None:
                return None
            with write_transaction(conn):
                profile = self._birthday_profile(conn, user_id, now)
                if profile is None:
                    return None
                triggered = now.isoformat()
                midnight = datetime.combine(now.date() + timedelta(days=1), time.min)
                expires = min(now + timedelta(hours=2), midnight).isoformat()
                batch = conn.execute("""
                    INSERT INTO birthday_batches
                        (origin, scheduled_at, expires_at, coins, premium, next_attempt,
                         from_game_command, at_all_requested)
                    SELECT ?, ?, ?, coins, premium, ?, 1, 1 FROM birthday_rewards WHERE id = 1
                """, (origin, triggered, expires, triggered))
                conn.execute("""
                    INSERT INTO birthday_occurrences
                        (batch_id, birthday_year, qq_id, user_id, greeting)
                    VALUES (?, ?, ?, ?, ?)
                """, (batch.lastrowid, now.year, user_id, user_id, profile["greeting"]))
                return batch.lastrowid

    def ready_ids(self, now):
        with self._connection() as conn:
            return [row[0] for row in conn.execute("""
                SELECT id FROM birthday_batches
                WHERE from_game_command = 1 AND status = 'ready' AND next_attempt <= ? AND expires_at > ?
                ORDER BY scheduled_at, id LIMIT 20
            """, (now, now))]

    def batch_players(self, batch_id):
        with self._connection() as conn:
            return [row[0] for row in conn.execute(
                "SELECT user_id FROM birthday_occurrences WHERE batch_id = ?", (batch_id,)
            )]

    def _settle_reward(self, conn, entry, batch, now):
        if not self._eligible_player(conn, entry["user_id"]):
            return "failed", "寿星的钓鱼账号已失效"
        try:
            conn.execute("SAVEPOINT birthday_reward")
            applied = conn.execute("""
                INSERT INTO birthday_reward_ledger VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (user_id, birthday_year) DO NOTHING
            """, (entry["user_id"], entry["birthday_year"], entry["id"],
                  batch["coins"], batch["premium"], now)).rowcount
            if applied and not self.user_repo.apply_balance_delta(
                conn, entry["user_id"], coins_delta=batch["coins"],
                premium_currency_delta=batch["premium"],
            ):
                raise ValueError("无法更新寿星的余额")
        except (sqlite3.IntegrityError, ValueError) as exc:
            conn.execute("ROLLBACK TO birthday_reward")
            return "failed", str(exc)[:240]
        finally:
            conn.execute("RELEASE birthday_reward")
        return ("awarded" if applied else "already_awarded"), ""

    def settle_and_claim(self, batch_id, now, sending_until):
        with self._connection() as conn, write_transaction(conn):
            batch = conn.execute("""
                SELECT * FROM birthday_batches
                WHERE id = ? AND from_game_command = 1 AND status = 'ready'
                  AND next_attempt <= ? AND expires_at > ?
            """, (batch_id, now, now)).fetchone()
            if batch is None:
                return None
            recipients = []
            for entry in conn.execute("""
                SELECT * FROM birthday_occurrences WHERE batch_id = ? ORDER BY id
            """, (batch_id,)).fetchall():
                status = entry["reward_status"]
                if status == "pending":
                    status, error = self._settle_reward(conn, entry, batch, now)
                    conn.execute("""
                        UPDATE birthday_occurrences SET reward_status = ?, reward_error = ? WHERE id = ?
                    """, (status, error, entry["id"]))
                if status in ("awarded", "already_awarded"):
                    recipients.append({**dict(entry), "reward_status": status})
            if not recipients:
                conn.execute("""
                    UPDATE birthday_batches SET status = 'failed', error = '批次没有完成结算的寿星'
                    WHERE id = ?
                """, (batch_id,))
                return None
            conn.execute("""
                UPDATE birthday_batches
                SET status = 'sending', attempts = attempts + 1, sending_until = ?, error = ''
                WHERE id = ?
            """, (sending_until, batch_id))
            return {**dict(batch), "attempts": batch["attempts"] + 1, "recipients": recipients}

    def set_send_mentions(self, batch_id, attempt, at_all, note, now):
        with self._connection() as conn, conn:
            return conn.execute("""
                UPDATE birthday_batches SET at_all_used = ?, at_all_note = ?
                WHERE id = ? AND status = 'sending' AND attempts = ? AND sending_until > ?
            """, (at_all, note, batch_id, attempt, now)).rowcount == 1

    def finish_send(self, batch_id, attempt, status, error, next_attempt, downgrade_reason=None):
        with self._connection() as conn, conn:
            conn.execute("""
                UPDATE birthday_batches SET status = ?, error = ?, next_attempt = ?, sending_until = NULL,
                    at_all_used = CASE WHEN ? IS NULL THEN at_all_used ELSE 0 END,
                    at_all_note = COALESCE(?, at_all_note)
                WHERE id = ? AND status = 'sending' AND attempts = ?
            """, (status, error, next_attempt, downgrade_reason, downgrade_reason, batch_id, attempt))

    def resolve_send(self, batch_id, attempt, retry, now):
        with self._connection() as conn, write_transaction(conn):
            batch = conn.execute("SELECT * FROM birthday_batches WHERE id = ?", (batch_id,)).fetchone()
            if batch is None or batch["attempts"] != attempt or batch_status(batch, now) != "unknown":
                raise ValueError("这次发送已处理，请刷新历史记录")
            if retry and (not batch["from_game_command"] or batch["expires_at"] <= now):
                raise ValueError("这次祝福已超过当天补发窗口")
            conn.execute("""
                UPDATE birthday_batches
                SET status = ?, next_attempt = ?, sending_until = NULL, error = '' WHERE id = ?
            """, ("ready" if retry else "confirmed", now, batch_id))

    def history(self, year, page, page_size):
        with self._connection() as conn:
            rows = conn.execute("""
                SELECT b.*, o.id AS occurrence_id, o.qq_id, o.user_id, o.greeting,
                       o.reward_status, o.reward_error,
                       l.coins AS awarded_coins, l.premium AS awarded_premium
                FROM birthday_batches b
                JOIN birthday_occurrences o ON o.batch_id = b.id
                LEFT JOIN birthday_reward_ledger l ON l.occurrence_id = o.id
                WHERE b.scheduled_at >= ? AND b.scheduled_at < ?
                ORDER BY b.scheduled_at DESC, b.id DESC, o.id
                LIMIT ? OFFSET ?
            """, (f"{year:04d}-01-01", f"{year + 1:04d}-01-01",
                  page_size + 1, (page - 1) * page_size)).fetchall()
            return [dict(row) for row in rows[:page_size]], len(rows) > page_size
