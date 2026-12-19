from ..database.connections import open_database_connection
import dataclasses
from contextlib import nullcontext
import sqlite3
import threading
from uuid import uuid4
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

from astrbot.api import logger

from ..database.connection_manager import write_transaction
from ..domain.models import User, TaxRecord
from .abstract_repository import AbstractUserRepository

class SqliteUserRepository(AbstractUserRepository):
    """用户数据仓储的SQLite实现"""

    def __init__(self, db_path: str, statistics_repo=None):
        self.db_path = db_path
        self.statistics_repo = statistics_repo
        self._local = threading.local()
        self.daily_activity_enabled = False
        self.bait_stats_enabled = False

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path, detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES)
            self._local.connection = conn
        return conn

    def _row_to_user(self, row: sqlite3.Row) -> Optional[User]:
        """
        [已修正] 将数据库行安全地转换为 User 对象。
        现在可以正确读取所有新旧字段。
        """
        if not row:
            return None
            
        def parse_datetime(dt_val):
            if isinstance(dt_val, datetime):
                return dt_val
            if isinstance(dt_val, str):
                try:
                    return datetime.fromisoformat(dt_val.replace("Z", "+00:00"))
                except ValueError:
                    try:
                        return datetime.strptime(dt_val, "%Y-%m-%d %H:%M:%S.%f")
                    except ValueError:
                        try:
                            return datetime.strptime(dt_val, "%Y-%m-%d %H:%M:%S")
                        except ValueError:
                            return None
            return None
        
        # 使用 .keys() 检查字段是否存在，确保向后兼容性
        row_keys = row.keys()
        
        return User(
            user_id=row["user_id"],
            nickname=row["nickname"],
            coins=row["coins"],
            premium_currency=row["premium_currency"],
            total_fishing_count=row["total_fishing_count"],
            total_weight_caught=row["total_weight_caught"],
            total_coins_earned=row["total_coins_earned"],
            max_coins=row["max_coins"] if "max_coins" in row_keys else 0,
            consecutive_login_days=row["consecutive_login_days"],
            fish_pond_capacity=row["fish_pond_capacity"],
            aquarium_capacity=row["aquarium_capacity"] if "aquarium_capacity" in row_keys else 50,
            created_at=parse_datetime(row["created_at"]),
            equipped_rod_instance_id=row["equipped_rod_instance_id"],
            equipped_accessory_instance_id=row["equipped_accessory_instance_id"],
            current_title_id=row["current_title_id"],
            current_bait_id=row["current_bait_id"],
            bait_start_time=parse_datetime(row["bait_start_time"]),
            fallback_bait_id=row["fallback_bait_id"] if "fallback_bait_id" in row_keys else None,
            active_timed_bait_id=row["active_timed_bait_id"] if "active_timed_bait_id" in row_keys else None,

            max_wipe_bomb_multiplier=row["max_wipe_bomb_multiplier"] if "max_wipe_bomb_multiplier" in row_keys else 0.0,
            min_wipe_bomb_multiplier=row["min_wipe_bomb_multiplier"] if "min_wipe_bomb_multiplier" in row_keys else None,

            auto_fishing_enabled=bool(row["auto_fishing_enabled"]),
            last_fishing_time=parse_datetime(row["last_fishing_time"]),
            last_wipe_bomb_time=parse_datetime(row["last_wipe_bomb_time"]),
            last_steal_time=parse_datetime(row["last_steal_time"]),
            last_electric_fish_time=parse_datetime(row["last_electric_fish_time"]) if "last_electric_fish_time" in row_keys else None,
            last_login_time=parse_datetime(row["last_login_time"]),
            last_stolen_at=parse_datetime(row["last_stolen_at"]),
            wipe_bomb_forecast=row["wipe_bomb_forecast"],
            fishing_zone_id=row["fishing_zone_id"],

            # ==================== 在这里添加新字段 ====================
            wipe_bomb_attempts_today=row["wipe_bomb_attempts_today"] if "wipe_bomb_attempts_today" in row_keys else 0,
            last_wipe_bomb_date=row["last_wipe_bomb_date"] if "last_wipe_bomb_date" in row_keys else None,
            # --- 每日深海探险追踪 ---
            deep_sea_attempts_today=row["deep_sea_attempts_today"] if "deep_sea_attempts_today" in row_keys else 0,
            last_deep_sea_date=row["last_deep_sea_date"] if "last_deep_sea_date" in row_keys else None,
            # --- 补签计数 ---
            makeup_count_month=row["makeup_count_month"] if "makeup_count_month" in row_keys else None,
            makeup_count=row["makeup_count"] if "makeup_count" in row_keys else 0,
            # =========================================================

            # --- [关键修复] 添加所有命运之轮字段的读取 ---
            in_wheel_of_fate=bool(row["in_wheel_of_fate"]) if "in_wheel_of_fate" in row_keys else False,
            wof_current_level=row["wof_current_level"] if "wof_current_level" in row_keys else 0,
            wof_current_prize=row["wof_current_prize"] if "wof_current_prize" in row_keys else 0,
            wof_entry_fee=row["wof_entry_fee"] if "wof_entry_fee" in row_keys else 0,
            last_wof_play_time=parse_datetime(row["last_wof_play_time"]) if "last_wof_play_time" in row_keys else None,
            wof_last_action_time=parse_datetime(row["wof_last_action_time"]) if "wof_last_action_time" in row_keys else None,
            wof_plays_today=row["wof_plays_today"] if "wof_plays_today" in row_keys else 0,
            last_wof_date=row["last_wof_date"] if "last_wof_date" in row_keys else None,
            wof_used_protection=bool(row["wof_used_protection"]) if "wof_used_protection" in row_keys else False,
            wof_hextech_snapshot=row["wof_hextech_snapshot"] if "wof_hextech_snapshot" in row_keys else None,
            # --- [新功能] 添加骰宝冷却字段的读取 ---
            last_sicbo_time=parse_datetime(row["last_sicbo_time"]) if "last_sicbo_time" in row_keys else None,
            
            # --- [新功能] 添加交易所账户状态字段的读取 ---
            exchange_account_status=bool(row["exchange_account_status"]) if "exchange_account_status" in row_keys else False,
            
            # --- [新功能] 添加 AI 玩家标志字段的读取 ---
            is_ai=bool(row["is_ai"]) if "is_ai" in row_keys else False,

            # --- [新功能] 添加系统账户标志字段的读取 ---
            is_system=bool(row["is_system"]) if "is_system" in row_keys else False,

            # --- [展示柜系统] 添加展示柜字段的读取 ---
            showcase_capacity=row["showcase_capacity"] if "showcase_capacity" in row_keys else 10,
            showcase_signature=row["showcase_signature"] if "showcase_signature" in row_keys else "快来参观我的展示柜吧！",
        )

    def write_transaction(self):
        return write_transaction(self._get_connection())

    def get_by_id(self, user_id: str, *, conn=None) -> Optional[User]:
        if conn is None:
            conn = self._get_connection()
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return self._row_to_user(row)

    def check_exists(self, user_id: str) -> bool:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,))
            return cursor.fetchone() is not None

    def add(self, user: User) -> None:
        # 使用与 update 相同的动态方法，确保 add 也是完整的
        fields = [f.name for f in dataclasses.fields(User)]
        columns_clause = ", ".join(fields)
        placeholders_clause = ", ".join(["?"] * len(fields))
        values = [getattr(user, field) for field in fields]

        sql = f"INSERT INTO users ({columns_clause}) VALUES ({placeholders_clause})"

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, tuple(values))
            conn.commit()

    def settle_social(self, conn, before: User, after: User, *, kind: str):
        fields = {"steal": "last_steal_time", "electric_fish": "last_electric_fish_time"}
        if kind not in fields:
            raise ValueError("无效的社交操作")
        if not self.apply_balance_delta(conn, before.user_id, coins_delta=after.coins - before.coins):
            raise ValueError("社交操作余额结算失败")
        name = fields[kind]
        conn.execute(f"UPDATE users SET {name}=? WHERE user_id=?", (getattr(after, name), before.user_id))

    def settle_wheel(self, conn, before: User, after: User, *, completed: int):
        if not self.apply_balance_delta(conn, before.user_id, coins_delta=after.coins - before.coins):
            raise ValueError("命运之轮余额结算失败")
        names = ("in_wheel_of_fate", "wof_current_level", "wof_current_prize", "wof_entry_fee",
                 "wof_last_action_time", "last_wof_play_time", "wof_plays_today", "last_wof_date",
                 "wof_used_protection", "wof_hextech_snapshot")
        conn.execute("UPDATE users SET " + ", ".join(f"{name}=?" for name in names) + " WHERE user_id=?",
                     (*[getattr(after, name) for name in names], before.user_id))
        if completed:
            conn.execute("""INSERT INTO achievement_counters(user_id, metric, value)
                VALUES (?, 'wheel_completed', ?) ON CONFLICT(user_id, metric)
                DO UPDATE SET value=value+excluded.value""", (before.user_id, completed))
            if self.daily_activity_enabled:
                from ..services.daily_activity_service import record_event
                from ..utils import get_today
                for _ in range(completed):
                    record_event(conn, before.user_id, get_today().isoformat(), "wheel", uuid4().hex)

    def settle_wipe_bomb(self, conn, before: User, after: User, *, completed: bool):
        if not self.apply_balance_delta(conn, before.user_id, coins_delta=after.coins - before.coins):
            raise ValueError("擦弹余额结算失败")
        conn.execute("""UPDATE users SET wipe_bomb_attempts_today=?, last_wipe_bomb_date=?,
                     wipe_bomb_forecast=?, max_wipe_bomb_multiplier=?, min_wipe_bomb_multiplier=?
                     WHERE user_id=?""", (after.wipe_bomb_attempts_today, after.last_wipe_bomb_date,
                     after.wipe_bomb_forecast, after.max_wipe_bomb_multiplier,
                     after.min_wipe_bomb_multiplier, before.user_id))
        if completed:
            conn.execute("""INSERT INTO achievement_counters(user_id, metric, value)
                VALUES (?, 'wipe_completed', 1) ON CONFLICT(user_id, metric)
                DO UPDATE SET value=value+1""", (before.user_id,))
            if self.daily_activity_enabled:
                from ..services.daily_activity_service import record_event
                record_event(conn, before.user_id, after.last_wipe_bomb_date, "wipe", uuid4().hex)

    def settle_checkin(self, conn, user: User, *, coins_delta: int = 0,
                       premium_delta: int = 0, checkin_date=None) -> None:
        """只更新签到拥有的状态；记录和奖励由调用方在同一事务提交。"""
        if not self.apply_balance_delta(conn, user.user_id, coins_delta=coins_delta,
                                        premium_currency_delta=premium_delta):
            raise ValueError("签到余额结算失败")
        conn.execute("""UPDATE users SET consecutive_login_days=?, last_login_time=?,
                     makeup_count_month=?, makeup_count=? WHERE user_id=?""",
                     (user.consecutive_login_days, user.last_login_time,
                      user.makeup_count_month, user.makeup_count, user.user_id))
        if checkin_date is not None and self.daily_activity_enabled:
            from ..services.daily_activity_service import record_event
            record_event(conn, user.user_id, checkin_date.isoformat(), "signin", checkin_date.isoformat())

    def settle_fishing(self, conn, before: User, after: User, *, caught: bool) -> None:
        """在调用方事务内结算一竿，仅写钓鱼拥有的字段。"""
        if not self.apply_balance_delta(
            conn, before.user_id,
            coins_delta=after.coins - before.coins,
            premium_currency_delta=(after.premium_currency or 0) - (before.premium_currency or 0),
        ):
            raise ValueError("钓鱼余额结算失败")
        counters = ("total_fishing_count", "total_weight_caught", "total_coins_earned")
        states = ("fishing_zone_id", "current_bait_id", "bait_start_time", "active_timed_bait_id",
                  "equipped_rod_instance_id", "equipped_accessory_instance_id", "last_fishing_time")
        clauses, values = [], []
        for name in counters:
            delta = getattr(after, name) - getattr(before, name)
            if delta:
                clauses.append(f"{name} = COALESCE({name}, 0) + ?")
                values.append(delta)
        for name in states:
            if getattr(after, name) != getattr(before, name):
                clauses.append(f"{name} = ?")
                values.append(getattr(after, name))
        if clauses:
            conn.execute("UPDATE users SET " + ", ".join(clauses) + " WHERE user_id = ?",
                         (*values, before.user_id))
        if caught and self.daily_activity_enabled:
            from ..services.daily_activity_service import record_event
            from ..utils import get_today
            record_event(conn, before.user_id, get_today().isoformat(), "fishing", uuid4().hex)

    def record_bait_cast(self, conn, user: User, result: Dict[str, Any], automatic: bool) -> None:
        bait = result.get("bait") or {}
        fish = result.get("fish") or {}
        value = fish.get("value", 0)
        premium = fish.get("sell_currency") == "premium"
        conn.execute("""
            INSERT INTO fishing_bait_daily
                (day, user_id, zone_id, automatic, bait_id, casts, catches, used, fee, coins_value, premium_value)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
            ON CONFLICT(day, user_id, zone_id, automatic, bait_id) DO UPDATE SET
                casts = casts + 1, catches = catches + excluded.catches,
                used = used + excluded.used, fee = fee + excluded.fee,
                coins_value = coins_value + excluded.coins_value,
                premium_value = premium_value + excluded.premium_value
        """, (user.last_fishing_time.date().isoformat(), user.user_id, user.fishing_zone_id,
              int(automatic), bait.get("bait_id", 0), fish.get("catches", 0), bait.get("consumed", 0),
              result["cast_paid"], 0 if premium else value, value if premium else 0))

    def get_auto_bait_summary(self, user_id: str, day: str) -> Dict[str, int]:
        row = self._get_connection().execute("""
            SELECT COALESCE(SUM(casts), 0) AS casts,
                   COALESCE(SUM(CASE WHEN bait_id > 0 THEN casts ELSE 0 END), 0) AS bait_casts,
                   COALESCE(SUM(used), 0) AS used
            FROM fishing_bait_daily WHERE day = ? AND user_id = ? AND automatic = 1
        """, (day, user_id)).fetchone()
        return dict(row)

    def record_bait_selection(self, conn, user: User, bait_id: int, day: str) -> None:
        conn.execute("""
            INSERT INTO fishing_bait_daily
                (day, user_id, zone_id, automatic, bait_id, casts, catches, used, fee, coins_value, premium_value, selections)
            VALUES (?, ?, ?, 0, ?, 0, 0, 0, 0, 0, 0, 1)
            ON CONFLICT(day, user_id, zone_id, automatic, bait_id) DO UPDATE SET
                selections = selections + 1
        """, (day, user.user_id, user.fishing_zone_id or 0, bait_id))

    def update_nickname(self, user_id: str, nickname: str) -> bool:
        with self.write_transaction() as conn:
            return conn.execute(
                "UPDATE users SET nickname = ? WHERE user_id = ?", (nickname, user_id)
            ).rowcount == 1

    def sync_platform_nickname(self, user_id: str, nickname: str) -> None:
        conn = self._get_connection()
        row = conn.execute(
            "SELECT nickname FROM users WHERE user_id = ? AND is_ai = 0 AND is_system = 0",
            (user_id,),
        ).fetchone()
        if row is None or row["nickname"] == nickname:
            return

        with self.write_transaction() as conn:
            conn.execute(
                "UPDATE users SET nickname = ? WHERE user_id = ? "
                "AND is_ai = 0 AND is_system = 0 AND nickname IS ?",
                (nickname, user_id, row["nickname"]),
            )

    def update_player_fields(self, user_id: str, fields: Dict[str, Any], *, conn=None) -> bool:
        allowed = {
            "nickname", "coins", "premium_currency", "total_fishing_count",
            "total_weight_caught", "total_coins_earned", "consecutive_login_days",
            "last_sicbo_time", "wipe_bomb_forecast", "last_steal_time", "aquarium_capacity", "showcase_signature", "exchange_account_status", "is_ai",
            "current_title_id", "current_bait_id", "bait_start_time", "fallback_bait_id", "active_timed_bait_id",
            "equipped_rod_instance_id", "equipped_accessory_instance_id",
            "fish_pond_capacity", "fishing_zone_id", "auto_fishing_enabled", "last_fishing_time",
        }
        if fields.keys() - allowed:
            raise ValueError("Unsupported player field")
        if not fields:
            return self.check_exists(user_id)

        assignments = [f"{name} = ?" for name in fields]
        values = list(fields.values())
        delta = 0
        with (nullcontext(conn) if conn is not None else self.write_transaction()) as active:
            if "coins" in fields:
                row = active.execute("SELECT coins FROM users WHERE user_id = ?", (user_id,)).fetchone()
                if row is None:
                    return False
                delta = fields["coins"] - int(row[0] or 0)
                assignments.append("max_coins = MAX(COALESCE(max_coins, 0), ?)")
                values.append(fields["coins"])
            updated = active.execute(
                f"UPDATE users SET {', '.join(assignments)} WHERE user_id = ?",
                (*values, user_id),
            ).rowcount == 1
        if updated and conn is None:
            self.record_balance_statistics(user_id, delta, source="user_balance_update")
        return updated

    def apply_balance_delta(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        *,
        coins_delta: int = 0,
        premium_currency_delta: int = 0,
        required_coins: int = 0,
        required_premium_currency: int = 0,
    ) -> bool:
        """Apply a guarded balance update on the caller's transaction."""
        coins_delta = int(coins_delta)
        premium_currency_delta = int(premium_currency_delta)
        return conn.execute(
            """
            UPDATE users
            SET coins = COALESCE(coins, 0) + ?,
                premium_currency = COALESCE(premium_currency, 0) + ?,
                max_coins = MAX(COALESCE(max_coins, 0), COALESCE(coins, 0) + ?)
            WHERE user_id = ?
              AND COALESCE(coins, 0) >= ?
              AND COALESCE(premium_currency, 0) >= ?
              AND COALESCE(coins, 0) + ? >= 0
              AND COALESCE(premium_currency, 0) + ? >= 0
            """,
            (
                coins_delta, premium_currency_delta, coins_delta, str(user_id),
                max(0, int(required_coins)), max(0, int(required_premium_currency)),
                coins_delta, premium_currency_delta,
            ),
        ).rowcount == 1

    def record_balance_statistics(self, user_id: str, coins_delta: int, *, source: str) -> None:
        if not coins_delta or not self.statistics_repo:
            return
        try:
            self.statistics_repo.add_log(
                user_id=str(user_id),
                action_type="coin_earn" if coins_delta > 0 else "coin_spend",
                success=True,
                coin_amount=coins_delta,
                details={"source": source},
            )
        except Exception as exc:
            logger.error(f"已更新用户 {user_id} 余额，但记录货币统计日志失败: {exc}")

    def deduct_balance_up_to(self, user_id: str, amount: int, *, currency="coins") -> int:
        """管理员批量扣款在事务内读取当前余额，至多扣到零。"""
        if currency not in ("coins", "premium_currency") or amount < 0:
            raise ValueError("无效的扣款参数")
        with self.write_transaction() as conn:
            row = conn.execute(f"SELECT {currency} FROM users WHERE user_id=?", (user_id,)).fetchone()
            if row is None:
                return 0
            deduction = min(max(0, int(row[0] or 0)), int(amount))
            kwargs = {"coins_delta" if currency == "coins" else "premium_currency_delta": -deduction}
            if not self.apply_balance_delta(conn, user_id, **kwargs):
                raise ValueError("管理员扣款失败")
        if currency == "coins":
            self.record_balance_statistics(user_id, -deduction, source="admin_deduction")
        return deduction

    def adjust_balance(
        self,
        user_id: str,
        coins_delta: int = 0,
        premium_currency_delta: int = 0,
        required_coins: int = 0,
        required_premium_currency: int = 0,
    ) -> bool:
        """Atomically adjust currencies without overwriting unrelated user fields."""
        try:
            with self.write_transaction() as conn:
                updated = self.apply_balance_delta(
                    conn, user_id, coins_delta=coins_delta,
                    premium_currency_delta=premium_currency_delta,
                    required_coins=required_coins,
                    required_premium_currency=required_premium_currency,
                )
            if updated:
                self.record_balance_statistics(user_id, int(coins_delta), source="atomic_balance_adjustment")
            return updated
        except sqlite3.Error as e:
            logger.error(f"原子更新用户 {user_id} 货币余额时发生数据库错误: {e}")
            raise

    def get_all_user_ids(self, auto_fishing_only: bool = False) -> List[str]:
        query = "SELECT user_id FROM users"
        if auto_fishing_only:
            query += " WHERE auto_fishing_enabled = 1"
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query)
            return [row["user_id"] for row in cursor.fetchall()]

    def _get_top_users_base_query(self, order_by_column: str, limit: int) -> List[User]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            if order_by_column not in ["total_fishing_count", "coins", "total_weight_caught", "max_coins"]:
                raise ValueError("Invalid order by column")
            
            query = f"SELECT * FROM users WHERE user_id != 'SYSTEM' ORDER BY {order_by_column} DESC LIMIT ?"
            cursor.execute(query, (limit,))
            return [self._row_to_user(row) for row in cursor.fetchall()]

    def get_top_users_by_fish_count(self, limit: int) -> List[User]:
        return self._get_top_users_base_query("total_fishing_count", limit)

    def get_top_users_by_coins(self, limit: int) -> List[User]:
        return self._get_top_users_base_query("coins", limit)

    def get_top_users_by_max_coins(self, limit: int) -> List[User]:
        """获取历史最高金币排行榜"""
        return self._get_top_users_base_query("max_coins", limit)

    def get_top_users_by_weight(self, limit: int) -> List[User]:
        return self._get_top_users_base_query("total_weight_caught", limit)

    def get_high_value_users(self, threshold: int) -> List[User]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users WHERE coins >= ?", (threshold,))
            return [self._row_to_user(row) for row in cursor.fetchall()]

    def get_random_active_human(self, exclude_ids: list = None) -> Optional[User]:
        """
        随机获取一个活跃的真人用户（is_ai=0 且 is_system=0），排除指定 ID 列表。

        Args:
            exclude_ids: 需要排除的用户 ID 列表，默认为 None

        Returns:
            随机真人用户，若没有符合条件的用户则返回 None
        """
        base_where = "is_ai = 0 AND is_system = 0"

        if exclude_ids:
            placeholders = ", ".join(["?"] * len(exclude_ids))
            sql = f"SELECT * FROM users WHERE {base_where} AND user_id NOT IN ({placeholders}) ORDER BY RANDOM() LIMIT 1"
            params = exclude_ids
        else:
            sql = f"SELECT * FROM users WHERE {base_where} ORDER BY RANDOM() LIMIT 1"
            params = ()

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(sql, params)
            row = cursor.fetchone()
            return self._row_to_user(row)
    
    # 其他辅助方法保持不变...
    def get_all_users(self, limit: int = 100, offset: int = 0) -> List[User]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users ORDER BY created_at DESC LIMIT ? OFFSET ?", (limit, offset))
            return [self._row_to_user(row) for row in cursor.fetchall()]

    def get_users_count(self) -> int:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM users")
            return cursor.fetchone()[0]

    def search_users(self, keyword: str, limit: int = 50, offset: int = 0) -> List[User]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM users 
                WHERE user_id LIKE ? OR nickname LIKE ? 
                ORDER BY created_at DESC 
                LIMIT ? OFFSET ?
            """, (f"%{keyword}%", f"%{keyword}%", limit, offset))
            return [self._row_to_user(row) for row in cursor.fetchall()]

    def get_search_users_count(self, keyword: str) -> int:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT COUNT(*) FROM users WHERE user_id LIKE ? OR nickname LIKE ?",
                (f"%{keyword}%", f"%{keyword}%")
            )
            return cursor.fetchone()[0]

    def delete_user(self, user_id: str) -> bool:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            try:
                # 展示柜关系和位置主题没有依赖数据库外键，删除用户时主动清理，
                # 避免留下无法归属的槽位记录。
                cursor.execute("DELETE FROM user_showcase WHERE user_id = ?", (user_id,))
                cursor.execute(
                    "DELETE FROM user_showcase_slot_settings WHERE user_id = ?",
                    (user_id,),
                )
                cursor.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
                conn.commit()
                return cursor.rowcount > 0
            except sqlite3.Error:
                conn.rollback()
                return False
