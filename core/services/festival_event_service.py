import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from astrbot.api import logger
from ..domain.models import FestivalEvent, FestivalAchievementSpec, Fish
from ..repositories.sqlite_festival_repo import SqliteFestivalRepository
from ..utils import get_now, as_game_time


class FestivalEventService:
    """节日专属活动与动态节日成就业务服务"""

    def __init__(
        self,
        festival_repo: SqliteFestivalRepository,
        item_template_repo: Any = None,
        fishing_zone_service: Any = None,
        achievement_service: Any = None,
        *,
        on_publication=None,
    ):
        self.festival_repo = festival_repo
        self.item_template_repo = item_template_repo
        self.fishing_zone_service = fishing_zone_service
        self.achievement_service = achievement_service
        self.on_publication = on_publication

        self._lock = threading.Lock()
        self._events_cache: Optional[List[FestivalEvent]] = None
        self._cache_ts: float = 0.0
        self._cache_ttl: float = 15.0  # 15秒轻量内存缓存，后台变更时立即主动失效

    def set_achievement_service(self, achievement_service: Any) -> None:
        self.achievement_service = achievement_service

    def set_fishing_zone_service(self, fishing_zone_service: Any) -> None:
        self.fishing_zone_service = fishing_zone_service

    def invalidate_cache(self) -> None:
        with self._lock:
            self._events_cache = None
            self._cache_ts = 0.0

    def _now(self, now: Optional[datetime] = None) -> datetime:
        return as_game_time(now if now is not None else get_now(), naive=True)

    # ==========================================================
    # 活动查询与判定
    # ==========================================================

    def get_all_events(self) -> List[FestivalEvent]:
        now_ts = time.monotonic()
        with self._lock:
            if self._events_cache is not None and (now_ts - self._cache_ts) < self._cache_ttl:
                return list(self._events_cache)
            self._events_cache = self.festival_repo.get_all_events()
            self._cache_ts = now_ts
            return list(self._events_cache)

    def get_event_by_id(self, event_id: int) -> Optional[FestivalEvent]:
        for ev in self.get_all_events():
            if ev.event_id == int(event_id):
                return ev
        return self.festival_repo.get_event_by_id(event_id)

    def get_active_events(self, now: Optional[datetime] = None) -> List[FestivalEvent]:
        check_now = self._now(now)
        return [ev for ev in self.get_all_events() if ev.is_active(check_now)]

    def is_event_active(self, event_id: Optional[int], now: Optional[datetime] = None) -> bool:
        if not event_id:
            return True
        ev = self.get_event_by_id(int(event_id))
        if not ev:
            return False
        return ev.is_active(self._now(now))

    def get_active_event_tags(self, now: Optional[datetime] = None) -> Set[str]:
        tags: Set[str] = set()
        for ev in self.get_active_events(now):
            if ev.event_tag and ev.event_tag.strip():
                tags.add(ev.event_tag.strip())
        return tags

    def get_event_fish_ids(self, event_id: int) -> Set[int]:
        event = self.get_event_by_id(event_id)
        if not event or event.is_draft:
            return set()
        ids = set(event.global_drop_fish_ids if event.global_drop_enabled else [])
        if self.item_template_repo is not None:
            ids.update(f.fish_id for f in self.item_template_repo.get_fishes_by_event_id(event_id)
                       if f.is_event_only)
        return ids

    def is_zone_locked_by_inactive_event(
        self, zone_id: int, now: Optional[datetime] = None
    ) -> Tuple[bool, str]:
        """检查指定鱼区是否为某个节日活动的专属鱼区且当前未处于活动开放时间。
        返回: (is_locked, lock_reason_message)
        """
        check_now = self._now(now)
        bound_events = [
            ev for ev in self.get_all_events()
            if not ev.is_draft and ev.event_zone_id is not None and int(ev.event_zone_id) == int(zone_id)
        ]
        if not bound_events:
            return False, ""

        # 只要有一个绑定该鱼区的活动处于生效中，即允许进入
        for ev in bound_events:
            if ev.is_active(check_now):
                return False, ""

        # 否则选取最近的一个活动给出提示
        target_ev = bound_events[0]
        st_str = target_ev.start_time.strftime("%Y-%m-%d %H:%M") if target_ev.start_time else "未定"
        et_str = target_ev.end_time.strftime("%Y-%m-%d %H:%M") if target_ev.end_time else "未定"
        if not target_ev.is_enabled:
            return True, f"🏆 该区域为节日活动【{target_ev.name}】专属限时鱼区，当前活动暂未开启。"
        return (
            True,
            f"🏆 该区域为节日活动【{target_ev.name}】专属限时鱼区（开放时间：{st_str} ~ {et_str}），当前不在开放时间内！",
        )

    def _does_event_apply_to_zone(self, ev: FestivalEvent, zone_id: Optional[int]) -> bool:
        if zone_id is None:
            return True
        zid = int(zone_id)
        if ev.event_zone_id is not None and int(ev.event_zone_id) == zid:
            return True
        if ev.global_drop_enabled:
            if not ev.global_drop_zones or zid in ev.global_drop_zones:
                return True
        if ev.event_zone_id is None and not ev.global_drop_zones:
            return True
        return False

    def get_zone_global_drop_injections(
        self, zone_id: int, now: Optional[datetime] = None
    ) -> Dict[int, float]:
        """获取当前生效活动向指定鱼区混入的节日鱼及其权重倍率 {fish_id: weight_multiplier}"""
        injections: Dict[int, float] = {}
        zid = int(zone_id)
        for ev in self.get_active_events(now):
            if ev.global_drop_zones and zid not in ev.global_drop_zones:
                continue
            fish_ids = self.get_event_fish_ids(ev.event_id)
            mult = max(0.01, float(ev.global_drop_weight_multiplier or 1.0))
            for fid in fish_ids:
                fid_int = int(fid)
                if fid_int not in injections or mult > injections[fid_int]:
                    injections[fid_int] = mult
        return injections

    def get_active_multipliers(
        self, zone_id: Optional[int] = None, now: Optional[datetime] = None
    ) -> Dict[str, float]:
        """获取在指定鱼区当前生效的节日加成倍率汇总"""
        rarity_boost = 0.0
        coins_multiplier = 1.0
        for ev in self.get_active_events(now):
            rarity_boost += float(ev.rarity_boost or 0.0)
            if ev.coins_multiplier and ev.coins_multiplier > 0:
                coins_multiplier *= float(ev.coins_multiplier)
        return {
            "rarity_boost": rarity_boost,
            "coins_multiplier": coins_multiplier,
        }

    def get_cache_signature(
        self, zone_id: int, now: Optional[datetime] = None
    ) -> Tuple[Any, ...]:
        """生成用于钓鱼权重缓存 Key 的活动签名，确保活动开启/结束或后台修改后自动更新权重"""
        active_events = self.get_active_events(now)
        if not active_events:
            return ()
        injections = self.get_zone_global_drop_injections(zone_id, now)
        mults = self.get_active_multipliers(zone_id, now)
        return (
            tuple(ev.event_id for ev in active_events),
            tuple(sorted((fid, round(m, 4)) for fid, m in injections.items())),
            round(mults["rarity_boost"], 4),
        )

    # ==========================================================
    # 后台管理 CRUD（活动 & 动态节日成就）
    # ==========================================================

    def check_zone_availability(self, zones, fishes):
        warnings = []
        if not fishes:
            return warnings
        for zone in zones:
            strategy = self.fishing_zone_service.get_strategy(zone["id"])
            distribution = strategy.get_fish_rarity_distribution(None) if strategy else []
            unavailable = [
                fish["name"] for fish in fishes
                if not 1 <= fish["rarity"] <= len(distribution) or distribution[fish["rarity"] - 1] <= 0
            ]
            if unavailable:
                warnings.append(f"{zone['name']}无法钓到：{'、'.join(unavailable)}，对应星级的概率为零。")
            if any(fish["rarity"] >= 4 for fish in fishes) and (zone.get("rare_fish_quota_per_cycle") or 0) <= 0:
                warnings.append(f"{zone['name']}没有稀有鱼配额，四星及以上活动鱼通常无法钓到。")
            if not zone["is_active"]:
                warnings.append(f"{zone['name']}当前未启用。")
        return warnings

    def create_event(self, data: Dict[str, Any]) -> int:
        with self.festival_repo.write_transaction() as conn:
            new_id = self.festival_repo.create_event(data, conn=conn)
            publication = self.festival_repo.claim_first_publication(new_id, conn=conn)
        self.refresh_after_change()
        self.notify_publication(publication)
        return new_id

    def update_event(self, event_id: int, data: Dict[str, Any]) -> None:
        with self.festival_repo.write_transaction() as conn:
            self.festival_repo.update_event(event_id, data, conn=conn)
            publication = self.festival_repo.claim_first_publication(event_id, conn=conn)
        self.refresh_after_change()
        self.notify_publication(publication)

    def save_event(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """统一保存活动（新建或更新）"""
        event_id = data.get("event_id")
        if event_id in ("", None, 0, "0"):
            new_id = self.create_event(data)
            return {"success": True, "event_id": new_id, "message": "节日活动创建成功！"}
        else:
            self.update_event(int(event_id), data)
            return {"success": True, "event_id": int(event_id), "message": "节日活动更新成功！"}

    def toggle_event(self, event_id: int, is_enabled: bool) -> Dict[str, Any]:
        with self.festival_repo.write_transaction() as conn:
            self.festival_repo.toggle_event(event_id, is_enabled, conn=conn, publish_draft=True)
            publication = self.festival_repo.claim_first_publication(event_id, conn=conn) if is_enabled else None
        self.refresh_after_change()
        self.notify_publication(publication)
        state_str = "开启" if is_enabled else "关闭"
        return {"success": True, "event_id": event_id, "is_enabled": is_enabled, "message": f"节日活动已{state_str}！"}

    def notify_publication(self, event: Optional[FestivalEvent]) -> None:
        if event is None or self.on_publication is None:
            return
        if event.end_time and event.end_time <= self._now():
            return
        try:
            self.on_publication(event)
        except Exception:
            logger.error(f"活动 {event.event_id} 已发布，广播任务提交失败", exc_info=True)

    def delete_event(self, event_id: int) -> Dict[str, Any]:
        self.festival_repo.delete_event(event_id)
        self.refresh_after_change()
        return {"success": True, "event_id": event_id, "message": "节日活动已删除！"}

    def refresh_after_change(self, *, raise_on_error=False):
        self.invalidate_cache()
        self._notify_achievement_reload(raise_on_error=raise_on_error)

    def get_all_festival_achievements(
        self, include_disabled: bool = False
    ) -> List[FestivalAchievementSpec]:
        return self.festival_repo.get_all_festival_achievements(include_disabled=include_disabled)

    def get_achievements_by_event_id(
        self, event_id: int, include_disabled: bool = True
    ) -> List[FestivalAchievementSpec]:
        return self.festival_repo.get_achievements_by_event_id(
            event_id, include_disabled=include_disabled
        )

    def get_event_achievements(
        self, event_id: int, include_disabled: bool = True
    ) -> List[FestivalAchievementSpec]:
        return self.get_achievements_by_event_id(event_id, include_disabled=include_disabled)

    def get_festival_achievement_by_id(
        self, achievement_id: int
    ) -> Optional[FestivalAchievementSpec]:
        return self.festival_repo.get_festival_achievement_by_id(achievement_id)

    def create_festival_achievement(self, data: Dict[str, Any]) -> int:
        ach_id = self.festival_repo.create_festival_achievement(data)
        self._notify_achievement_reload()
        return ach_id

    def update_festival_achievement(self, achievement_id: int, data: Dict[str, Any]) -> None:
        self.festival_repo.update_festival_achievement(achievement_id, data)
        self._notify_achievement_reload()

    def save_festival_achievement(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """统一保存节日成就（新建或更新）"""
        ach_id = data.get("achievement_id")
        if ach_id in ("", None, 0, "0"):
            new_id = self.create_festival_achievement(data)
            return {"success": True, "achievement_id": new_id, "message": f"节日成就「{data.get('name')}」创建成功！"}
        else:
            self.update_festival_achievement(int(ach_id), data)
            return {"success": True, "achievement_id": int(ach_id), "message": f"节日成就「{data.get('name')}」更新成功！"}

    def delete_festival_achievement(self, achievement_id: int) -> Dict[str, Any]:
        self.festival_repo.delete_festival_achievement(achievement_id)
        self._notify_achievement_reload()
        return {"success": True, "achievement_id": achievement_id, "message": "节日成就已删除！"}

    def _notify_achievement_reload(self, *, raise_on_error=False) -> None:
        if self.achievement_service and hasattr(
            self.achievement_service, "reload_dynamic_achievements"
        ):
            try:
                self.achievement_service.reload_dynamic_achievements()
            except Exception as e:
                if raise_on_error:
                    raise
                logger.error(f"[FestivalEventService] 重载动态节日成就失败: {e}")
