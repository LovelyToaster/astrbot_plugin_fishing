import dataclasses
import sqlite3
import threading
from uuid import uuid4
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

from astrbot.api import logger

from ..domain.models import User, TaxRecord
from .abstract_repository import AbstractUserRepository

class SqliteUserRepository(AbstractUserRepository):
    """用户数据仓储的SQLite实现"""

    def __init__(self, db_path: str, statistics_repo=None):
        self.db_path = db_path
        self.statistics_repo = statistics_repo
        self._local = threading.local()
        self.daily_activity_enabled = False

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "connection", None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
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

    def get_by_id(self, user_id: str) -> Optional[User]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = cursor.fetchone()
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

    def update(self, user: User, _game_event=None, _checkin_date=None) -> None:
        """
        [已修正] 更新一个现有的用户记录。
        这个版本是动态的，可以处理 User 模型中的所有字段，未来扩展也无需修改。
        自动更新 max_coins 如果当前金币数超过历史最高。
        """
        # 自动更新历史最高金币数
        if user.coins > user.max_coins:
            user.max_coins = user.coins
        
        fields = [f.name for f in dataclasses.fields(User) if f.name != 'user_id']
        set_clause = ", ".join([f"{field} = ?" for field in fields])
        values = [getattr(user, field) for field in fields]
        values.append(user.user_id)
        
        sql = f"UPDATE users SET {set_clause} WHERE user_id = ?"

        coin_delta = 0
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                if _checkin_date is not None:
                    cursor.execute("INSERT INTO check_ins(user_id, check_in_date) VALUES (?, ?)",
                                   (user.user_id, _checkin_date))
                    cursor.execute("""DELETE FROM check_ins WHERE user_id=? AND check_in_date NOT IN
                        (SELECT check_in_date FROM check_ins WHERE user_id=? ORDER BY check_in_date DESC LIMIT 50)""",
                        (user.user_id, user.user_id))
                    cursor.execute("DELETE FROM check_ins WHERE check_in_date < ?",
                                   (_checkin_date - timedelta(days=30),))
                cursor.execute("SELECT coins FROM users WHERE user_id = ?", (user.user_id,))
                previous_row = cursor.fetchone()
                if previous_row is not None:
                    coin_delta = int(user.coins or 0) - int(previous_row[0] or 0)
                cursor.execute(sql, tuple(values))
                if cursor.rowcount == 0:
                    logger.warning(f"尝试更新不存在的用户 {user.user_id}，将转为添加操作。")
                    self.add(user) # 如果更新失败（比如用户不存在），则尝试添加
                else:
                    if _game_event in ("wipe", "wheel"):
                        cursor.execute("""INSERT INTO achievement_counters(user_id, metric, value)
                            VALUES (?, ?, 1) ON CONFLICT(user_id, metric)
                            DO UPDATE SET value=value+1""", (user.user_id, _game_event + "_completed"))
                    if _game_event and self.daily_activity_enabled:
                        from ..services.daily_activity_service import record_event
                        from ..utils import get_today
                        record_event(conn, user.user_id, get_today().isoformat(), _game_event, uuid4().hex)
                    if _checkin_date is not None and self.daily_activity_enabled:
                        from ..services.daily_activity_service import record_event
                        record_event(conn, user.user_id, _checkin_date.isoformat(),
                                     "signin", _checkin_date.isoformat())
                    conn.commit()
            if coin_delta and self.statistics_repo:
                self.statistics_repo.add_log(
                    user_id=user.user_id,
                    action_type="coin_earn" if coin_delta > 0 else "coin_spend",
                    success=True,
                    coin_amount=coin_delta,
                    details={"source": "user_balance_update"},
                )
        except sqlite3.Error as e:
            logger.error(f"更新用户 {user.user_id} 数据时发生数据库错误: {e}")
            raise

    def update_with_game_event(self, user: User, metric: str) -> None:
        if metric not in ("fishing", "wipe", "wheel"):
            raise ValueError("unknown game event")
        self.update(user, _game_event=metric)

    def update_with_checkin(self, user: User, checkin_date) -> None:
        self.update(user, _checkin_date=checkin_date)

    def adjust_balance(
        self,
        user_id: str,
        coins_delta: int = 0,
        premium_currency_delta: int = 0,
        required_coins: int = 0,
        required_premium_currency: int = 0,
    ) -> bool:
        """Atomically adjust currencies without overwriting unrelated user fields."""
        coins_delta = int(coins_delta)
        premium_currency_delta = int(premium_currency_delta)
        required_coins = max(0, int(required_coins))
        required_premium_currency = max(0, int(required_premium_currency))
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    UPDATE users
                    SET coins = coins + ?,
                        premium_currency = premium_currency + ?,
                        max_coins = MAX(COALESCE(max_coins, 0), coins + ?)
                    WHERE user_id = ?
                      AND COALESCE(coins, 0) >= ?
                      AND COALESCE(premium_currency, 0) >= ?
                      AND coins + ? >= 0
                      AND premium_currency + ? >= 0
                    """,
                    (
                        coins_delta,
                        premium_currency_delta,
                        coins_delta,
                        str(user_id),
                        required_coins,
                        required_premium_currency,
                        coins_delta,
                        premium_currency_delta,
                    ),
                )
                updated = cursor.rowcount == 1
                if updated:
                    conn.commit()
            if updated and coins_delta and self.statistics_repo:
                try:
                    self.statistics_repo.add_log(
                        user_id=str(user_id),
                        action_type="coin_earn" if coins_delta > 0 else "coin_spend",
                        success=True,
                        coin_amount=coins_delta,
                        details={"source": "atomic_balance_adjustment"},
                    )
                except Exception as log_error:
                    # The currency update is already committed; a secondary
                    # statistics failure must not interrupt reward settlement.
                    logger.error(
                        f"已更新用户 {user_id} 余额，但记录货币统计日志失败: {log_error}"
                    )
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
