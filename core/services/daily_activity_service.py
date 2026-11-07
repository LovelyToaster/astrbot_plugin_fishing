"""Daily activity accounting. Business events are recorded inside their transaction."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import timedelta

from .account_lock import locked_accounts
from ..utils import get_now, get_today


DEFAULT_SNAPSHOT = {
    "version": 1,
    "tasks": [
        ["签到", "signin", 1, 20],
        ["钓鱼入门", "fishing", 50, 20],
        ["钓鱼达人", "fishing", 150, 20],
        ["鱼获变现", "fish_sold", 100, 20],
        ["深海冒险", "deep_sea", 1, 20],
        ["擦弹挑战", "wipe", 1, 20],
        ["命运挑战", "wheel", 1, 20],
    ],
    "tiers": [[30, 5000, 1], [60, 15000, 2], [100, 0, 3]],
}


def update_user_with_event(user_repo, user, metric):
    """Use the atomic adapter when available, preserving repository fakes."""
    method = getattr(type(user_repo), "update_with_game_event", None)
    if callable(method):
        return user_repo.update_with_game_event(user, metric)
    return user_repo.update(user)


def _snapshot(conn, user_id, activity_date):
    conn.execute(
        "INSERT OR IGNORE INTO daily_activity_days(user_id, activity_date, snapshot) VALUES (?, ?, ?)",
        (user_id, activity_date, json.dumps(DEFAULT_SNAPSHOT, ensure_ascii=False)),
    )
    row = conn.execute(
        "SELECT snapshot FROM daily_activity_days WHERE user_id=? AND activity_date=?",
        (user_id, activity_date),
    ).fetchone()
    return json.loads(row[0])


def _values(conn, user_id, activity_date):
    return dict(conn.execute(
        "SELECT metric, value FROM daily_activity_progress WHERE user_id=? AND activity_date=?",
        (user_id, activity_date),
    ).fetchall())


def _points(snapshot, values):
    return min(100, sum(points for _, metric, target, points in snapshot['tasks']
                        if values.get(metric, 0) >= target))


def record_event(conn, user_id, activity_date, metric, event_id, amount=1):
    """Record an event on the caller's transaction; never commits it."""
    user_id, event_id = str(user_id), str(event_id)
    if not event_id or int(amount) <= 0:
        raise ValueError("invalid activity event")
    user = conn.execute("SELECT is_ai FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not user or user[0]:
        return False
    snapshot = _snapshot(conn, user_id, activity_date)
    targets = [task[2] for task in snapshot['tasks'] if task[1] == metric]
    if not targets:
        raise ValueError("unknown activity metric")
    values = _values(conn, user_id, activity_date)
    if values.get(metric, 0) >= max(targets):
        return False
    inserted = conn.execute(
        "INSERT OR IGNORE INTO daily_activity_events VALUES (?, ?, ?, ?)",
        (user_id, metric, event_id, activity_date),
    ).rowcount
    if not inserted:
        return False
    before = _points(snapshot, values)
    conn.execute("""INSERT INTO daily_activity_progress VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id, activity_date, metric) DO UPDATE SET value=MIN(?, value+excluded.value)""",
        (user_id, activity_date, metric, min(int(amount), max(targets)), max(targets)))
    after = _points(snapshot, _values(conn, user_id, activity_date))
    if before < 100 <= after:
        conn.execute("""INSERT INTO achievement_counters(user_id, metric, value)
            VALUES (?, 'daily_activity_completed', 1)
            ON CONFLICT(user_id, metric) DO UPDATE SET value=value+1""", (user_id,))
        conn.execute("INSERT OR IGNORE INTO daily_activity_notices(user_id, activity_date) VALUES (?, ?)",
                     (user_id, activity_date))
    return True


class DailyActivityService:
    def __init__(self, db_path):
        self.db_path = db_path

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                yield conn
        finally:
            conn.close()

    def view(self, user_id, activity_date=None):
        user_id = str(user_id)
        activity_date = activity_date or get_today().isoformat()
        with self._connect() as conn:
            user = conn.execute("SELECT is_ai FROM users WHERE user_id=?", (user_id,)).fetchone()
            if not user or user[0]:
                return None
            snapshot = _snapshot(conn, user_id, activity_date)
            values = _values(conn, user_id, activity_date)
            claimed = {row[0] for row in conn.execute(
                "SELECT tier_id FROM daily_activity_claims WHERE user_id=? AND activity_date=?",
                (user_id, activity_date))}
            return {"date": activity_date, "snapshot": snapshot, "values": values,
                    "points": _points(snapshot, values), "claimed": claimed}

    def claim(self, user_id):
        user_id = str(user_id)
        activity_date = get_today().isoformat()
        with locked_accounts(user_id), self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            user = conn.execute("SELECT is_ai FROM users WHERE user_id=?", (user_id,)).fetchone()
            if not user or user[0]:
                return None
            snapshot = _snapshot(conn, user_id, activity_date)
            points = _points(snapshot, _values(conn, user_id, activity_date))
            coins = premium = 0
            for threshold, tier_coins, tier_premium in snapshot['tiers']:
                if points < threshold:
                    continue
                inserted = conn.execute("""INSERT OR IGNORE INTO daily_activity_claims
                    VALUES (?, ?, ?, ?, ?, ?)""", (user_id, activity_date, threshold,
                    tier_coins, tier_premium, get_now().isoformat())).rowcount
                if inserted:
                    coins += tier_coins
                    premium += tier_premium
            if coins or premium:
                conn.execute("""UPDATE users SET coins=COALESCE(coins,0)+?,
                    premium_currency=COALESCE(premium_currency,0)+?,
                    max_coins=MAX(COALESCE(max_coins,0),COALESCE(coins,0)+?) WHERE user_id=?""",
                    (coins, premium, coins, user_id))
            return {"coins": coins, "premium_currency": premium, "points": points}

    def pending_notices(self):
        with self._connect() as conn:
            return conn.execute("""SELECT n.user_id, n.activity_date, s.origin, s.platform_user_id
                FROM daily_activity_notices n JOIN achievement_user_sessions s ON s.user_id=n.user_id
                WHERE n.sent_at IS NULL AND n.activity_date=?""", (get_today().isoformat(),)).fetchall()

    def mark_notice_sent(self, user_id, activity_date):
        with self._connect() as conn:
            conn.execute("""UPDATE daily_activity_notices SET sent_at=?
                WHERE user_id=? AND activity_date=? AND sent_at IS NULL""",
                (get_now().isoformat(), user_id, activity_date))

    def prune_old_history(self):
        cutoff = (get_today() - timedelta(days=90)).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM daily_activity_days WHERE activity_date < ?", (cutoff,))
            conn.execute("DELETE FROM daily_activity_events WHERE activity_date < ?", (cutoff,))
