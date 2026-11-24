from ..utils import get_server_now, as_server_time
from ..database.connections import open_database_connection
import sqlite3
import threading
import json
from typing import Optional, List, Dict, Any
from datetime import datetime

# 导入抽象基类和领域模型
from ..database.connection_manager import write_connection
from .abstract_repository import AbstractAchievementRepository, UserAchievementProgress
from ..domain.models import Achievement

class SqliteAchievementRepository(AbstractAchievementRepository):
    """成就数据仓储的SQLite实现"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path, detect_types=sqlite3.PARSE_DECLTYPES)
            self._local.connection = conn
        return conn

    def _row_to_achievement(self, row: sqlite3.Row) -> Optional[Achievement]:
        if not row:
            return None
        data = dict(row)
        data["is_repeatable"] = bool(data.get("is_repeatable", 0))
        return Achievement(**data)

    def get_all_achievements(self) -> List[Achievement]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM achievements ORDER BY achievement_id")
            return [self._row_to_achievement(row) for row in cursor.fetchall()]

    def get_user_progress(self, user_id: str) -> UserAchievementProgress:
        """获取指定用户的所有成就进度"""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT achievement_id, current_progress, completed_at
                FROM user_achievement_progress
                WHERE user_id = ?
            """, (user_id,))
            rows = cursor.fetchall()
            progress = {}
            for row in rows:
                achievement_id = row["achievement_id"]
                progress[achievement_id] = {
                    "progress": row["current_progress"],
                    "completed_at": row["completed_at"]
                }
            return progress

    def update_user_progress(self, user_id: str, achievement_id: int, progress: int,
                             completed_at: Optional[datetime]) -> None:
        with self._get_connection() as conn:
            cursor = conn.cursor()

            # 1. 检查记录是否已存在
            cursor.execute(
                "SELECT completed_at FROM user_achievement_progress WHERE user_id = ? AND achievement_id = ?",
                (user_id, achievement_id))
            record = cursor.fetchone()

            if record:
                # 2. 如果记录存在，则执行 UPDATE
                # 仅当记录中原来的 completed_at 为空时，才更新它，确保完成时间只记录一次
                db_completed_at = record["completed_at"]
                final_completed_at = db_completed_at if db_completed_at else completed_at

                cursor.execute("""
                    UPDATE user_achievement_progress
                    SET current_progress = ?, completed_at = ?
                    WHERE user_id = ? AND achievement_id = ?
                """, (progress, final_completed_at, user_id, achievement_id))
            else:
                # 3. 如果记录不存在，则执行 INSERT
                cursor.execute("""
                    INSERT INTO user_achievement_progress (user_id, achievement_id, current_progress, completed_at)
                    VALUES (?, ?, ?, ?)
                """, (user_id, achievement_id, progress, completed_at))

            conn.commit()

    def grant_title_to_user(self, user_id: str, title_id: int, *, conn=None) -> None:
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute("INSERT OR IGNORE INTO user_titles (user_id, title_id, unlocked_at) VALUES (?, ?, ?)", (user_id, title_id, get_server_now()))

    def revoke_title_from_user(self, user_id: str, title_id: int) -> None:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM user_titles WHERE user_id = ? AND title_id = ?", (user_id, title_id))
            conn.commit()

    def increment_counter(self, user_id: str, metric: str, delta: int = 1) -> None:
        """原子累加用户的成就统计计数器"""
        if not metric or int(delta or 0) <= 0:
            return
        conn = self._get_connection()
        with conn:
            conn.execute(
                """INSERT INTO achievement_counters (user_id, metric, value)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, metric) DO UPDATE SET value = value + excluded.value""",
                (user_id, str(metric), int(delta)),
            )

    def increment_counters_batch(self, user_id: str, deltas: Dict[str, int], *, conn=None) -> None:
        """批量原子累加多个成就统计计数器"""
        valid = [(user_id, str(k), int(v)) for k, v in (deltas or {}).items() if k and int(v or 0) > 0]
        if not valid:
            return
        with write_connection(self._get_connection, conn) as conn:
            conn.executemany(
                """INSERT INTO achievement_counters (user_id, metric, value)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, metric) DO UPDATE SET value = value + excluded.value""",
                valid,
            )

    # --- 新增的成就检查方法实现 ---

    def get_user_unique_fish_count(self, user_id: str) -> int:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM user_fish_stats WHERE user_id = ?", (user_id,))
            result = cursor.fetchone()
            return result[0] if result else 0

    def get_user_garbage_count(self, user_id: str) -> int:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            # 垃圾定义：稀有度为1且基础价值<=2
            cursor.execute("""
                SELECT SUM(ufi.quantity) FROM user_fish_inventory ufi
                JOIN fish f ON ufi.fish_id = f.fish_id
                WHERE ufi.user_id = ? AND f.rarity = 1 AND f.base_value <= 2
            """, (user_id,))
            result = cursor.fetchone()
            return result[0] if result and result[0] is not None else 0

    def has_caught_heavy_fish(self, user_id: str, weight: int) -> bool:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM user_fish_stats WHERE user_id = ? AND max_weight >= ? LIMIT 1", (user_id, weight))
            return cursor.fetchone() is not None

    def get_achievement_metrics(self, user_id):
        conn = self._get_connection()
        stats = conn.execute("""SELECT COUNT(*), COALESCE(MAX(max_weight), 0)
            FROM user_fish_stats WHERE user_id=?""", (user_id,)).fetchone()
        caught_fish_counts = {}
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(user_fish_stats)")
            cols = {r[1] for r in cursor.fetchall()}
            if "total_caught" in cols:
                for row in conn.execute(
                    "SELECT fish_id, total_caught FROM user_fish_stats WHERE user_id=?",
                    (user_id,),
                ):
                    caught_fish_counts[int(row["fish_id"])] = int(row["total_caught"] or 0)
            else:
                for row in conn.execute(
                    "SELECT fish_id FROM user_fish_stats WHERE user_id=?",
                    (user_id,),
                ):
                    caught_fish_counts[int(row["fish_id"])] = 1
        except Exception:
            pass
        checkins = conn.execute("SELECT COUNT(*) FROM achievement_checkin_days WHERE user_id=?", (user_id,)).fetchone()[0]
        counters = {row["metric"]: row["value"] for row in conn.execute(
            "SELECT metric,value FROM achievement_counters WHERE user_id=?", (user_id,))}
        rarities = {"rod": 0, "accessory": 0}
        for row in conn.execute("""SELECT item_type,MAX(rarity) AS rarity FROM achievement_equipment_history
                WHERE user_id=? GROUP BY item_type""", (user_id,)):
            rarities[row["item_type"]] = row["rarity"]
        runs = sites = 0
        for row in conn.execute("""SELECT s.status,s.state_json FROM deep_sea_sessions s
                JOIN deep_sea_settlements d ON d.session_id=s.session_id
                WHERE s.user_id=?""", (user_id,)):
            if row["status"] in ("completed", "returned"):
                runs += 1
            state = json.loads(row["state_json"])
            sites += len(set(state.get("visited", [])) - {"0,2"})
        return {
            **self._stock_metrics(conn, user_id),
            "fish_species": stats[0],
            "max_fish_kg": stats[1] / 1000,
            "checkin_days": checkins,
            "refine_success": counters.get("refine_success", 0),
            "fish_sold": counters.get("fish_sold", 0),
            "deep_sea_settled": counters.get("deep_sea_settled", 0),
            "wheel_completed": counters.get("wheel_completed", 0),
            "wipe_completed": counters.get("wipe_completed", 0),
            "daily_activity_completed": counters.get("daily_activity_completed", 0),
            "rod_rarity": rarities["rod"],
            "accessory_rarity": rarities["accessory"],
            "deep_sea_runs": runs,
            "deep_sea_sites": sites,
            "counters": counters,
            "caught_fish_counts": caught_fish_counts,
        }

    @staticmethod
    def _stock_metrics(conn, user_id):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='stock_trades' AND type='table'").fetchone():
            return {}
        row = conn.execute(
            """SELECT
                (SELECT COUNT(DISTINCT symbol) FROM stock_trades WHERE user_id=?1 AND side='buy'),
                EXISTS(SELECT 1 FROM stock_trades WHERE user_id=?1 AND side='sell'),
                EXISTS(SELECT 1 FROM stock_orders WHERE user_id=?1 AND status='filled'),
                (SELECT COUNT(DISTINCT hour) FROM stock_dividends WHERE user_id=?1 AND paid=1 AND amount>0)
            """, (user_id,),
        ).fetchone()
        return dict(zip(("stock_bought_symbols", "stock_first_sale", "stock_filled_order",
                         "stock_dividend_hours"), row))

    def complete_and_reward(
        self,
        user_id,
        achievement_id,
        progress,
        old_reward,
        premium_amount,
        name=None,
        extra_title_name: Optional[str] = None,
    ):
        """Atomically complete an achievement and pay each reward at most once.

        A legacy completed row does not prove its original reward was paid, so
        only the newly introduced premium reward is granted for that row.
        """
        conn = self._get_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT completed_at FROM user_achievement_progress WHERE user_id=? AND achievement_id=?",
                (user_id, achievement_id),
            ).fetchone()
            completed = bool(row and row["completed_at"])
            if not completed:
                if old_reward:
                    reward_type, value, quantity = old_reward
                    if reward_type in ("coins", "premium_currency"):
                        if int(value or 0) * int(quantity or 0) > 0:
                            column = "coins" if reward_type == "coins" else "premium_currency"
                            amount = int(value) * int(quantity)
                            if column == "coins":
                                updated = conn.execute("""UPDATE users SET coins=COALESCE(coins,0)+?,
                                    max_coins=MAX(COALESCE(max_coins,0),COALESCE(coins,0)+?)
                                    WHERE user_id=?""", (amount, amount, user_id)).rowcount
                            else:
                                updated = conn.execute("UPDATE users SET premium_currency=COALESCE(premium_currency,0)+? WHERE user_id=?", (amount, user_id)).rowcount
                            if updated != 1:
                                raise ValueError("Achievement user not found")
                    elif reward_type == "title":
                        conn.execute("INSERT OR IGNORE INTO user_titles(user_id, title_id, unlocked_at) VALUES (?, ?, ?)", (user_id, value, get_server_now()))
                    elif reward_type == "bait":
                        conn.execute("""INSERT INTO user_bait_inventory(user_id, bait_id, quantity)
                            VALUES (?, ?, ?) ON CONFLICT(user_id, bait_id)
                            DO UPDATE SET quantity=quantity+excluded.quantity""", (user_id, value, quantity))
                    else:
                        raise ValueError("Unsupported achievement reward: " + reward_type)

                if extra_title_name and str(extra_title_name).strip():
                    t_name = str(extra_title_name).strip()
                    t_row = conn.execute("SELECT title_id FROM titles WHERE name = ?", (t_name,)).fetchone()
                    if t_row:
                        t_id = int(t_row["title_id"])
                    else:
                        cur = conn.execute(
                            "INSERT INTO titles (name, description, display_format) VALUES (?, ?, ?)",
                            (t_name, f"达成节日成就【{name or t_name}】获得", f"🏆{t_name}"),
                        )
                        t_id = int(cur.lastrowid)
                    conn.execute(
                        "INSERT OR IGNORE INTO user_titles(user_id, title_id, unlocked_at) VALUES (?, ?, ?)",
                        (user_id, t_id, get_server_now()),
                    )

                conn.execute("""INSERT INTO user_achievement_progress(user_id, achievement_id, current_progress, completed_at)
                    VALUES (?, ?, ?, ?) ON CONFLICT(user_id, achievement_id) DO UPDATE SET
                    current_progress=excluded.current_progress, completed_at=excluded.completed_at""",
                    (user_id, achievement_id, progress, get_server_now()))

            inserted = 0
            prem_val = int(premium_amount or 0)
            if prem_val > 0:
                inserted = conn.execute("""INSERT OR IGNORE INTO achievement_reward_ledger
                    (user_id, achievement_id, reward_kind, premium_amount) VALUES (?, ?, 'premium_v1', ?)""",
                    (user_id, achievement_id, prem_val)).rowcount
                if inserted:
                    updated = conn.execute("UPDATE users SET premium_currency=COALESCE(premium_currency, 0)+? WHERE user_id=?", (prem_val, user_id)).rowcount
                    if updated != 1:
                        raise ValueError("Achievement user not found")
                    if name:
                        conn.execute("""INSERT INTO achievement_notification_outbox
                            (user_id,achievement_id,achievement_name,amount) VALUES (?,?,?,?)""",
                            (user_id, achievement_id, name, prem_val))
                        pending = conn.execute("""SELECT id, details FROM notifications
                            WHERE recipient_id=? AND type='achievement' AND is_read=0
                            ORDER BY id DESC LIMIT 1""", (user_id,)).fetchone()
                        detail = {"name": name, "amount": prem_val}
                        now = get_server_now().isoformat(sep=" ", timespec="seconds")
                        if pending:
                            payload = json.loads(pending["details"])
                            payload.setdefault("items", []).append(detail)
                            payload["amount"] = payload.get("amount", 0) + prem_val
                            conn.execute("UPDATE notifications SET details=?,created_at=? WHERE id=?",
                                         (json.dumps(payload, ensure_ascii=False), now, pending["id"]))
                        else:
                            conn.execute("""INSERT INTO notifications
                                (recipient_id,sender_nickname,type,details,is_read,created_at)
                                VALUES (?, '成就', 'achievement', ?, 0, ?)""",
                                (user_id, json.dumps({"items": [detail], "amount": prem_val}, ensure_ascii=False), now))
            conn.commit()
            return bool(inserted or not completed)
        except Exception:
            conn.rollback()
            raise

    def save_achievement_session(self, user_id, platform, origin, platform_user_id):
        conn = self._get_connection()
        with conn:
            conn.execute("""INSERT INTO achievement_user_sessions(user_id,platform,origin,platform_user_id)
                SELECT user_id,?,?,? FROM users WHERE user_id=? AND COALESCE(is_ai,0)=0
                ON CONFLICT(user_id) DO UPDATE SET platform=excluded.platform, origin=excluded.origin,
                platform_user_id=excluded.platform_user_id, updated_at=CURRENT_TIMESTAMP
                WHERE platform<>excluded.platform OR origin<>excluded.origin
                   OR platform_user_id<>excluded.platform_user_id""",
                (platform, origin, platform_user_id, user_id))

    def pending_achievement_notifications(self, user_id):
        conn = self._get_connection()
        session = conn.execute("SELECT * FROM achievement_user_sessions WHERE user_id=?", (user_id,)).fetchone()
        rows = conn.execute("""SELECT achievement_id,achievement_name,amount FROM achievement_notification_outbox
            WHERE user_id=? AND sent_at IS NULL ORDER BY achievement_id""", (user_id,)).fetchall()
        return (dict(session) if session else None, [dict(row) for row in rows])

    def mark_achievement_notifications_sent(self, user_id, ids):
        if not ids:
            return
        conn = self._get_connection()
        with conn:
            conn.executemany("""UPDATE achievement_notification_outbox SET sent_at=CURRENT_TIMESTAMP
                WHERE user_id=? AND achievement_id=? AND sent_at IS NULL""", [(user_id, item) for item in ids])

    def has_wipe_bomb_multiplier(self, user_id: str, multiplier: float) -> bool:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM wipe_bomb_log WHERE user_id = ? AND reward_multiplier >= ? LIMIT 1", (user_id, multiplier))
            return cursor.fetchone() is not None

    def has_item_of_rarity(self, user_id: str, item_type: str, rarity: int) -> bool:
        query = ""
        if item_type == "rod":
            query = """
                SELECT 1 FROM user_rods ur JOIN rods r ON ur.rod_id = r.rod_id
                WHERE ur.user_id = ? AND r.rarity = ? LIMIT 1
            """
        elif item_type == "accessory":
            query = """
                SELECT 1 FROM user_accessories ua JOIN accessories a ON ua.accessory_id = a.accessory_id
                WHERE ua.user_id = ? AND a.rarity = ? LIMIT 1
            """
        else:
            return False

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, (user_id, rarity))
            return cursor.fetchone() is not None
