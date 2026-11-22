"""Atomic rolling-day limits shared by refinement and paid draws."""
from ..database.connections import open_database_connection

import sqlite3
import time
from contextlib import closing


class SqliteAIBudgetRepository:
    def __init__(self, db_path):
        self.db_path = db_path

    def reserve(self, user_id, category, amount, budget_limit, now=None):
        """Reserve before a mutation; never release uncertain/failed calls for retry."""
        if amount <= 0 or amount > budget_limit:
            return None
        now = time.time() if now is None else now
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None, timeout=10)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT amount,budget_limit FROM ai_action_budget "
                "WHERE user_id=? AND created_at>? ORDER BY id",
                (user_id, now - 86400)).fetchall()
            limit = min([int(budget_limit)] + [int(r[1]) for r in rows])
            if sum(r[0] for r in rows) + amount > limit:
                return None
            cursor = conn.execute(
                "INSERT INTO ai_action_budget(user_id,category,amount,budget_limit,created_at) "
                "VALUES (?,?,?,?,?)", (user_id, category, amount, limit, now))
            return cursor.lastrowid

    def complete(self, reservation_id):
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None, timeout=10)) as conn, conn:
            conn.execute("UPDATE ai_action_budget SET status='completed' WHERE id=?",
                         (reservation_id,))

    def remaining(self, user_id, budget_limit, now=None):
        now = time.time() if now is None else now
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None, timeout=10)) as conn, conn:
            rows = conn.execute(
                "SELECT amount,budget_limit FROM ai_action_budget WHERE user_id=? AND created_at>?",
                (user_id, now - 86400)).fetchall()
            return max(0, min([int(budget_limit)] + [r[1] for r in rows]) - sum(r[0] for r in rows))

    def electric_losses(self, user_id):
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None, timeout=10)) as conn, conn:
            return conn.execute(
                "SELECT coalesce(sum(max(0,coins_before-coins_after)),0) "
                "FROM ai_decision_snapshots WHERE ai_user_id=? AND action_type='electric_fish' "
                "AND executed=1 AND created_at>=datetime('now','-24 hours')",
                (user_id,)).fetchone()[0]

    def social_window(self, user_id, target_id, now=None):
        """Read both actions together; statistics timestamps use UTC+8."""
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None, timeout=10)) as conn, conn:
            return conn.execute(
                "SELECT count(*),max(created_at) FROM statistics_logs "
                "WHERE user_id=? AND target_id=? "
                "AND action_type IN ('steal','electric_fish') "
                "AND created_at>=datetime('now','+8 hours','-24 hours') "
                "AND (details IS NULL OR json_extract(details,'$.reason') IS NULL "
                "OR json_extract(details,'$.reason') NOT IN ('cooldown','empty_pond','insufficient_fish'))",
                (user_id, target_id)).fetchone()
