from ..database.connections import open_database_connection
from ..database.connection_manager import write_connection, write_transaction
from contextlib import nullcontext
import json
import sqlite3
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from astrbot.api import logger
from ..domain.models import FestivalEvent, FestivalAchievementSpec
from ..utils import get_now, get_naive_now, as_game_time


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return as_game_time(value, naive=True)
    except (ValueError, TypeError, AttributeError):
        logger.warning(f"[SqliteFestivalRepository] 无法解析时间格式: {value}")
        return None


def _format_datetime(value: Any) -> str:
    dt = _parse_datetime(value)
    if dt is None:
        return str(value or "").strip()
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _parse_int_list(raw: Any) -> List[int]:
    if isinstance(raw, list):
        result = []
        for x in raw:
            try:
                result.append(int(x))
            except (TypeError, ValueError):
                pass
        return result
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [int(x) for x in parsed if str(x).strip().lstrip("-").isdigit()]
        except Exception:
            pass
        # 兼容逗号分隔字符串
        return [int(p.strip()) for p in text.split(",") if p.strip().lstrip("-").isdigit()]
    return []


def _parse_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


class SqliteFestivalRepository:
    """节日活动与动态节日成就的 SQLite 仓储实现"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path, foreign_keys=False)
            self._local.connection = conn
        return conn

    def write_transaction(self):
        return write_transaction(self._get_connection())

    def _row_to_event(self, row: sqlite3.Row) -> Optional[FestivalEvent]:
        if not row:
            return None
        return FestivalEvent(
            event_id=int(row["id"]),
            name=str(row["name"]),
            event_key=str(row["event_key"] if "event_key" in row.keys() else (row["event_tag"] or "")).strip(),
            event_tag=str(row["event_tag"] or "").strip(),
            banner_text=str(row["banner_text"] if "banner_text" in row.keys() else "").strip(),
            description=str(row["description"] or ""),
            is_enabled=bool(row["is_enabled"]),
            start_time=_parse_datetime(row["start_time"]),
            end_time=_parse_datetime(row["end_time"]),
            event_zone_id=int(row["event_zone_id"]) if row["event_zone_id"] is not None else None,
            global_drop_enabled=bool(row["global_drop_enabled"]),
            global_drop_fish_ids=_parse_int_list(row["global_drop_fish_ids"]),
            global_drop_zones=_parse_int_list(row["global_drop_zones"]),
            global_drop_weight_multiplier=float(row["global_drop_weight_multiplier"] or 1.0),
            rarity_boost=float(row["rarity_boost"] or 0.0),
            coins_multiplier=float(row["coins_multiplier"] or 1.0),
            created_at=_parse_datetime(row["created_at"]),
            is_draft=bool(row["is_draft"]) if "is_draft" in row.keys() else False,
        )

    def _row_to_achievement(self, row: sqlite3.Row) -> Optional[FestivalAchievementSpec]:
        if not row:
            return None
        return FestivalAchievementSpec(
            achievement_id=int(row["id"]),
            event_id=int(row["event_id"]) if row["event_id"] is not None else None,
            name=str(row["name"]),
            description=str(row["description"] or ""),
            icon=str(row["icon"] or "🏆"),
            tier=int(row["tier"] or 2),
            condition_type=str(row["condition_type"]),
            condition_params=_parse_dict(row["condition_params"]),
            target_value=max(1, int(row["target_value"] or 1)),
            reward_coins=max(0, int(row["reward_coins"] or 0)),
            reward_premium=max(0, int(row["reward_premium"] or 0)),
            reward_title=str(row["reward_title"]).strip() if row["reward_title"] and str(row["reward_title"]).strip() else None,
            is_hidden=bool(row["is_hidden"]),
            only_during_event=bool(row["only_during_event"]),
            is_enabled=bool(row["is_enabled"]),
            created_at=_parse_datetime(row["created_at"]),
        )

    # ==========================================================
    # 节日活动 (festival_events) CRUD
    # ==========================================================

    def get_all_events(self) -> List[FestivalEvent]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM festival_events ORDER BY start_time DESC, id DESC")
            return [self._row_to_event(row) for row in cursor.fetchall() if row]

    def get_event_by_id(self, event_id: int, *, conn=None) -> Optional[FestivalEvent]:
        with (nullcontext(conn) if conn is not None else self._get_connection()) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM festival_events WHERE id = ?", (event_id,))
            return self._row_to_event(cursor.fetchone())

    def get_active_events(self, now: Optional[datetime] = None) -> List[FestivalEvent]:
        check_now = now or get_naive_now()
        events = self.get_all_events()
        return [ev for ev in events if ev.is_active(check_now)]

    def create_event(self, data: Dict[str, Any], *, conn=None, draft=False) -> int:
        event_zone_id = data.get("event_zone_id")
        if event_zone_id in ("", None, 0, "0"):
            event_zone_id = None
        else:
            event_zone_id = int(event_zone_id)

        fish_ids = _parse_int_list(data.get("global_drop_fish_ids", []))
        zone_ids = _parse_int_list(data.get("global_drop_zones", []))
        event_key = str(data.get("event_key") or "").strip()
        event_tag = str(data.get("event_tag") or "").strip()
        if not event_key:
            import uuid
            try:
                now_str = get_now().strftime("%Y%m%d")
            except Exception:
                now_str = get_naive_now().strftime("%Y%m%d")
            event_key = f"event_{now_str}_{uuid.uuid4().hex[:6]}"
        if not event_tag:
            event_tag = event_key
        banner_text = str(data.get("banner_text") or "").strip()

        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO festival_events (
                    event_key, name, event_tag, banner_text, description, is_enabled,
                    start_time, end_time, event_zone_id,
                    global_drop_enabled, global_drop_fish_ids, global_drop_zones,
                    global_drop_weight_multiplier, rarity_boost, coins_multiplier, publication_handled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """, (
                event_key,
                str(data.get("name") or "未命名节日活动").strip(),
                event_tag,
                banner_text,
                str(data.get("description") or "").strip(),
                1 if data.get("is_enabled", True) in (True, 1, "1", "true", "on", "yes") else 0,
                _format_datetime(data.get("start_time")) if data.get("start_time") else None,
                _format_datetime(data.get("end_time")) if data.get("end_time") else None,
                event_zone_id,
                1 if data.get("global_drop_enabled", bool(fish_ids)) in (True, 1, "1", "true", "on", "yes") else 0,
                json.dumps(fish_ids, ensure_ascii=False),
                json.dumps(zone_ids, ensure_ascii=False),
                float(data.get("global_drop_weight_multiplier") or 1.0),
                float(data.get("rarity_boost") or 0.0),
                float(data.get("coins_multiplier") or 1.0),
            ))
            new_id = int(cursor.lastrowid or 0)
            if draft:
                cursor.execute("UPDATE festival_events SET is_draft = 1, is_enabled = 0 WHERE id = ?", (new_id,))
            return new_id

    def update_event(self, event_id: int, data: Dict[str, Any], *, conn=None) -> None:
        event_zone_id = data.get("event_zone_id")
        if event_zone_id in ("", None, 0, "0"):
            event_zone_id = None
        else:
            event_zone_id = int(event_zone_id)

        fish_ids = _parse_int_list(data.get("global_drop_fish_ids", []))
        zone_ids = _parse_int_list(data.get("global_drop_zones", []))
        event_key = str(data.get("event_key") or data.get("event_tag") or "").strip()
        event_tag = str(data.get("event_tag") or data.get("event_key") or "").strip()
        banner_text = str(data.get("banner_text") or "").strip()

        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE festival_events SET
                    event_key = ?, name = ?, event_tag = ?, banner_text = ?, description = ?, is_enabled = ?,
                    start_time = ?, end_time = ?, event_zone_id = ?,
                    global_drop_enabled = ?, global_drop_fish_ids = ?, global_drop_zones = ?,
                    global_drop_weight_multiplier = ?, rarity_boost = ?,
                    coins_multiplier = ?
                WHERE id = ?
            """, (
                event_key,
                str(data.get("name") or "未命名节日活动").strip(),
                event_tag,
                banner_text,
                str(data.get("description") or "").strip(),
                1 if data.get("is_enabled", True) in (True, 1, "1", "true", "on", "yes") else 0,
                _format_datetime(data.get("start_time")) if data.get("start_time") else None,
                _format_datetime(data.get("end_time")) if data.get("end_time") else None,
                event_zone_id,
                1 if data.get("global_drop_enabled", bool(fish_ids)) in (True, 1, "1", "true", "on", "yes") else 0,
                json.dumps(fish_ids, ensure_ascii=False),
                json.dumps(zone_ids, ensure_ascii=False),
                float(data.get("global_drop_weight_multiplier") or 1.0),
                float(data.get("rarity_boost") or 0.0),
                float(data.get("coins_multiplier") or 1.0),
                int(event_id),
            ))

    def toggle_event(self, event_id: int, is_enabled: bool, *, conn=None, publish_draft=False) -> None:
        with write_connection(self._get_connection, conn) as conn:
            conn.execute(
                "UPDATE festival_events SET is_enabled = ? WHERE id = ?",
                (1 if is_enabled else 0, int(event_id)),
            )
            if publish_draft and is_enabled:
                conn.execute("UPDATE festival_events SET is_draft = 0 WHERE id = ?", (int(event_id),))

    def claim_first_publication(self, event_id: int, *, conn) -> Optional[FestivalEvent]:
        claimed = conn.execute("""
            UPDATE festival_events SET publication_handled = 1
            WHERE id = ? AND publication_handled = 0 AND is_draft = 0 AND is_enabled = 1
        """, (event_id,))
        if claimed.rowcount == 1:
            return self.get_event_by_id(event_id, conn=conn)
        return None

    def delete_event(self, event_id: int) -> None:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM festival_events WHERE id = ?", (int(event_id),))
            conn.commit()

    # ==========================================================
    # 动态节日成就 (festival_achievements) CRUD
    # ==========================================================

    def get_all_festival_achievements(self, include_disabled: bool = False) -> List[FestivalAchievementSpec]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            if include_disabled:
                cursor.execute("SELECT * FROM festival_achievements ORDER BY id ASC")
            else:
                cursor.execute("SELECT * FROM festival_achievements WHERE is_enabled = 1 ORDER BY id ASC")
            return [self._row_to_achievement(row) for row in cursor.fetchall() if row]

    def get_achievements_by_event_id(
        self, event_id: int, include_disabled: bool = True
    ) -> List[FestivalAchievementSpec]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            if include_disabled:
                cursor.execute(
                    "SELECT * FROM festival_achievements WHERE event_id = ? ORDER BY id ASC",
                    (int(event_id),),
                )
            else:
                cursor.execute(
                    "SELECT * FROM festival_achievements WHERE event_id = ? AND is_enabled = 1 ORDER BY id ASC",
                    (int(event_id),),
                )
            return [self._row_to_achievement(row) for row in cursor.fetchall() if row]

    def get_festival_achievement_by_id(self, achievement_id: int) -> Optional[FestivalAchievementSpec]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM festival_achievements WHERE id = ?", (int(achievement_id),))
            return self._row_to_achievement(cursor.fetchone())

    def create_festival_achievement(self, data: Dict[str, Any]) -> int:
        event_id = data.get("event_id")
        if event_id in ("", None, 0, "0"):
            event_id = None
        else:
            event_id = int(event_id)

        cond_params = _parse_dict(data.get("condition_params", {}))
        reward_title = str(data.get("reward_title") or "").strip() or None

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO festival_achievements (
                    event_id, name, description, icon, tier,
                    condition_type, condition_params, target_value,
                    reward_coins, reward_premium, reward_title,
                    is_hidden, only_during_event, is_enabled
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                event_id,
                str(data.get("name") or "未命名节日成就").strip(),
                str(data.get("description") or "").strip(),
                str(data.get("icon") or "🏆").strip(),
                max(1, min(4, int(data.get("tier") or 2))),
                str(data.get("condition_type") or "catch_event_tag_count").strip(),
                json.dumps(cond_params, ensure_ascii=False),
                max(1, int(data.get("target_value") or 1)),
                max(0, int(data.get("reward_coins") or 0)),
                max(0, int(data.get("reward_premium") or 0)),
                reward_title,
                1 if data.get("is_hidden", False) in (True, 1, "1", "true", "on", "yes") else 0,
                1 if data.get("only_during_event", True) in (True, 1, "1", "true", "on", "yes") else 0,
                1 if data.get("is_enabled", True) in (True, 1, "1", "true", "on", "yes") else 0,
            ))
            new_id = int(cursor.lastrowid or 0)
            conn.commit()
            return new_id

    def update_festival_achievement(self, achievement_id: int, data: Dict[str, Any]) -> None:
        event_id = data.get("event_id")
        if event_id in ("", None, 0, "0"):
            event_id = None
        else:
            event_id = int(event_id)

        cond_params = _parse_dict(data.get("condition_params", {}))
        reward_title = str(data.get("reward_title") or "").strip() or None

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE festival_achievements SET
                    event_id = ?, name = ?, description = ?, icon = ?, tier = ?,
                    condition_type = ?, condition_params = ?, target_value = ?,
                    reward_coins = ?, reward_premium = ?, reward_title = ?,
                    is_hidden = ?, only_during_event = ?, is_enabled = ?
                WHERE id = ?
            """, (
                event_id,
                str(data.get("name") or "未命名节日成就").strip(),
                str(data.get("description") or "").strip(),
                str(data.get("icon") or "🏆").strip(),
                max(1, min(4, int(data.get("tier") or 2))),
                str(data.get("condition_type") or "catch_event_tag_count").strip(),
                json.dumps(cond_params, ensure_ascii=False),
                max(1, int(data.get("target_value") or 1)),
                max(0, int(data.get("reward_coins") or 0)),
                max(0, int(data.get("reward_premium") or 0)),
                reward_title,
                1 if data.get("is_hidden", False) in (True, 1, "1", "true", "on", "yes") else 0,
                1 if data.get("only_during_event", True) in (True, 1, "1", "true", "on", "yes") else 0,
                1 if data.get("is_enabled", True) in (True, 1, "1", "true", "on", "yes") else 0,
                int(achievement_id),
            ))
            conn.commit()

    def delete_festival_achievement(self, achievement_id: int) -> None:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM festival_achievements WHERE id = ?", (int(achievement_id),))
            conn.commit()
