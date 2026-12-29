from ..database.connections import open_database_connection
from contextlib import nullcontext
import sqlite3
import threading
from typing import Optional, List, Dict, Any

# 导入抽象基类和领域模型
from ..database.connection_manager import write_connection
from .abstract_repository import AbstractGachaRepository
from ..domain.models import GachaPool, GachaPoolItem, UserGachaPity, UserGachaUp

class SqliteGachaRepository(AbstractGachaRepository):
    """抽卡仓储的SQLite实现"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path)
            self._local.connection = conn
        return conn

    # --- 私有映射辅助方法 ---
    def _row_to_gacha_pool(self, row: sqlite3.Row) -> Optional[GachaPool]:
        if not row:
            return None
        return GachaPool(**row)

    def _row_to_gacha_pool_item(self, row: sqlite3.Row) -> Optional[GachaPoolItem]:
        if not row:
            return None
        return GachaPoolItem(**row)

    # --- Gacha Read Methods ---
    def get_pool_by_id(self, pool_id: int) -> Optional[GachaPool]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM gacha_pools WHERE gacha_pool_id = ?", (pool_id,))
            pool_row = cursor.fetchone()
            if not pool_row:
                return None

            pool = self._row_to_gacha_pool(pool_row)
            pool.items = self.get_pool_items(pool_id) # 填充奖池物品
            return pool

    def get_pool_items(self, pool_id: int) -> List[GachaPoolItem]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            # 获取指定抽卡池的所有物品以及物品的详细信息
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT
                    gacha_pool_item_id,
                    gacha_pool_id,
                    item_type,
                    item_id,
                    weight,
                    quantity
                FROM
                    gacha_pool_items
                WHERE
                    gacha_pool_id = ?
            """, (pool_id,))

            items = []
            for row in cursor.fetchall():
                item = GachaPoolItem(
                    gacha_pool_item_id=row[0],
                    gacha_pool_id=row[1],
                    item_type=row[2],
                    item_id=row[3],
                    weight=row[4],
                    quantity=row[5]
                )
                items.append(item)

            return items

    def get_all_pools(self) -> List[GachaPool]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM gacha_pools ORDER BY gacha_pool_id")
            rows = cursor.fetchall()  # 只获取一次结果

            pools = []
            for row in rows:
                pool = self._row_to_gacha_pool(row)
                if pool:
                    # 为每个奖池填充物品列表
                    pool.items = self.get_pool_items(pool.gacha_pool_id)
                    pools.append(pool)

            return pools

    def get_free_pools(self) -> List[GachaPool]:
        """查找所有免费的抽卡池"""
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM gacha_pools WHERE cost_coins = 0 AND cost_premium_currency = 0"
            )
            return [self._row_to_gacha_pool(row) for row in cursor.fetchall()]

    # --- Admin Panel CRUD Methods ---

    # Pool CRUD
    def update_pool_price(self, pool_id, coins, premium, *, conn=None):
        with write_connection(self._get_connection, conn) as conn:
            conn.execute(
                "UPDATE gacha_pools SET cost_coins = ?, cost_premium_currency = ? WHERE gacha_pool_id = ?",
                (coins, premium, pool_id),
            )

    def add_pool_template(self, data: Dict[str, Any]) -> None:
        """后台添加一个新抽卡池"""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO gacha_pools (name, description, cost_coins, cost_premium_currency, is_limited_time, open_until)
                VALUES (:name, :description, :cost_coins, :cost_premium_currency, :is_limited_time, :open_until)
            """, {
                "name": data.get("name"),
                "description": data.get("description"),
                "cost_coins": data.get("cost_coins", 0),
                "cost_premium_currency": data.get("cost_premium_currency", 0),
                "is_limited_time": 1 if data.get("is_limited_time") in (True, "1", 1, "on") else 0,
                "open_until": data.get("open_until")
            })
            conn.commit()

    def update_pool_template(self, pool_id: int, data: Dict[str, Any]) -> None:
        """后台更新一个抽卡池的信息"""
        data["gacha_pool_id"] = pool_id
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE gacha_pools SET
                    name = :name,
                    description = :description,
                    cost_coins = :cost_coins,
                    cost_premium_currency = :cost_premium_currency,
                    is_limited_time = :is_limited_time,
                    open_until = :open_until
                WHERE gacha_pool_id = :gacha_pool_id
            """, {
                "gacha_pool_id": pool_id,
                "name": data.get("name"),
                "description": data.get("description"),
                "cost_coins": data.get("cost_coins", 0),
                "cost_premium_currency": data.get("cost_premium_currency", 0),
                "is_limited_time": 1 if data.get("is_limited_time") in (True, "1", 1, "on") else 0,
                "open_until": data.get("open_until")
            })
            conn.commit()

    def delete_pool_template(self, pool_id: int) -> None:
        """后台删除一个抽卡池（其下的物品也会被级联删除）"""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM gacha_pools WHERE gacha_pool_id = ?", (pool_id,))
            conn.commit()

    def copy_pool_template(self, pool_id: int) -> int:
        """复制一个抽卡池及其所有物品，返回新的pool_id"""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            
            # 获取原卡池信息
            cursor.execute("SELECT * FROM gacha_pools WHERE gacha_pool_id = ?", (pool_id,))
            original_pool = cursor.fetchone()
            if not original_pool:
                raise ValueError(f"Pool with ID {pool_id} not found")
            
            # 创建新卡池，名称加上"(副本)"
            cursor.execute("""
                INSERT INTO gacha_pools (name, description, cost_coins, cost_premium_currency, is_limited_time, open_until)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                f"{original_pool['name']} (副本)",
                original_pool['description'],
                original_pool['cost_coins'],
                original_pool['cost_premium_currency'],
                original_pool['is_limited_time'] if 'is_limited_time' in original_pool.keys() else 0,
                original_pool['open_until'] if 'open_until' in original_pool.keys() else None
            ))
            
            # 获取新卡池ID
            new_pool_id = cursor.lastrowid
            
            # 复制所有物品
            cursor.execute("SELECT * FROM gacha_pool_items WHERE gacha_pool_id = ?", (pool_id,))
            items = cursor.fetchall()
            
            for item in items:
                cursor.execute("""
                    INSERT INTO gacha_pool_items (gacha_pool_id, item_type, item_id, quantity, weight)
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    new_pool_id,
                    item['item_type'],
                    item['item_id'],
                    item['quantity'],
                    item['weight']
                ))
            
            conn.commit()
            return new_pool_id

    # Pool Item CRUD
    def add_item_to_pool(self, pool_id: int, data: Dict[str, Any]) -> None:
        """后台向抽卡池添加一个物品"""
        item_full_id = data.get("item_full_id", "").split("-")
        if len(item_full_id) != 2:
            return
        item_type, item_id = item_full_id

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO gacha_pool_items (gacha_pool_id, item_type, item_id, quantity, weight)
                VALUES (?, ?, ?, ?, ?)
            """, (
                pool_id,
                item_type,
                item_id,
                data.get("quantity", 1),
                data.get("weight", 10)
            ))
            conn.commit()

    def update_pool_item(self, item_pool_id: int, data: Dict[str, Any], *, conn=None) -> None:
        """后台更新一个抽卡池物品的信息，支持部分更新"""
        if not data:
            return

        updates = []
        params = []

        # 处理 item_full_id
        if "item_full_id" in data and data["item_full_id"]:
            item_full_id = data["item_full_id"].split("-")
            if len(item_full_id) == 2:
                item_type, item_id = item_full_id
                updates.append("item_type = ?")
                updates.append("item_id = ?")
                params.extend([item_type, item_id])

        # 处理 quantity
        if "quantity" in data:
            updates.append("quantity = ?")
            params.append(data["quantity"])

        # 处理 weight
        if "weight" in data:
            updates.append("weight = ?")
            params.append(data["weight"])

        # 如果没有任何需要更新的字段，则直接返回
        if not updates:
            return

        params.append(item_pool_id)

        set_clause = ", ".join(updates)
        query = f"UPDATE gacha_pool_items SET {set_clause} WHERE gacha_pool_item_id = ?"

        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            current = cursor.execute(
                "SELECT item_type, item_id, weight FROM gacha_pool_items WHERE gacha_pool_item_id = ?",
                (int(item_pool_id),),
            ).fetchone()
            old_identity = (
                (str(current["item_type"]), int(current["item_id"]))
                if current else None
            )
            new_identity = old_identity
            if "item_full_id" in data and data["item_full_id"]:
                parts = str(data["item_full_id"]).split("-", 1)
                if len(parts) == 2:
                    try:
                        new_identity = (parts[0], int(parts[1]))
                    except ValueError:
                        pass
            new_weight = data.get("weight", current["weight"] if current else None)
            cursor.execute(query, tuple(params))
            invalidation_reason = None
            if old_identity and new_identity and old_identity != new_identity:
                invalidation_reason = "所选奖品条目的物品身份已修改"
            else:
                try:
                    if new_weight is not None and float(new_weight) <= 0:
                        invalidation_reason = "所选奖品权重已不再大于0"
                except (TypeError, ValueError):
                    pass
            if invalidation_reason:
                rows = cursor.execute(
                    "SELECT user_id, gacha_pool_id FROM user_gacha_up WHERE up_pool_item_id = ?",
                    (int(item_pool_id),),
                ).fetchall()
                for row in rows:
                    cursor.execute(
                        """
                        INSERT INTO user_gacha_up_invalidations (user_id, gacha_pool_id, reason)
                        VALUES (?, ?, ?)
                        ON CONFLICT(user_id, gacha_pool_id) DO UPDATE SET
                            reason = excluded.reason,
                            created_at = CURRENT_TIMESTAMP
                        """,
                        (row["user_id"], row["gacha_pool_id"], invalidation_reason),
                    )
                cursor.execute(
                    "DELETE FROM user_gacha_up WHERE up_pool_item_id = ?",
                    (int(item_pool_id),),
                )

    def delete_pool_item(self, item_pool_id: int) -> None:
        """后台删除一个抽卡池物品"""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            rows = cursor.execute(
                "SELECT user_id, gacha_pool_id FROM user_gacha_up WHERE up_pool_item_id = ?",
                (int(item_pool_id),),
            ).fetchall()
            for row in rows:
                cursor.execute(
                    """
                    INSERT INTO user_gacha_up_invalidations (user_id, gacha_pool_id, reason)
                    VALUES (?, ?, '所选奖品条目已删除')
                    ON CONFLICT(user_id, gacha_pool_id) DO UPDATE SET
                        reason = excluded.reason,
                        created_at = CURRENT_TIMESTAMP
                    """,
                    (row["user_id"], row["gacha_pool_id"]),
                )
            cursor.execute("DELETE FROM gacha_pool_items WHERE gacha_pool_item_id = ?", (item_pool_id,))
            conn.commit()

    # --- Pity System Methods ---
    def get_user_pity(self, user_id: str, pool_id: int, *, conn=None) -> Optional[UserGachaPity]:
        with (nullcontext(conn) if conn is not None else self._get_connection()) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM user_gacha_pity WHERE user_id = ? AND gacha_pool_id = ?",
                (user_id, pool_id)
            )
            row = cursor.fetchone()
            if not row:
                return None
            return UserGachaPity(user_id=row["user_id"], gacha_pool_id=row["gacha_pool_id"], current_pity=row["current_pity"])

    def set_user_pity(self, user_id: str, pool_id: int, current_pity: int, *, conn=None) -> None:
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT OR REPLACE INTO user_gacha_pity (user_id, gacha_pool_id, current_pity) VALUES (?, ?, ?)",
                (user_id, pool_id, current_pity)
            )

    # --- Personal UP Methods ---
    def get_user_up(self, user_id: str, pool_id: int) -> Optional[UserGachaUp]:
        with self._get_connection() as conn:
            row = conn.execute(
                """
                SELECT user_id, gacha_pool_id, up_pool_item_id, updated_at
                FROM user_gacha_up
                WHERE user_id = ? AND gacha_pool_id = ?
                """,
                (str(user_id), int(pool_id)),
            ).fetchone()
            if not row:
                return None
            return UserGachaUp(
                user_id=row["user_id"],
                gacha_pool_id=row["gacha_pool_id"],
                up_pool_item_id=row["up_pool_item_id"],
                updated_at=row["updated_at"],
            )

    def get_user_up_choices(self, user_id: str) -> List[UserGachaUp]:
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT user_id, gacha_pool_id, up_pool_item_id, updated_at
                FROM user_gacha_up
                WHERE user_id = ?
                ORDER BY gacha_pool_id
                """,
                (str(user_id),),
            ).fetchall()
            return [
                UserGachaUp(
                    user_id=row["user_id"],
                    gacha_pool_id=row["gacha_pool_id"],
                    up_pool_item_id=row["up_pool_item_id"],
                    updated_at=row["updated_at"],
                )
                for row in rows
            ]

    def get_all_user_up_choices(self) -> List[UserGachaUp]:
        with self._get_connection() as conn:
            rows = conn.execute(
                """
                SELECT user_id, gacha_pool_id, up_pool_item_id, updated_at
                FROM user_gacha_up
                ORDER BY user_id, gacha_pool_id
                """
            ).fetchall()
            return [
                UserGachaUp(
                    user_id=row["user_id"],
                    gacha_pool_id=row["gacha_pool_id"],
                    up_pool_item_id=row["up_pool_item_id"],
                    updated_at=row["updated_at"],
                )
                for row in rows
            ]

    def set_user_up(self, user_id: str, pool_id: int, item_pool_id: int) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO user_gacha_up (user_id, gacha_pool_id, up_pool_item_id, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id, gacha_pool_id) DO UPDATE SET
                    up_pool_item_id = excluded.up_pool_item_id,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (str(user_id), int(pool_id), int(item_pool_id)),
            )
            conn.execute(
                "DELETE FROM user_gacha_up_invalidations WHERE user_id = ? AND gacha_pool_id = ?",
                (str(user_id), int(pool_id)),
            )
            conn.commit()

    def delete_user_up(self, user_id: str, pool_id: int) -> None:
        with self._get_connection() as conn:
            conn.execute(
                "DELETE FROM user_gacha_up WHERE user_id = ? AND gacha_pool_id = ?",
                (str(user_id), int(pool_id)),
            )
            conn.commit()

    def invalidate_user_up(self, user_id: str, pool_id: int, reason: str) -> None:
        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO user_gacha_up_invalidations (user_id, gacha_pool_id, reason)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, gacha_pool_id) DO UPDATE SET
                    reason = excluded.reason,
                    created_at = CURRENT_TIMESTAMP
                """,
                (str(user_id), int(pool_id), str(reason)),
            )
            conn.execute(
                "DELETE FROM user_gacha_up WHERE user_id = ? AND gacha_pool_id = ?",
                (str(user_id), int(pool_id)),
            )
            conn.commit()

    def invalidate_user_ups_by_item(self, item_pool_id: int, reason: str) -> None:
        with self._get_connection() as conn:
            rows = conn.execute(
                "SELECT user_id, gacha_pool_id FROM user_gacha_up WHERE up_pool_item_id = ?",
                (int(item_pool_id),),
            ).fetchall()
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO user_gacha_up_invalidations (user_id, gacha_pool_id, reason)
                    VALUES (?, ?, ?)
                    ON CONFLICT(user_id, gacha_pool_id) DO UPDATE SET
                        reason = excluded.reason,
                        created_at = CURRENT_TIMESTAMP
                    """,
                    (row["user_id"], row["gacha_pool_id"], str(reason)),
                )
            conn.execute(
                "DELETE FROM user_gacha_up WHERE up_pool_item_id = ?",
                (int(item_pool_id),),
            )
            conn.commit()

    def take_user_up_invalidation(self, user_id: str, pool_id: int) -> Optional[str]:
        with self._get_connection() as conn:
            row = conn.execute(
                """
                SELECT reason FROM user_gacha_up_invalidations
                WHERE user_id = ? AND gacha_pool_id = ?
                """,
                (str(user_id), int(pool_id)),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                "DELETE FROM user_gacha_up_invalidations WHERE user_id = ? AND gacha_pool_id = ?",
                (str(user_id), int(pool_id)),
            )
            conn.commit()
            return str(row["reason"])

    def clear_user_up_invalidation(self, user_id: str, pool_id: int) -> None:
        with self._get_connection() as conn:
            conn.execute(
                "DELETE FROM user_gacha_up_invalidations WHERE user_id = ? AND gacha_pool_id = ?",
                (str(user_id), int(pool_id)),
            )
            conn.commit()
