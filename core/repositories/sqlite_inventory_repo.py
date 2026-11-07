import sqlite3
import threading
from typing import Optional, List, Dict, Any, Set
from datetime import datetime
import json
from uuid import uuid4

from astrbot.api import logger
# 导入抽象基类和领域模型
from .abstract_repository import AbstractInventoryRepository
from ..domain.models import UserFishInventoryItem, UserAquariumItem, UserRodInstance, UserAccessoryInstance, FishingZone, AquariumUpgrade, UserShowcaseItem
from ..database.connection_manager import DatabaseConnectionManager
from ..utils import calculate_fish_unit_value, get_today


class InsufficientFishQuantityError(Exception):
    """鱼类数量不足异常"""
    pass


class SqliteInventoryRepository(AbstractInventoryRepository):
    """用户库存仓储的SQLite实现"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._connection_manager = DatabaseConnectionManager(db_path)
        self.daily_activity_enabled = False

    def _get_connection(self) -> sqlite3.Connection:
        """获取一个线程安全的数据库连接。"""
        return self._connection_manager.get_connection()

    # --- 私有映射辅助方法 ---
    def _row_to_fish_item(self, row: sqlite3.Row) -> Optional[UserFishInventoryItem]:
        if not row:
            return None
        return UserFishInventoryItem(
            user_id=row['user_id'],
            fish_id=row['fish_id'],
            quality_level=row['quality_level'],
            quantity=row['quantity'],
            unit_value=int(row['unit_value'] or 0) if 'unit_value' in row.keys() else 0,
        )

    def _row_to_aquarium_item(self, row: sqlite3.Row) -> Optional[UserAquariumItem]:
        if not row:
            return None
        return UserAquariumItem(
            user_id=row['user_id'],
            fish_id=row['fish_id'],
            quality_level=row['quality_level'],
            quantity=row['quantity'],
            added_at=row['added_at'],
            unit_value=int(row['unit_value'] or 0) if 'unit_value' in row.keys() else 0,
        )

    @staticmethod
    def _default_fish_unit_value(cursor: sqlite3.Cursor, fish_id: int, quality_level: int) -> int:
        cursor.execute("SELECT base_value FROM fish WHERE fish_id = ?", (fish_id,))
        row = cursor.fetchone()
        if not row:
            return 0
        return calculate_fish_unit_value(int(row[0]), quality_level, 0.0)

    def _row_to_aquarium_upgrade(self, row: sqlite3.Row) -> Optional[AquariumUpgrade]:
        return None if not row else AquariumUpgrade(**row)

    def _row_to_showcase_item(self, row: sqlite3.Row) -> Optional[UserShowcaseItem]:
        if not row:
            return None
        return UserShowcaseItem(
            id=row['id'],
            user_id=row['user_id'],
            item_type=row['item_type'],
            instance_id=row['instance_id'],
            slot_index=row['slot_index'],
            added_at=row['added_at'],
            locked_before=bool(row['locked_before']) if 'locked_before' in row.keys() else False,
            theme=(
                row['slot_theme']
                if 'slot_theme' in row.keys()
                else row['theme'] if 'theme' in row.keys() else 'ocean'
            ),
        )

    def _row_to_rod_instance(self, row: sqlite3.Row) -> Optional[UserRodInstance]:
        if not row:
            return None
        # 手动映射字段，确保字段名匹配
        return UserRodInstance(
            rod_instance_id=row['rod_instance_id'],
            user_id=row['user_id'],
            rod_id=row['rod_id'],
            is_equipped=bool(row['is_equipped']),
            obtained_at=row['obtained_at'],
            refine_level=row['refine_level'] if 'refine_level' in row.keys() else 1,
            current_durability=row['current_durability'] if 'current_durability' in row.keys() else None,
            is_locked=bool(row['is_locked']) if 'is_locked' in row.keys() else False,
            is_in_showcase=bool(row['is_in_showcase']) if 'is_in_showcase' in row.keys() else False
        )

    def _row_to_accessory_instance(self, row: sqlite3.Row) -> Optional[UserAccessoryInstance]:
        if not row:
            return None
        # 手动映射字段，确保字段名匹配
        return UserAccessoryInstance(
            accessory_instance_id=row['accessory_instance_id'],
            user_id=row['user_id'],
            accessory_id=row['accessory_id'],
            is_equipped=bool(row['is_equipped']),
            obtained_at=row['obtained_at'],
            refine_level=row['refine_level'] if 'refine_level' in row.keys() else 1,
            is_locked=bool(row['is_locked']) if 'is_locked' in row.keys() else False,
            is_in_showcase=bool(row['is_in_showcase']) if 'is_in_showcase' in row.keys() else False
        )

    # --- Fish Inventory Methods ---
    def get_fish_inventory(self, user_id: str) -> List[UserFishInventoryItem]:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT user_id, fish_id, quality_level, unit_value, quantity
                FROM user_fish_inventory
                WHERE user_id = ? AND quantity > 0
                ORDER BY fish_id, quality_level, unit_value
            """, (user_id,))
            return [self._row_to_fish_item(row) for row in cursor.fetchall()]

    def get_fish_inventory_value(self, user_id: str, rarity: Optional[int] = None) -> int:
        query = """
            SELECT SUM(ufi.unit_value * ufi.quantity)
            FROM user_fish_inventory ufi
            JOIN fish f ON ufi.fish_id = f.fish_id
            WHERE ufi.user_id = ?
        """
        params = [user_id]
        if rarity is not None:
            query += " AND f.rarity = ?"
            params.append(rarity)

        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            result = cursor.fetchone()
            return result[0] if result and result[0] is not None else 0

    def add_fish_to_inventory(
        self,
        user_id: str,
        fish_id: int,
        quantity: int = 1,
        quality_level: int = 0,
        unit_value: Optional[int] = None,
    ) -> None:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            if quantity <= 0:
                return
            if unit_value is None:
                unit_value = self._default_fish_unit_value(cursor, fish_id, quality_level)
            cursor.execute("""
                INSERT INTO user_fish_inventory (user_id, fish_id, quality_level, unit_value, quantity)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id, fish_id, quality_level, unit_value)
                DO UPDATE SET quantity = quantity + excluded.quantity
            """, (user_id, fish_id, quality_level, int(unit_value), quantity))
            conn.commit()

    def clear_fish_inventory(self, user_id: str, rarity: Optional[int] = None) -> None:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            if rarity is None:
                cursor.execute("DELETE FROM user_fish_inventory WHERE user_id = ?", (user_id,))
            else:
                cursor.execute("""
                    DELETE FROM user_fish_inventory 
                    WHERE user_id = ? AND fish_id IN (
                        SELECT fish_id FROM fish WHERE rarity = ?
                    )
                """, (user_id, rarity))
            conn.commit()

    def settle_fish_sale(self, user_id, records, coins, premium, rod_ids=(), accessory_ids=()):
        """扣除选中的库存并发放收益，任一步失败时一起回滚。"""
        with self._connection_manager.get_connection() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                for record in records:
                    args = (record["quantity"], user_id, record["fish_id"],
                            record["quality_level"], record["unit_value"], record["quantity"])
                    changed = conn.execute("""UPDATE user_fish_inventory SET quantity=quantity-?
                        WHERE user_id=? AND fish_id=? AND quality_level=? AND unit_value=? AND quantity>=?""", args).rowcount
                    if changed != 1:
                        raise InsufficientFishQuantityError("鱼塘库存已变化，请重试")
                conn.execute("DELETE FROM user_fish_inventory WHERE user_id=? AND quantity=0", (user_id,))
                for table, column, ids in (("user_rods", "rod_instance_id", rod_ids),
                                           ("user_accessories", "accessory_instance_id", accessory_ids)):
                    for instance_id in ids:
                        changed = conn.execute(
                            f"DELETE FROM {table} WHERE user_id=? AND {column}=? AND is_locked=0 AND is_equipped=0 AND COALESCE(is_in_showcase,0)=0",
                            (user_id, instance_id)).rowcount
                        if changed != 1:
                            raise ValueError("装备状态已变化，请重试")
                changed = conn.execute("""UPDATE users SET coins=COALESCE(coins,0)+?,
                    total_coins_earned=COALESCE(total_coins_earned,0)+?,
                    premium_currency=COALESCE(premium_currency,0)+? WHERE user_id=?""",
                    (coins, coins, premium, user_id)).rowcount
                if changed != 1:
                    raise ValueError("找不到玩家资料")
                fish_sold = sum(int(record["quantity"]) for record in records)
                if fish_sold > 0:
                    conn.execute("""INSERT INTO achievement_counters(user_id, metric, value)
                        VALUES (?, 'fish_sold', ?)
                        ON CONFLICT(user_id, metric) DO UPDATE SET value=value+excluded.value""",
                        (user_id, fish_sold))
                    if self.daily_activity_enabled:
                        from ..services.daily_activity_service import record_event
                        record_event(conn, user_id, get_today().isoformat(),
                                     "fish_sold", uuid4().hex, fish_sold)
                conn.commit()
            except Exception:
                conn.rollback()
                raise


    def sell_fish_keep_one(self, user_id: str) -> int:
        """
        执行“保留一条”的卖出数据库操作。
        返回卖出的总价值。
        注意：此操作应在一个事务中完成，以保证数据一致性。
        """
        sold_value = 0
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("BEGIN TRANSACTION")
            try:
                # 每个鱼种/品质总共保留一条，按单价最低的批次保留，其他批次全部出售。
                cursor.execute("""
                    SELECT ufi.rowid, ufi.fish_id, ufi.quantity, ufi.quality_level, ufi.unit_value
                    FROM user_fish_inventory ufi
                    WHERE ufi.user_id = ? AND ufi.quantity > 0
                    ORDER BY ufi.fish_id, ufi.quality_level, ufi.unit_value, ufi.rowid
                """, (user_id,))

                items_to_sell = cursor.fetchall()

                if not items_to_sell:
                    conn.rollback()
                    return 0

                kept_groups = set()
                for item in items_to_sell:
                    group = (item["fish_id"], item["quality_level"])
                    keep_qty = 1 if group not in kept_groups else 0
                    kept_groups.add(group)
                    sell_qty = max(0, item["quantity"] - keep_qty)
                    sold_value += sell_qty * item["unit_value"]
                    if keep_qty:
                        cursor.execute(
                            "UPDATE user_fish_inventory SET quantity = 1 WHERE rowid = ?",
                            (item["rowid"],),
                        )
                    else:
                        cursor.execute(
                            "DELETE FROM user_fish_inventory WHERE rowid = ?",
                            (item["rowid"],),
                        )

                conn.commit()
            except sqlite3.Error:
                conn.rollback()
                raise # 向上抛出异常，让服务层处理
        return sold_value

    def get_user_equipped_rod(self, user_id: str) -> Optional[UserRodInstance]:
        """获取用户当前装备的钓竿实例"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM user_rods
                WHERE user_id = ? AND is_equipped = 1
            """, (user_id,))
            row = cursor.fetchone()
            return self._row_to_rod_instance(row) if row else None

    def get_user_rod_instance_by_id(self, user_id: str, rod_instance_id: int) -> Optional[UserRodInstance]:
        """根据用户ID和钓竿实例ID获取特定的钓竿实例"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM user_rods
                WHERE user_id = ? AND rod_instance_id = ?
            """, (user_id, rod_instance_id))
            row = cursor.fetchone()
            return self._row_to_rod_instance(row) if row else None

    def clear_user_rod_instances(self, user_id: str) -> None:
        """清空用户的所有未装备、未在展示柜且小于5星的钓竿实例"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                DELETE FROM user_rods
                WHERE user_id = ? AND is_equipped = 0 AND is_in_showcase = 0 AND rod_id IN (
                    SELECT rod_id FROM rods WHERE rarity < 5
                )
            """, (user_id,))
            conn.commit()

    def clear_user_accessory_instances(self, user_id: str) -> None:
        """清空用户的所有未装备、未在展示柜且小于5星的配件实例"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                DELETE FROM user_accessories
                WHERE user_id = ? AND is_equipped = 0 AND is_in_showcase = 0 AND accessory_id IN (
                    SELECT accessory_id FROM accessories WHERE rarity < 5
                )
            """, (user_id,))
            conn.commit()

    # --- Showcase Inventory Methods ---
    def get_user_showcase(self, user_id: str) -> List[UserShowcaseItem]:
        """获取用户的展示柜列表"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT showcase.*, COALESCE(settings.theme, 'ocean') AS slot_theme
                FROM user_showcase AS showcase
                LEFT JOIN user_showcase_slot_settings AS settings
                  ON settings.user_id = showcase.user_id
                 AND settings.slot_index = showcase.slot_index
                WHERE showcase.user_id = ?
                ORDER BY showcase.slot_index ASC
                """,
                (user_id,),
            )
            return [self._row_to_showcase_item(row) for row in cursor.fetchall()]

    def get_showcase_slot_themes(self, user_id: str) -> Dict[int, str]:
        """获取用户已保存的展示位置主题；未保存的位置由服务层使用默认主题。"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT slot_index, theme
                FROM user_showcase_slot_settings
                WHERE user_id = ?
                """,
                (user_id,),
            )
            return {int(row["slot_index"]): row["theme"] for row in cursor.fetchall()}

    def add_to_showcase(self, user_id: str, item_type: str, instance_id: int, slot_index: int) -> bool:
        """原子地将物品放入展示柜，并记录放入前的锁定状态。"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            if item_type == 'rod':
                cursor.execute(
                    "SELECT is_locked FROM user_rods WHERE rod_instance_id = ? AND user_id = ?",
                    (instance_id, user_id),
                )
            elif item_type == 'accessory':
                cursor.execute(
                    "SELECT is_locked FROM user_accessories WHERE accessory_instance_id = ? AND user_id = ?",
                    (instance_id, user_id),
                )
            else:
                return False

            instance_row = cursor.fetchone()
            if not instance_row:
                return False

            try:
                cursor.execute(
                    """
                    INSERT INTO user_showcase
                        (user_id, item_type, instance_id, slot_index, locked_before)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (user_id, item_type, instance_id, slot_index, int(bool(instance_row['is_locked']))),
                )
                if item_type == 'rod':
                    cursor.execute(
                        """
                        UPDATE user_rods
                        SET is_in_showcase = 1, is_equipped = 0, is_locked = 1
                        WHERE rod_instance_id = ? AND user_id = ?
                        """,
                        (instance_id, user_id),
                    )
                else:
                    cursor.execute(
                        """
                        UPDATE user_accessories
                        SET is_in_showcase = 1, is_equipped = 0, is_locked = 1
                        WHERE accessory_instance_id = ? AND user_id = ?
                        """,
                        (instance_id, user_id),
                    )
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                conn.rollback()
                return False

    def remove_from_showcase(self, user_id: str, item_type: str, instance_id: int) -> bool:
        """原子地从展示柜取出物品，并恢复放入前的锁定状态。"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT locked_before FROM user_showcase
                WHERE user_id = ? AND item_type = ? AND instance_id = ?
                """,
                (user_id, item_type, instance_id),
            )
            showcase_row = cursor.fetchone()
            if not showcase_row:
                return False

            cursor.execute(
                """
                DELETE FROM user_showcase
                WHERE user_id = ? AND item_type = ? AND instance_id = ?
                """,
                (user_id, item_type, instance_id),
            )
            locked_before = int(bool(showcase_row['locked_before']))
            if item_type == 'rod':
                cursor.execute(
                    """
                    UPDATE user_rods
                    SET is_in_showcase = 0, is_locked = ?
                    WHERE rod_instance_id = ? AND user_id = ?
                    """,
                    (locked_before, instance_id, user_id),
                )
            elif item_type == 'accessory':
                cursor.execute(
                    """
                    UPDATE user_accessories
                    SET is_in_showcase = 0, is_locked = ?
                    WHERE accessory_instance_id = ? AND user_id = ?
                    """,
                    (locked_before, instance_id, user_id),
                )
            else:
                conn.rollback()
                return False
            conn.commit()
            return True

    def set_showcase_theme(self, user_id: str, slot_index: int, theme: str) -> bool:
        """更新指定展示位置的主题，位置为空时也允许保存。"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO user_showcase_slot_settings (user_id, slot_index, theme)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, slot_index) DO UPDATE SET theme = excluded.theme
                """,
                (user_id, slot_index, theme),
            )
            conn.commit()
            return True

    def get_user_accessory_instance_by_id(self, user_id: str, accessory_instance_id: int) -> Optional[UserAccessoryInstance]:
        """根据用户ID和配件实例ID获取特定的配件实例"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM user_accessories
                WHERE user_id = ? AND accessory_instance_id = ?
            """, (user_id, accessory_instance_id))
            row = cursor.fetchone()
            return self._row_to_accessory_instance(row) if row else None

    def get_user_equipped_accessory(self, user_id: str) -> Optional[UserAccessoryInstance]:
        """获取用户当前装备的配件实例"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM user_accessories
                WHERE user_id = ? AND is_equipped = 1
            """, (user_id,))
            row = cursor.fetchone()
            return self._row_to_accessory_instance(row) if row else None

    def set_equipment_status(self, user_id: str, rod_instance_id: Optional[int] = None, accessory_instance_id: Optional[int] = None) -> None:
        """
        设置用户的装备状态。
        """
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            # 重置所有装备状态
            cursor.execute("""
                UPDATE user_rods SET is_equipped = 0 WHERE user_id = ?
            """, (user_id,))
            cursor.execute("""
                UPDATE user_accessories SET is_equipped = 0 WHERE user_id = ?
            """, (user_id,))

            # 设置新的装备状态
            if rod_instance_id is not None:
                cursor.execute("""
                    UPDATE user_rods SET is_equipped = 1
                    WHERE rod_instance_id = ? AND user_id = ? AND is_in_showcase = 0
                """, (rod_instance_id, user_id))
            if accessory_instance_id is not None:
                cursor.execute("""
                    UPDATE user_accessories SET is_equipped = 1
                    WHERE accessory_instance_id = ? AND user_id = ? AND is_in_showcase = 0
                """, (accessory_instance_id, user_id))

            conn.commit()


    def get_user_disposable_baits(self, user_id: str) -> List[int]:
        """
        获取用户的可用诱饵列表。
        返回一个包含诱饵ID的列表。
        """
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT bait_id FROM user_bait_inventory
                WHERE user_id = ? AND quantity > 0
            """, (user_id,))
            return [row["bait_id"] for row in cursor.fetchall()]

    def get_user_titles(self, user_id: str) -> List[int]:
        """
        获取用户拥有的称号列表。
        返回一个包含称号ID的列表。
        """
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT title_id FROM user_titles
                WHERE user_id = ?
            """, (user_id,))
            return [row["title_id"] for row in cursor.fetchall()]

    def get_random_bait(self, user_id: str) -> Optional[int]:
        """
        从用户的诱饵库存中随机获取一个可用的诱饵ID。
        如果没有可用诱饵，则返回None。
        """
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT bait_id FROM user_bait_inventory
                WHERE user_id = ? AND quantity > 0
                ORDER BY RANDOM() LIMIT 1
            """, (user_id,))
            row = cursor.fetchone()
            return row["bait_id"] if row else None

    # --- Bait Inventory Methods ---
    def get_user_bait_inventory(self, user_id: str) -> Dict[int, int]:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT bait_id, quantity FROM user_bait_inventory WHERE user_id = ?", (user_id,))
            return {row["bait_id"]: row["quantity"] for row in cursor.fetchall()}

    def update_bait_quantity(self, user_id: str, bait_id: int, delta: int) -> None:
        """更新用户诱饵库存中特定诱饵的数量（可增可减），并确保数量不小于0。"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO user_bait_inventory (user_id, bait_id, quantity)
                VALUES (?, ?, MAX(0, ?))
                ON CONFLICT(user_id, bait_id) DO UPDATE SET quantity = MAX(0, quantity + ?)
            """, (user_id, bait_id, delta, delta))
            # 删除数量为0的行，保持数据整洁
            cursor.execute("DELETE FROM user_bait_inventory WHERE user_id = ? AND quantity <= 0", (user_id,))
            conn.commit()

    # --- Item Inventory Methods ---
    def get_user_item_inventory(self, user_id: str) -> Dict[int, int]:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT item_id, quantity FROM user_items WHERE user_id = ?", (user_id,))
            return {row["item_id"]: row["quantity"] for row in cursor.fetchall()}

    def add_item_to_user(self, user_id: str, item_id: int, quantity: int) -> None:
        """为用户添加指定数量的道具。"""
        self.update_item_quantity(user_id, item_id, quantity)

    def decrease_item_quantity(self, user_id: str, item_id: int, quantity: int) -> None:
        """减少用户道具库存中特定道具的数量。"""
        self.update_item_quantity(user_id, item_id, -quantity)

    def update_item_quantity(self, user_id: str, item_id: int, delta: int) -> None:
        """更新用户道具库存中特定道具的数量（可增可减），并确保数量不小于0。"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO user_items (user_id, item_id, quantity)
                VALUES (?, ?, MAX(0, ?))
                ON CONFLICT(user_id, item_id) DO UPDATE SET quantity = MAX(0, quantity + ?)
                """,
                (user_id, item_id, delta, delta),
            )
            cursor.execute("DELETE FROM user_items WHERE user_id = ? AND quantity <= 0", (user_id,))
            conn.commit()


    # --- Rod Inventory Methods ---
    def get_user_rod_instances(self, user_id: str) -> List[UserRodInstance]:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM user_rods WHERE user_id = ?", (user_id,))
            return [self._row_to_rod_instance(row) for row in cursor.fetchall()]

    def  add_rod_instance(self, user_id: str, rod_id: int, durability: Optional[int], refine_level:int = 1) -> UserRodInstance:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            now = datetime.now()
            cursor.execute("""
                INSERT INTO user_rods (user_id, rod_id, current_durability, obtained_at, refine_level, is_equipped, is_locked)
                VALUES (?, ?, ?, ?, ?, 0, 0)
            """, (user_id, rod_id, durability, now, refine_level))
            instance_id = cursor.lastrowid
            conn.commit()
            return UserRodInstance(
                rod_instance_id=instance_id, user_id=user_id, rod_id=rod_id,
                is_equipped=False, obtained_at=now, current_durability=durability, refine_level=refine_level, is_locked=False
            )

    def delete_rod_instance(self, rod_instance_id: int) -> None:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM user_showcase WHERE item_type = 'rod' AND instance_id = ?",
                (rod_instance_id,),
            )
            cursor.execute("DELETE FROM user_rods WHERE rod_instance_id = ?", (rod_instance_id,))
            conn.commit()

    # --- Accessory Inventory Methods ---
    def get_user_accessory_instances(self, user_id: str) -> List[UserAccessoryInstance]:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM user_accessories WHERE user_id = ?", (user_id,))
            return [self._row_to_accessory_instance(row) for row in cursor.fetchall()]

    def add_accessory_instance(self, user_id: str, accessory_id: int, refine_level: int = 1) -> UserAccessoryInstance:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            now = datetime.now()
            cursor.execute("""
                INSERT INTO user_accessories (user_id, accessory_id, obtained_at, refine_level, is_equipped, is_locked)
                VALUES (?, ?, ?, ?, 0, 0)
            """, (user_id, accessory_id, now, refine_level))
            instance_id = cursor.lastrowid
            conn.commit()
            return UserAccessoryInstance(
                accessory_instance_id=instance_id, user_id=user_id, accessory_id=accessory_id,
                is_equipped=False, obtained_at=now, refine_level=refine_level, is_locked=False
            )

    def delete_accessory_instance(self, accessory_instance_id: int) -> None:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM user_showcase WHERE item_type = 'accessory' AND instance_id = ?",
                (accessory_instance_id,),
            )
            cursor.execute("DELETE FROM user_accessories WHERE accessory_instance_id = ?", (accessory_instance_id,))
            conn.commit()
            
    def update_fish_quantity(
        self,
        user_id: str,
        fish_id: int,
        delta: int,
        quality_level: int = 0,
        unit_value: Optional[int] = None,
    ) -> None:
        """更新鱼塘数量；未指定单价时按单价升序从多个批次扣除。"""
        if delta == 0:
            return
        if delta > 0:
            self.add_fish_to_inventory(user_id, fish_id, delta, quality_level, unit_value)
            return

        remaining = -delta
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            if unit_value is not None:
                cursor.execute("""
                    UPDATE user_fish_inventory
                    SET quantity = MAX(0, quantity - ?)
                    WHERE user_id = ? AND fish_id = ? AND quality_level = ? AND unit_value = ?
                """, (remaining, user_id, fish_id, quality_level, int(unit_value)))
            else:
                cursor.execute("""
                    SELECT rowid, quantity
                    FROM user_fish_inventory
                    WHERE user_id = ? AND fish_id = ? AND quality_level = ? AND quantity > 0
                    ORDER BY unit_value, rowid
                """, (user_id, fish_id, quality_level))
                for row in cursor.fetchall():
                    if remaining <= 0:
                        break
                    deduct = min(remaining, row["quantity"])
                    cursor.execute(
                        "UPDATE user_fish_inventory SET quantity = quantity - ? WHERE rowid = ?",
                        (deduct, row["rowid"]),
                    )
                    remaining -= deduct

            cursor.execute("DELETE FROM user_fish_inventory WHERE user_id = ? AND quantity <= 0", (user_id,))
            conn.commit()

    def get_zone_by_id(self, zone_id: int) -> FishingZone:
        """根据ID获取钓鱼区域信息"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM fishing_zones WHERE id = ?", (zone_id,))
            row = cursor.fetchone()
            if row:
                row_dict = dict(row)
                if 'configs' in row_dict and isinstance(row_dict['configs'], str):
                    row_dict['configs'] = json.loads(row_dict['configs'])
                for key in ('available_from', 'available_until', 'rare_fish_quota_last_reset_at'):
                    val = row_dict.get(key)
                    if isinstance(val, str) and val.strip():  # 检查非空字符串
                        try:
                            # 解析时间并添加UTC+8时区信息，与get_now()保持一致
                            dt = datetime.fromisoformat(val)
                            if dt.tzinfo is None:
                                from datetime import timezone, timedelta
                                dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
                            row_dict[key] = dt
                        except Exception:
                            row_dict[key] = None
                    else:
                        # 空字符串或None都设为None
                        row_dict[key] = None
                zone = FishingZone(**row_dict)
                zone.specific_fish_ids = self.get_specific_fish_ids_for_zone(zone.id)
                return zone
            else:
                raise ValueError(f"钓鱼区域ID {zone_id} 不存在。")
    def update_fishing_zone(self, zone: FishingZone) -> None:
        """更新钓鱼区域信息（写新字段，同步回写旧字段）"""
        # 新字段兜底
        quota_per_cycle = zone.rare_fish_quota_per_cycle if zone.rare_fish_quota_per_cycle is not None else zone.daily_rare_fish_quota
        caught_this_cycle = zone.rare_fish_caught_this_cycle if zone.rare_fish_caught_this_cycle is not None else zone.rare_fish_caught_today
        last_reset_at_str = None
        if zone.rare_fish_quota_last_reset_at:
            if isinstance(zone.rare_fish_quota_last_reset_at, datetime):
                from ..utils import DATETIME_FORMAT
                last_reset_at_str = zone.rare_fish_quota_last_reset_at.strftime(DATETIME_FORMAT)
            else:
                last_reset_at_str = str(zone.rare_fish_quota_last_reset_at)

        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE fishing_zones
                SET name = ?,
                    description = ?,
                    daily_rare_fish_quota = ?,
                    rare_fish_caught_today = ?,
                    rare_fish_quota_per_cycle = ?,
                    rare_fish_caught_this_cycle = ?,
                    rare_fish_quota_last_reset_at = ?
                WHERE id = ?
            """, (
                zone.name,
                zone.description,
                quota_per_cycle,          # 同步旧字段
                caught_this_cycle,        # 同步旧字段
                quota_per_cycle,
                caught_this_cycle,
                last_reset_at_str,
                zone.id
            ))
            conn.commit()

    def get_all_zones(self) -> List[FishingZone]:
        """获取所有钓鱼区域信息"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM fishing_zones")
            
            zones = []
            for row in cursor.fetchall():
                row_dict = dict(row)
                if 'configs' in row_dict and isinstance(row_dict['configs'], str):
                    row_dict['configs'] = json.loads(row_dict['configs'])
                # 解析时间字段
                for key in ('available_from', 'available_until', 'rare_fish_quota_last_reset_at'):
                    val = row_dict.get(key)
                    if isinstance(val, str) and val.strip():  # 检查非空字符串
                        try:
                            # 解析时间并添加UTC+8时区信息，与get_now()保持一致
                            dt = datetime.fromisoformat(val)
                            if dt.tzinfo is None:
                                from datetime import timezone, timedelta
                                dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
                            row_dict[key] = dt
                        except Exception:
                            row_dict[key] = None
                    else:
                        # 空字符串或None都设为None
                        row_dict[key] = None
                zone = FishingZone(**row_dict)
                # 加载限定鱼
                zone.specific_fish_ids = self.get_specific_fish_ids_for_zone(zone.id)
                zones.append(zone)
            return zones

    def update_zone_configs(self, zone_id: int, configs: str) -> None:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE fishing_zones SET configs = ? WHERE id = ?",
                (configs, zone_id)
            )
            conn.commit()

    def create_zone(self, zone_data: Dict[str, Any]) -> FishingZone:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            try:
                # 兼容旧字段和新字段
                quota = zone_data.get('rare_fish_quota_per_cycle')
                if quota is None:
                    quota = zone_data.get('daily_rare_fish_quota', 0)
                cursor.execute("""
                    INSERT INTO fishing_zones (id, name, description, daily_rare_fish_quota, rare_fish_caught_today, rare_fish_quota_per_cycle, rare_fish_caught_this_cycle, configs, is_active, available_from, available_until, required_item_id, requires_pass, fishing_cost)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    zone_data['id'],
                    zone_data['name'],
                    zone_data['description'],
                    quota,  # 同步旧字段
                    0,      # rare_fish_caught_today
                    quota,  # 新字段
                    0,      # rare_fish_caught_this_cycle
                    json.dumps(zone_data.get('configs', {})),
                    zone_data.get('is_active', True),
                    zone_data.get('available_from'),
                    zone_data.get('available_until'),
                    zone_data.get('required_item_id'),
                    zone_data.get('requires_pass', False),
                    zone_data.get('fishing_cost', 10)
                ))
                conn.commit()
            except sqlite3.IntegrityError as e:
                if "UNIQUE constraint failed: fishing_zones.id" in str(e):
                    raise ValueError(f"钓鱼区域 ID {zone_data['id']} 已存在。")
                else:
                    raise
            
            return self.get_zone_by_id(zone_data['id'])

    def update_zone(self, zone_id: int, zone_data: Dict[str, Any]) -> None:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            # 兼容旧字段和新字段
            quota = zone_data.get('rare_fish_quota_per_cycle')
            if quota is None:
                quota = zone_data.get('daily_rare_fish_quota', 0)
            cursor.execute("""
                UPDATE fishing_zones
                SET name = ?, description = ?, daily_rare_fish_quota = ?, rare_fish_quota_per_cycle = ?, configs = ?, is_active = ?, available_from = ?, available_until = ?, required_item_id = ?, requires_pass = ?, fishing_cost = ?
                WHERE id = ?
            """, (
                zone_data['name'],
                zone_data['description'],
                quota,  # 同步旧字段
                quota,  # 新字段
                json.dumps(zone_data.get('configs', {})),
                zone_data.get('is_active', True),
                zone_data.get('available_from'),
                zone_data.get('available_until'),
                zone_data.get('required_item_id'),
                zone_data.get('requires_pass', False),
                zone_data.get('fishing_cost', 10),
                zone_id
            ))
            conn.commit()

    def delete_zone(self, zone_id: int) -> None:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM fishing_zones WHERE id = ?", (zone_id,))
            conn.commit()

    def get_specific_fish_ids_for_zone(self, zone_id: int) -> List[int]:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT fish_id FROM zone_fish_mapping WHERE zone_id = ?", (zone_id,))
            return [row[0] for row in cursor.fetchall()]

    def add_fish_to_zone(self, zone_id: int, fish_id: int) -> None:
        with self._connection_manager.get_connection() as conn:
            conn.execute("INSERT OR IGNORE INTO zone_fish_mapping (zone_id, fish_id) VALUES (?, ?)",
                         (zone_id, fish_id))
            conn.commit()

    def update_specific_fish_for_zone(self, zone_id: int, fish_ids: List[int]) -> None:
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM zone_fish_mapping WHERE zone_id = ?", (zone_id,))
            if fish_ids:
                cursor.executemany("INSERT INTO zone_fish_mapping (zone_id, fish_id) VALUES (?, ?)",
                                   [(zone_id, fish_id) for fish_id in fish_ids])
            conn.commit()

    def update_rod_instance(self, rod_instance: UserRodInstance):
        """更新钓竿实例信息"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE user_rods
                SET rod_id = ?, is_equipped = ?, current_durability = ?, refine_level = ?, is_locked = ?
                WHERE rod_instance_id = ? AND user_id = ?
            """, (rod_instance.rod_id, rod_instance.is_equipped, rod_instance.current_durability, rod_instance.refine_level, rod_instance.is_locked, rod_instance.rod_instance_id, rod_instance.user_id))
            conn.commit()

    @staticmethod
    def _record_achievement_refinement(cursor, user_id):
        cursor.execute("""INSERT INTO achievement_counters(user_id,metric,value)
            VALUES (?, 'refine_success', 1) ON CONFLICT(user_id,metric)
            DO UPDATE SET value=value+1""", (user_id,))

    def transfer_rod_instance_ownership(self, rod_instance_id: int, new_user_id: str) -> None:
        """转移鱼竿实例所有权"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            
            # 确保目标用户存在（特别是系统用户如"MARKET"）
            cursor.execute("SELECT 1 FROM users WHERE user_id = ?", (new_user_id,))
            if cursor.fetchone() is None:
                # 如果目标用户不存在，创建一个系统用户
                if new_user_id == "MARKET":
                    cursor.execute("""
                        INSERT INTO users (user_id, nickname, coins, premium_currency, created_at)
                        VALUES (?, ?, ?, ?, ?)
                    """, (new_user_id, "[系统-市场托管]", 0, 0, datetime.now()))
                    logger.info(f"自动创建系统用户: {new_user_id}")
                else:
                    raise ValueError(f"目标用户 {new_user_id} 不存在")
            
            cursor.execute(
                "DELETE FROM user_showcase WHERE item_type = 'rod' AND instance_id = ?",
                (rod_instance_id,),
            )
            cursor.execute("""
                UPDATE user_rods
                SET user_id = ?, is_equipped = 0, is_in_showcase = 0, is_locked = 0
                WHERE rod_instance_id = ?
            """, (new_user_id, rod_instance_id))
            conn.commit()

    def update_accessory_instance(self, accessory_instance: UserAccessoryInstance):
        """更新配件实例信息"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE user_accessories
                SET accessory_id = ?, is_equipped = ?, refine_level = ?, is_locked = ?
                WHERE accessory_instance_id = ? AND user_id = ?
            """, (accessory_instance.accessory_id, accessory_instance.is_equipped, accessory_instance.refine_level, accessory_instance.is_locked, accessory_instance.accessory_instance_id, accessory_instance.user_id))
            conn.commit()

    def complete_refinement(self, user_id, instance, candidate, cost, item_type, old_level):
        """Commit the equipment, material, cost and success counter together."""
        if item_type not in ("rod", "accessory"):
            raise ValueError("无效的装备类型")
        table = "user_rods" if item_type == "rod" else "user_accessories"
        key = "rod_instance_id" if item_type == "rod" else "accessory_instance_id"
        template_key = "rod_id" if item_type == "rod" else "accessory_id"
        instance_id, candidate_id = getattr(instance, key), getattr(candidate, key)
        if instance_id == candidate_id or cost < 0:
            raise ValueError("无效的精炼材料或费用")
        with self._connection_manager.get_connection() as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.cursor()
                cur.execute("UPDATE users SET coins=coins-? WHERE user_id=? AND coins>=?", (cost, user_id, cost))
                if cur.rowcount != 1:
                    raise ValueError("精炼金币不足或用户不存在")
                if item_type == "rod":
                    cur.execute("""UPDATE user_rods SET refine_level=?,current_durability=?
                        WHERE rod_instance_id=? AND user_id=? AND refine_level=?""",
                        (instance.refine_level, instance.current_durability, instance_id, user_id, old_level))
                else:
                    cur.execute("""UPDATE user_accessories SET refine_level=?
                        WHERE accessory_instance_id=? AND user_id=? AND refine_level=?""",
                        (instance.refine_level, instance_id, user_id, old_level))
                if cur.rowcount != 1:
                    raise ValueError("精炼装备状态已变化")
                cur.execute("DELETE FROM user_showcase WHERE item_type=? AND instance_id=?", (item_type, candidate_id))
                cur.execute("DELETE FROM {} WHERE {}=? AND user_id=? AND {}=?".format(table, key, template_key),
                            (candidate_id, user_id, getattr(instance, template_key)))
                if cur.rowcount != 1:
                    raise ValueError("精炼材料状态已变化")
                self._record_achievement_refinement(cur, user_id)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def transfer_accessory_instance_ownership(self, accessory_instance_id: int, new_user_id: str) -> None:
        """转移饰品实例所有权"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            
            # 确保目标用户存在（特别是系统用户如"MARKET"）
            cursor.execute("SELECT 1 FROM users WHERE user_id = ?", (new_user_id,))
            if cursor.fetchone() is None:
                # 如果目标用户不存在，创建一个系统用户
                if new_user_id == "MARKET":
                    cursor.execute("""
                        INSERT INTO users (user_id, nickname, coins, premium_currency, created_at)
                        VALUES (?, ?, ?, ?, ?)
                    """, (new_user_id, "[系统-市场托管]", 0, 0, datetime.now()))
                    logger.info(f"自动创建系统用户: {new_user_id}")
                else:
                    raise ValueError(f"目标用户 {new_user_id} 不存在")
            
            cursor.execute(
                "DELETE FROM user_showcase WHERE item_type = 'accessory' AND instance_id = ?",
                (accessory_instance_id,),
            )
            cursor.execute("""
                UPDATE user_accessories
                SET user_id = ?, is_equipped = 0, is_in_showcase = 0, is_locked = 0
                WHERE accessory_instance_id = ?
            """, (new_user_id, accessory_instance_id))
            conn.commit()

    def get_same_rod_instances(self, user_id: int, rod_id: str) -> List[UserRodInstance]:
        """获取用户所有相同类型的钓竿实例"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM user_rods
                WHERE user_id = ? AND rod_id = ?
            """, (user_id, rod_id))
            return [self._row_to_rod_instance(row) for row in cursor.fetchall()]

    def get_same_accessory_instances(self, user_id: int, accessory_id: str) -> List[UserAccessoryInstance]:
        """获取用户所有相同类型的配件实例"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM user_accessories
                WHERE user_id = ? AND accessory_id = ?
            """, (user_id, accessory_id))
            return [self._row_to_accessory_instance(row) for row in cursor.fetchall()]

    # --- 水族箱相关方法 ---
    def get_aquarium_inventory(self, user_id: str) -> List[UserAquariumItem]:
        """获取用户水族箱中的鱼"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT user_id, fish_id, quality_level, unit_value, quantity, added_at
                FROM user_aquarium 
                WHERE user_id = ? AND quantity > 0
                ORDER BY fish_id, quality_level, unit_value
            """, (user_id,))
            return [self._row_to_aquarium_item(row) for row in cursor.fetchall()]

    def get_aquarium_inventory_value(self, user_id: str, rarity: Optional[int] = None) -> int:
        """获取用户水族箱中鱼的总价值"""
        query = """
            SELECT SUM(ua.unit_value * ua.quantity)
            FROM user_aquarium ua
            JOIN fish f ON ua.fish_id = f.fish_id
            WHERE ua.user_id = ?
        """
        params = [user_id]
        if rarity is not None:
            query += " AND f.rarity = ?"
            params.append(rarity)

        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            result = cursor.fetchone()
            return result[0] if result and result[0] is not None else 0

    def add_fish_to_aquarium(
        self,
        user_id: str,
        fish_id: int,
        quantity: int = 1,
        quality_level: int = 0,
        unit_value: Optional[int] = None,
    ) -> None:
        """向用户水族箱添加鱼"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            if quantity <= 0:
                return
            if unit_value is None:
                unit_value = self._default_fish_unit_value(cursor, fish_id, quality_level)
            cursor.execute("""
                INSERT INTO user_aquarium (user_id, fish_id, quality_level, unit_value, quantity, added_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id, fish_id, quality_level, unit_value) DO UPDATE SET
                    quantity = quantity + excluded.quantity
            """, (user_id, fish_id, quality_level, int(unit_value), quantity))
            conn.commit()

    def remove_fish_from_aquarium(
        self,
        user_id: str,
        fish_id: int,
        quantity: int = 1,
        quality_level: int = 0,
        unit_value: Optional[int] = None,
    ) -> None:
        """从用户水族箱移除鱼
        Raises InsufficientFishQuantityError if not enough fish to remove.
        """
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            if unit_value is not None:
                cursor.execute("""
                    UPDATE user_aquarium
                    SET quantity = quantity - ?
                    WHERE user_id = ? AND fish_id = ? AND quality_level = ?
                      AND unit_value = ? AND quantity >= ?
                """, (quantity, user_id, fish_id, quality_level, int(unit_value), quantity))
                removed = cursor.rowcount
            else:
                cursor.execute("""
                    SELECT rowid, quantity
                    FROM user_aquarium
                    WHERE user_id = ? AND fish_id = ? AND quality_level = ? AND quantity > 0
                    ORDER BY unit_value, rowid
                """, (user_id, fish_id, quality_level))
                rows = cursor.fetchall()
                available = sum(row["quantity"] for row in rows)
                removed = 1 if available >= quantity else 0
                if removed:
                    remaining = quantity
                    for row in rows:
                        if remaining <= 0:
                            break
                        deduct = min(remaining, row["quantity"])
                        cursor.execute(
                            "UPDATE user_aquarium SET quantity = quantity - ? WHERE rowid = ?",
                            (deduct, row["rowid"]),
                        )
                        remaining -= deduct

            if not removed:
                raise InsufficientFishQuantityError(
                    f"用户 {user_id} 水族箱中没有足够的鱼类 {fish_id}（品质等级 {quality_level}）来移除 {quantity} 个"
                )
            
            # 如果数量为0或负数，删除记录
            cursor.execute("""
                DELETE FROM user_aquarium
                WHERE user_id = ? AND fish_id = ? AND quality_level = ? AND quantity <= 0
            """, (user_id, fish_id, quality_level))
            conn.commit()

    def update_aquarium_fish_quantity(
        self,
        user_id: str,
        fish_id: int,
        delta: int,
        quality_level: int = 0,
        unit_value: Optional[int] = None,
    ) -> None:
        """更新用户水族箱中鱼的数量"""
        if delta > 0:
            self.add_fish_to_aquarium(user_id, fish_id, delta, quality_level, unit_value)
        elif delta < 0:
            self.remove_fish_from_aquarium(user_id, fish_id, -delta, quality_level, unit_value)

    def clear_aquarium_inventory(self, user_id: str, rarity: Optional[int] = None) -> None:
        """清空用户水族箱"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            if rarity is None:
                cursor.execute("DELETE FROM user_aquarium WHERE user_id = ?", (user_id,))
            else:
                cursor.execute("""
                    DELETE FROM user_aquarium 
                    WHERE user_id = ? AND fish_id IN (
                        SELECT fish_id FROM fish WHERE rarity = ?
                    )
                """, (user_id, rarity))
            conn.commit()

    def get_aquarium_total_count(self, user_id: str) -> int:
        """获取用户水族箱中鱼的总数量"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT SUM(quantity) FROM user_aquarium WHERE user_id = ?
            """, (user_id,))
            result = cursor.fetchone()
            return result[0] if result and result[0] is not None else 0

    def get_user_total_fish_count(self, user_id: str, fish_id: int) -> int:
        """获取用户指定鱼类的总数量（包括鱼塘和水族箱）"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            
            # 获取鱼塘中的数量
            cursor.execute("""
                SELECT COALESCE(SUM(quantity), 0) FROM user_fish_inventory 
                WHERE user_id = ? AND fish_id = ?
            """, (user_id, fish_id))
            pond_count = cursor.fetchone()[0]
            
            # 获取水族箱中的数量
            cursor.execute("""
                SELECT COALESCE(SUM(quantity), 0) FROM user_aquarium 
                WHERE user_id = ? AND fish_id = ?
            """, (user_id, fish_id))
            aquarium_count = cursor.fetchone()[0]
            
            return pond_count + aquarium_count

    def get_user_fish_counts_in_bulk(self, user_id: str, fish_ids: Set[int]) -> Dict[int, int]:
        """
        一次性批量获取用户多种鱼类的总数（鱼塘+水族箱）。
        返回一个 {fish_id: total_count} 的字典。
        """
        if not fish_ids:
            return {}

        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            placeholders = ','.join('?' for _ in fish_ids)
            # 使用 UNION ALL + GROUP BY 一次性查询两个表
            query = f"""
                SELECT fish_id, SUM(quantity) as total_count
                FROM (
                    SELECT fish_id, quantity FROM user_fish_inventory 
                    WHERE user_id = ? AND fish_id IN ({placeholders})
                    UNION ALL
                    SELECT fish_id, quantity FROM user_aquarium 
                    WHERE user_id = ? AND fish_id IN ({placeholders})
                )
                GROUP BY fish_id
            """
            
            params = [user_id] + list(fish_ids) + [user_id] + list(fish_ids)
            cursor.execute(query, params)
            
            # 将结果转换为字典，并为没有查到的鱼类ID补0
            results = {row['fish_id']: row['total_count'] for row in cursor.fetchall()}
            for fish_id in fish_ids:
                if fish_id not in results:
                    results[fish_id] = 0
            return results

    def deduct_fish_smart(self, user_id: str, fish_id: int, quantity: int, quality_level: int = 0) -> None:
        """
        智能扣除指定品质的鱼类：优先从鱼塘扣除，不足时从水族箱扣除。
        """
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("BEGIN TRANSACTION")
            try:
                # 1. 获取鱼塘中特定品质鱼的总数量（库存现在可能拆成多个单价批次）
                cursor.execute("""
                    SELECT COALESCE(SUM(quantity), 0) AS quantity
                    FROM user_fish_inventory
                    WHERE user_id = ? AND fish_id = ? AND quality_level = ?
                """, (user_id, fish_id, quality_level))
                pond_row = cursor.fetchone()
                pond_count = pond_row['quantity'] if pond_row else 0
                
                remaining_qty = quantity
                
                # 2. 优先从鱼塘扣除
                if pond_count > 0:
                    deduct_from_pond = min(pond_count, remaining_qty)
                    if deduct_from_pond > 0:
                        # 未指定单价时按批次扣除，保持总数量正确。
                        self.update_fish_quantity(user_id, fish_id, -deduct_from_pond, quality_level)
                        remaining_qty -= deduct_from_pond
                
                # 3. 如果还需要更多，从水族箱扣除
                if remaining_qty > 0:
                    # 调用现有的 update_aquarium_fish_quantity 方法来处理扣除
                    try:
                        self.update_aquarium_fish_quantity(user_id, fish_id, -remaining_qty, quality_level)
                    except InsufficientFishQuantityError:
                        raise ValueError(
                            f"逻辑错误：用户 {user_id} 的鱼类 {fish_id} (品质 {quality_level}) "
                            f"总数不足以扣除 {quantity}，但在扣除阶段发现不足。"
                        )

                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get_aquarium_upgrades(self) -> List[AquariumUpgrade]:
        """获取所有水族箱升级配置"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT upgrade_id, level, capacity, cost_coins, cost_premium, description, created_at
                FROM aquarium_upgrades 
                ORDER BY level
            """)
            return [self._row_to_aquarium_upgrade(row) for row in cursor.fetchall()]

    def get_aquarium_upgrade_by_level(self, level: int) -> Optional[AquariumUpgrade]:
        """根据等级获取水族箱升级配置"""
        with self._connection_manager.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT upgrade_id, level, capacity, cost_coins, cost_premium, description, created_at
                FROM aquarium_upgrades 
                WHERE level = ?
            """, (level,))
            row = cursor.fetchone()
            return self._row_to_aquarium_upgrade(row) if row else None
