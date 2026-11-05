"""Short-session deep-sea exploration with atomic, cargo-based settlement."""

from __future__ import annotations

import json
import random
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from astrbot.api import logger

from ..repositories.sqlite_deep_sea_repo import (
    DeepSeaInventoryCapacityError,
    DeepSeaVersionConflictError,
    SqliteDeepSeaRepository,
)
from ..utils import get_now, get_today
from .deep_sea_events import (
    CHOICE_EVENTS,
    EVENTS,
    ITEM_EFFECT_WHITELIST,
    apply_rescue_loss,
    advance_round,
    cargo_value,
    grant_completion_reward,
    make_pending_event,
    prepare_sonar_preview,
    resolve_event,
    select_event,
)


class DeepSeaLegacyService:
    """Legacy rules-v2 service retained only to finish persisted sessions."""

    ZONES = {
        "浅海区": {
            "key": "shallow", "fee": 10000, "rounds": 5,
            "description": "阳光斑斓，补给充足，适合熟悉探索。",
        },
        "深海区": {
            "key": "deep", "fee": 55000, "rounds": 6,
            "description": "光线渐暗，奖励和危险都更高。",
        },
        "深渊区": {
            "key": "abyss", "fee": 100000, "rounds": 8,
            "description": "高波动海域，深海之主只会在后半程出现。",
        },
    }
    ZONE_ALIASES = {
        "浅海": "浅海区", "浅海区": "浅海区",
        "深海": "深海区", "深海区": "深海区",
        "深渊": "深渊区", "深渊区": "深渊区",
    }
    DEFAULT_DAILY_LIMIT = 3
    MAX_OXYGEN = 100

    def __init__(
        self,
        user_repo: Any,
        inventory_repo: Any,
        item_template_repo: Any,
        log_repo: Any,
        buff_repo: Any,
        config: Dict[str, Any],
        adventure_repo: Any = None,
    ):
        # Keep the legacy constructor arguments so main.py and older integrations stay compatible.
        self.user_repo = user_repo
        self.inventory_repo = inventory_repo
        self.item_template_repo = item_template_repo
        self.log_repo = log_repo
        self.buff_repo = buff_repo
        self.config = config or {}
        db_path = getattr(user_repo, "db_path", None)
        if adventure_repo is None and not db_path:
            raise ValueError("user_repo.db_path is required to create the deep-sea repository")
        self.adventure_repo = adventure_repo or SqliteDeepSeaRepository(db_path)

    def _zone_config(self, zone: str) -> Dict[str, Any]:
        key = self.ZONES[zone]["key"]
        fee = self.config.get("deep_sea_entry_fee_{}".format(key), self.ZONES[zone]["fee"])
        rounds = self.config.get("deep_sea_rounds_{}".format(key), self.ZONES[zone]["rounds"])
        multiplier = self.config.get("deep_sea_gold_cap_multiplier", 3)
        return {
            **self.ZONES[zone],
            "fee": max(1, int(fee)),
            "rounds": max(1, int(rounds)),
            "gold_cap_multiplier": max(1, int(multiplier)),
        }

    @staticmethod
    def _row_value(row: Any, key: str, default: Any = None) -> Any:
        if row is None:
            return default
        if isinstance(row, dict):
            return row.get(key, default)
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            return getattr(row, key, default)

    def _daily_usage(self, user: Any, today: str) -> Tuple[int, int]:
        limit = max(0, int(self.config.get("deep_sea_daily_limit", self.DEFAULT_DAILY_LIMIT)))
        attempts = int(self._row_value(user, "deep_sea_attempts_today", 0) or 0)
        last_date = self._row_value(user, "last_deep_sea_date")
        if last_date != today:
            attempts = 0
        return attempts, limit

    def _cleanup_legacy(self, user_id: str) -> bool:
        """Drop a pre-v2 buff session. Its rewards were already granted in the old system."""
        if not self.buff_repo:
            return False
        try:
            legacy = self.buff_repo.get_active_by_user_and_type(user_id, "DEEP_SEA_ADVENTURE")
            if not legacy:
                return False
            # Parse only for a useful log entry. Never re-issue legacy rewards.
            try:
                payload = json.loads(legacy.payload or "{}")
                logger.info(
                    "Cleaning legacy deep-sea session for %s (moves=%s); keeping previously granted assets",
                    user_id,
                    payload.get("moves", 0),
                )
            except (TypeError, ValueError):
                logger.info("Cleaning malformed legacy deep-sea session for %s", user_id)
            self.buff_repo.delete(legacy.id)
            return True
        except Exception as exc:
            logger.error("Failed to clean legacy deep-sea session for %s: %s", user_id, exc)
            return False

    @staticmethod
    def _legacy_note(cleaned: bool) -> str:
        if not cleaned:
            return ""
        return "旧版探险状态已安全结束；此前已到账的资产保留，本次不会重复发奖。\n"

    def _catalogs(self) -> Tuple[List[Any], List[Any], List[Any]]:
        fish_getter = getattr(self.item_template_repo, "get_all_fish", None)
        bait_getter = getattr(self.item_template_repo, "get_all_baits", None)
        item_getter = getattr(self.item_template_repo, "get_all", None)
        fish = list(fish_getter() or []) if fish_getter else []
        baits = list(bait_getter() or []) if bait_getter else []
        items = list(item_getter() or []) if item_getter else []
        return fish, baits, items

    @staticmethod
    def _template_value(template: Any, key: str, default: Any = None) -> Any:
        if isinstance(template, dict):
            return template.get(key, default)
        return getattr(template, key, default)

    def _safe_catalogs(self, zone: str) -> Tuple[List[Any], List[Any], List[Any]]:
        fish, baits, items = self._catalogs()
        fish_min, fish_max = {"浅海区": (1, 3), "深海区": (2, 4), "深渊区": (3, 5)}[zone]
        fish = [item for item in fish
                if not self._template_value(item, "is_event_only", False)
                and fish_min <= int(self._template_value(item, "rarity", 0)) <= fish_max]
        bait_max = {"浅海区": 3, "深海区": 4, "深渊区": 5}[zone]
        baits = [item for item in baits
                 if 0 < int(self._template_value(item, "bait_id", 0))
                 and 0 < int(self._template_value(item, "cost", 0)) <= 3000
                 and int(self._template_value(item, "rarity", 0)) <= bait_max]
        items = [item for item in items
                 if bool(self._template_value(item, "is_consumable", False))
                 and int(self._template_value(item, "item_id", 0)) > 0
                 and self._template_value(item, "effect_type") in ITEM_EFFECT_WHITELIST]
        return fish, baits, items

    def _new_state(self, user_id: str, zone: str, zone_config: Dict[str, Any]) -> Dict[str, Any]:
        fee = zone_config["fee"]
        cap = fee * zone_config["gold_cap_multiplier"]
        now = get_now().isoformat(timespec="seconds")
        return {
            "session_id": uuid.uuid4().hex,
            "user_id": str(user_id),
            "rules_version": 2,
            "zone": zone,
            "entry_fee": fee,
            "round": 0,
            "max_rounds": zone_config["rounds"],
            "oxygen": self.MAX_OXYGEN,
            "danger": 0,
            "injury_turns": 0,
            "buffs": [],
            "cargo": {"coins": 0, "fish": [], "baits": [], "items": [], "premium": 0},
            "pending_event": None,
            "last_event": None,
            "started_at": now,
            "status": "active",
            "version": 0,
            "gold_cap": cap,
            "total_value_cap": cap,
        }

    @staticmethod
    def _format_active_hint(state: Dict[str, Any]) -> str:
        if state.get("pending_settlement"):
            return "本次收获已保留，整理鱼塘后发送 /回头 领取；不会再次遭遇事件或扣除救援损失。"
        pending = state.get("pending_event")
        if pending:
            return "当前事件【{}】仍在等待选择，请发送 /探索 1 或 /探索 2。".format(pending.get("name", "未知事件"))
        return "你已有进行中的探险，请用 /探索 或 /回头继续。"

    def get_lobby(self, user_id: Optional[str] = None) -> str:
        lines = [
            "🌊【深海探险】短局探索，首次选择稳妥或冒险，后续自动推进；遇到事件选择时用 /探索 1 或 /探索 2。",
            "浅海区：{}金币，{}轮；深海区：{}金币，{}轮；深渊区：{}金币，{}轮。".format(
                self._zone_config("浅海区")["fee"], self._zone_config("浅海区")["rounds"],
                self._zone_config("深海区")["fee"], self._zone_config("深海区")["rounds"],
                self._zone_config("深渊区")["fee"], self._zone_config("深渊区")["rounds"],
            ),
            "进入：/深海 浅海、/深海 深海、/深海 深渊；首次选择：/探索 冒险 或 /探索 稳妥；事件选择：/探索 1 或 /探索 2；查询：/深海状态；结束：/回头。",
            "战利品仅在返航或结束时到账；救援会损失30%未保护战利品。每日默认最多3局。",
        ]
        if user_id is not None:
            legacy_cleaned = self._cleanup_legacy(str(user_id))
            if legacy_cleaned:
                lines.append("旧版探险状态已安全结束；此前资产已到账并保留，不会重复发奖。")
            try:
                with self.adventure_repo.transaction(str(user_id)) as tx:
                    active = tx.get_active()
                    user = tx.get_user()
                    today = get_today().isoformat()
                    attempts, limit = self._daily_usage(user, today)
                    lines.append("今日已用{} / {}局。".format(attempts, limit))
                    if active:
                        lines.append(self._format_active_hint(active))
            except Exception as exc:
                logger.error("Failed to read deep-sea lobby for %s: %s", user_id, exc)
        return "\n".join(lines)

    def start_adventure(self, user_id: str, zone: str) -> Dict[str, Any]:
        user_id = str(user_id)
        legacy_cleaned = self._cleanup_legacy(user_id)
        zone = self.ZONE_ALIASES.get(str(zone).strip())
        if zone is None:
            return {"success": False, "message": "❌ 请选择浅海、深海或深渊。"}
        zone_config = self._zone_config(zone)
        state = self._new_state(user_id, zone, zone_config)
        try:
            with self.adventure_repo.transaction(user_id) as tx:
                user = tx.get_user()
                if user is None:
                    return {"success": False, "message": "❌ 你还没有注册，请先使用 /注册。"}
                active = tx.get_active()
                if active:
                    return {"success": False, "message": "❌ " + self._format_active_hint(active)}
                attempts, limit = self._daily_usage(user, get_today().isoformat())
                if attempts >= limit:
                    return {"success": False, "message": "❌ 今日探险次数已用完（{}/{}）。".format(attempts, limit)}
                coins = int(self._row_value(user, "coins", 0) or 0)
                if coins < zone_config["fee"]:
                    return {"success": False, "message": "❌ 金币不足，进入{}需要{}金币。".format(zone, zone_config["fee"])}
                started = tx.start(state, zone_config["fee"], get_today().isoformat(), limit)
        except ValueError as exc:
            errors = {
                "active_session": "你已有进行中的探险，请先用 /探索 或 /回头处理。",
                "insufficient_funds": "金币不足，无法支付入场费。",
                "daily_limit": "今日探险次数已用完。",
                "user_not_found": "你还没有注册，请先使用 /注册。",
            }
            return {"success": False, "message": "❌ " + errors.get(str(exc), "无法开始探险，请稍后重试。")}
        except Exception as exc:
            logger.error("Failed to start deep-sea adventure for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 开局未完成，金币和次数没有扣除，请稍后重试。"}

        return {
            "success": True,
            "message": (
                "{}🌊 {}｜门票 {}｜氧气 100\n"
                "/探索 稳妥 或 /探索 冒险 开始，之后自动推进。\n"
                "遇到事件选 /探索 1 或 2，退出用 /回头。"
            ).format(self._legacy_note(legacy_cleaned), zone, started["entry_fee"]),
            "adventure": started,
        }

    def _load_active(self, tx: Any, user_id: str) -> Optional[Dict[str, Any]]:
        active = tx.get_active()
        if active is None:
            return None
        # Treat the database JSON as untrusted input before it reaches the event engine.
        if str(active.get("user_id")) != str(user_id) or int(active.get("rules_version", 0)) != 2:
            raise ValueError("invalid_session")
        if active.get("zone") not in self.ZONES:
            raise ValueError("invalid_session")
        return active

    @staticmethod
    def _has_buff(state: Dict[str, Any], buff: str) -> bool:
        return buff in (state.get("buffs") or [])

    def _rescue_loss(self, state: Dict[str, Any]) -> Dict[str, Any]:
        return apply_rescue_loss(state)

    def _validate_rewards(self, state: Dict[str, Any], catalogs: Tuple[List[Any], List[Any], List[Any]]) -> None:
        fish_catalog, bait_catalog, item_catalog = catalogs
        fish_by_id = {int(self._template_value(item, "fish_id", -1)): item for item in fish_catalog}
        bait_by_id = {int(self._template_value(item, "bait_id", -1)): item for item in bait_catalog}
        items_by_id = {
            int(self._template_value(item, "item_id", -1)): item for item in item_catalog
            if bool(self._template_value(item, "is_consumable", False))
            and int(self._template_value(item, "item_id", 0)) > 0
            and self._template_value(item, "effect_type") in ITEM_EFFECT_WHITELIST
        }
        cargo = state["cargo"]
        normalized_fish = []
        for item in cargo.get("fish", []):
            template = fish_by_id.get(int(item.get("fish_id", -1)))
            if not template:
                continue
            quantity = max(0, min(8, int(item.get("quantity", 0))))
            unit_value = max(0, int(self._template_value(template, "base_value", 0)))
            if quantity:
                normalized_fish.append({"fish_id": int(item["fish_id"]), "quantity": quantity,
                                        "unit_value": unit_value, "quality_level": 0})
        normalized_baits = []
        for item in cargo.get("baits", []):
            template = bait_by_id.get(int(item.get("bait_id", -1)))
            if template:
                quantity = max(0, min(12, int(item.get("quantity", 0))))
                if quantity:
                    normalized_baits.append({
                        "bait_id": int(item["bait_id"]), "quantity": quantity,
                        "unit_value": max(0, int(self._template_value(template, "cost", 0))),
                    })
        normalized_items = []
        for item in cargo.get("items", []):
            item_id = int(item.get("item_id", -1))
            if item_id in items_by_id:
                quantity = max(0, min(1, int(item.get("quantity", 0))))
                if quantity:
                    normalized_items.append({
                        "item_id": item_id, "quantity": quantity,
                        "unit_value": max(500, int(self._template_value(items_by_id[item_id], "cost", 0))),
                    })
        cargo["fish"] = normalized_fish[:8]
        cargo["baits"] = normalized_baits
        cargo["items"] = normalized_items[:2]
        cargo["coins"] = max(0, min(int(state.get("gold_cap", state["entry_fee"] * 3)), int(cargo.get("coins", 0))))
        cargo["premium"] = max(0, int(cargo.get("premium", 0)))

        # Premium currency is independent of the ordinary cargo budget.
        value = cargo_value(state, bait_catalog, item_catalog) - cargo["premium"] * 5000
        cap = int(state.get("total_value_cap", state["entry_fee"] * 3))
        if value > cap:
            cargo["coins"] = max(0, int(cargo["coins"]) - (value - cap))
            value = cargo_value(state, bait_catalog, item_catalog) - cargo["premium"] * 5000
        # A malformed/stale state can contain non-cash cargo above the cap. Trim
        # those assets deterministically so settlement can never exceed budget.
        for key in ("items", "baits", "fish"):
            for item in reversed(cargo[key]):
                unit_value = max(0, int(item.get("unit_value", 0)))
                while item["quantity"] > 0 and value > cap:
                    item["quantity"] -= 1
                    value -= unit_value
                if value <= cap:
                    break
            cargo[key][:] = [item for item in cargo[key] if int(item["quantity"]) > 0]
            if value <= cap:
                break

    def _status_line(self, state: Dict[str, Any]) -> str:
        zone = state["zone"]
        strategy = state.get("strategy")
        if strategy:
            zone += " · " + ("冒险" if strategy == "adventure" else "稳妥")
        danger = ("低", "中", "高", "极高")[max(0, min(3, int(state.get("danger", 0))))]
        cargo = state["cargo"]
        fish_count = sum(int(item["quantity"]) for item in cargo["fish"])
        bait_count = sum(int(item["quantity"]) for item in cargo["baits"])
        item_count = sum(int(item["quantity"]) for item in cargo["items"])
        buff_labels = {"shield": "护盾", "sonar": "声呐", "blessing": "祝福"}
        buffs = "、".join(buff_labels.get(item, item) for item in state.get("buffs", [])) or "无"
        result = (
            "🌊 {} · 第{}/{}轮\n氧气 {}｜风险 {}｜金币 {}\n"
            "鱼 {}｜饵 {}｜道具 {}｜高级货币： {}\n增益：{}"
        ).format(zone, state["round"], state["max_rounds"], state["oxygen"], danger,
                 cargo["coins"], fish_count, bait_count, item_count, cargo["premium"], buffs)
        if state.get("sonar_event_key") in EVENTS:
            result += "\n声呐已锁定下一轮：{}。".format(EVENTS[state["sonar_event_key"]]["name"])
        return result

    def _settlement_message(self, state: Dict[str, Any], settlement: Dict[str, Any], kind: str) -> str:
        cargo = state["cargo"]
        fish_count = sum(int(item["quantity"]) for item in cargo["fish"])
        bait_count = sum(int(item["quantity"]) for item in cargo["baits"])
        item_count = sum(int(item["quantity"]) for item in cargo["items"])
        fish_value = sum(int(item["unit_value"]) * int(item["quantity"]) for item in cargo["fish"])
        lines = [
            "{}【探险结算】".format({"completed": "🏆 自然完成", "returned": "🏃 返航", "rescued": "🛟 氧气耗尽，救援"}.get(kind, "🌊")),
            "门票 {}｜金币 +{}｜净收益 {:+}".format(
                settlement["entry_fee"], settlement["coins"], settlement["wallet_delta"]),
            "鱼 {}条（估值{}）｜饵 {}｜道具 {}｜高级货币： +{}".format(
                fish_count, fish_value, bait_count, item_count, settlement["premium"]),
        ]
        loss = state.get("rescue_loss")
        if kind == "rescued" and loss:
            if loss.get("protected"):
                lines.append("护盾抵挡了本次救援损失。")
            else:
                lines.append("救援损失：{}金币、{}条鱼、{}个鱼饵、{}件道具、{}高级货币。".format(
                    loss["coins"], loss["fish"], loss["baits"], loss["items"], loss["premium"]))
        if kind == "completed":
            actual = int(state.get("completion_reward_amount", 0))
            requested = int(state.get("completion_reward_requested", 0))
            suffix = "（受本局预算限制，原定{}）".format(requested) if actual < requested else ""
            lines.append("一次性通关奖励：{}金币{}。".format(actual, suffix))
        return "\n".join(lines)

    def _settle(self, tx: Any, state: Dict[str, Any], kind: str, catalogs: Tuple[List[Any], List[Any], List[Any]]) -> Dict[str, Any]:
        if kind == "completed":
            grant_completion_reward(state, catalogs[1], catalogs[2])
        self._validate_rewards(state, catalogs)
        rescued = kind == "rescued"
        if rescued:
            self._rescue_loss(state)
            state["status"] = "rescued"
        elif kind == "returned":
            state["status"] = "returned"
        else:
            state["status"] = "completed"
        try:
            settlement = tx.settle(state, rescued=rescued)
        except DeepSeaInventoryCapacityError as exc:
            frozen = tx.save_pending_settlement(state, kind)
            fish = exc.resources.get("fish", {})
            return {
                "success": False,
                "message": "❌ 鱼塘容量不足（可用{}格，需要{}格）。本次收获已保留；整理鱼塘后发送 /回头 领取，不会再次遭遇事件或扣除救援损失。".format(
                    fish.get("available", 0), fish.get("incoming", 0)),
                "adventure": frozen,
                "pending_settlement": frozen.get("pending_settlement"),
            }
        return {"success": True, "message": self._settlement_message(state, settlement, kind),
                "settlement": settlement, "net_profit": settlement["wallet_delta"]}

    def _retry_pending_settlement(self, tx: Any, active: Dict[str, Any]) -> Dict[str, Any]:
        pending = active.get("pending_settlement") or {}
        terminal_state = pending.get("state")
        kind = pending.get("kind")
        if not isinstance(terminal_state, dict) or kind not in ("completed", "returned", "rescued"):
            raise ValueError("invalid_pending_settlement")
        try:
            settlement = tx.settle(terminal_state, rescued=bool(pending.get("rescued")))
        except DeepSeaInventoryCapacityError as exc:
            fish = exc.resources.get("fish", {})
            return {
                "success": False,
                "message": "❌ 鱼塘容量仍不足（可用{}格，需要{}格）。本次收获已保留；整理鱼塘后发送 /回头 领取，不会再次遭遇事件或损失战利品。".format(
                    fish.get("available", 0), fish.get("incoming", 0)),
                "adventure": active,
                "pending_settlement": pending,
            }
        return {"success": True, "message": self._settlement_message(terminal_state, settlement, kind),
                "settlement": settlement, "net_profit": settlement["wallet_delta"]}

    def _prepare_sonar_notice(self, state: Dict[str, Any]) -> str:
        key = prepare_sonar_preview(state, random)
        if key:
            return "📡 声呐预警并锁定下一轮【{}】；下一次探索会进入该事件。\n".format(EVENTS[key]["name"])
        return ""

    @staticmethod
    def _continue_hint() -> str:
        return "\n探险会自动推进，遇到事件时选择 /探索 1 或 /探索 2，也可 /回头。"

    def _save(self, tx: Any, state: Dict[str, Any]) -> Dict[str, Any]:
        return tx.save(state)

    def _advance(self, tx: Any, state: Dict[str, Any], mode: str) -> Dict[str, Any]:
        catalogs = self._safe_catalogs(state["zone"])
        oxygen_cost, injury_cost = advance_round(state, mode)
        if state["oxygen"] <= 0:
            state["last_event"] = None
            result = self._settle(tx, state, "rescued", catalogs)
            result["message"] = "{}\n行动耗氧{}{}。\n{}".format(
                self._status_line(state), oxygen_cost,
                "（含受伤额外5）" if injury_cost else "", result["message"])
            return result

        state["pending_event"] = None
        event_key = state.pop("sonar_event_key", None)
        sonar_notice = ""
        if event_key:
            if self._has_buff(state, "sonar"):
                state["buffs"].remove("sonar")
            sonar_notice = "📡 声呐预警已兑现：进入预先锁定的【{}】。\n".format(EVENTS[event_key]["name"])
        else:
            # Old states may have a sonar buff without the newly persisted preview key.
            if self._has_buff(state, "sonar"):
                state["buffs"].remove("sonar")
                sonar_notice = "📡 声呐设备失去预先锁定记录，本轮按正常权重探索。\n"
            event_key = select_event(state)
        event_message = EVENTS[event_key]["name"] + "："
        if event_key in CHOICE_EVENTS:
            state["pending_event"] = make_pending_event(
                event_key, int(state.get("danger", 0)), int(state["entry_fee"]),
                int(state["cargo"]["coins"]), self._has_buff(state, "shield"),
            )
            state["last_mode"] = mode
            state = self._save(tx, state)
            options = state["pending_event"]["options"]
            event_message = "1. {}（{}）\n2. {}（{}）".format(
                options[0]["label"], options[0]["detail"], options[1]["label"], options[1]["detail"])
            message = "{}\n{}【{}】\n{}\n/探索 1 或 2 · /回头".format(
                self._status_line(state), sonar_notice, EVENTS[event_key]["name"], event_message)
            return {"success": True, "message": message, "adventure": state, "pending_event": state["pending_event"]}

        event_message = resolve_event(state, event_key, mode, rng=random, fish_catalog=catalogs[0],
                                      bait_catalog=catalogs[1], item_catalog=catalogs[2])
        state["pending_event"] = None
        self._validate_rewards(state, catalogs)
        state["last_mode"] = mode
        if state.get("force_retreat"):
            state.pop("force_retreat", None)
            result = self._settle(tx, state, "returned", catalogs)
            result["message"] = "{}\n{}⚓ {}\n{}".format(self._status_line(state), sonar_notice,
                                                            event_message, result["message"])
            return result
        if int(state["oxygen"]) <= 0:
            result = self._settle(tx, state, "rescued", catalogs)
            result["message"] = "{}\n{}⚓ {}\n{}".format(self._status_line(state), sonar_notice,
                                                            event_message, result["message"])
            return result
        if int(state["round"]) >= int(state["max_rounds"]):
            result = self._settle(tx, state, "completed", catalogs)
            result["message"] = "{}\n{}⚓ {}\n{}".format(self._status_line(state), sonar_notice,
                                                            event_message, result["message"])
            return result
        sonar_notice = self._prepare_sonar_notice(state) or sonar_notice
        saved = self._save(tx, state)
        message = "{}\n行动耗氧{}{}。\n{}⚓ {}".format(
            self._status_line(saved), oxygen_cost,
            "（含受伤额外5）" if injury_cost else "", sonar_notice, event_message)
        return {"success": True, "message": message + self._continue_hint(), "adventure": saved, "event": event_key}

    def _advance_until_choice(self, tx: Any, state: Dict[str, Any], mode: str) -> Dict[str, Any]:
        messages = []
        remaining = max(1, int(state["max_rounds"]) - int(state["round"]))
        for _ in range(remaining):
            result = self._advance(tx, state, mode)
            state = result.get("adventure")
            stopped = (not result["success"] or result.get("settlement") or not state
                       or state.get("pending_event") or state.get("pending_settlement"))
            if stopped:
                messages.append(result["message"])
                break
            # Summarize automatic rounds; show full state only at the next pause.
            detail = result["message"].split("⚓ ", 1)[-1].split(self._continue_hint(), 1)[0]
            messages.append("第{}轮：{}".format(state["round"], detail))
        result["message"] = "\n\n".join(messages)
        return result

    @staticmethod
    def _normalize_mode(mode: str) -> Optional[str]:
        text = str(mode or "safe").strip().lower()
        if text in ("safe", "稳妥", "稳妥探索"):
            return "safe"
        if text in ("adventure", "risk", "冒险", "冒险探索"):
            return "adventure"
        return None

    def explore(self, user_id: str, mode: Optional[str] = None) -> Dict[str, Any]:
        user_id = str(user_id)
        normalized = self._normalize_mode(mode) if mode is not None else None
        if mode is not None and normalized is None:
            return {"success": False, "message": "❌ 请使用 /探索 或 /探索 冒险。"}
        legacy_cleaned = self._cleanup_legacy(user_id)
        try:
            with self.adventure_repo.transaction(user_id) as tx:
                state = self._load_active(tx, user_id)
                if not state:
                    return {"success": False, "message": self._legacy_note(legacy_cleaned) + "❌ 当前没有进行中的探险，请先使用 /深海 浅海、深海或深渊。"}
                if state.get("pending_settlement"):
                    return self._retry_pending_settlement(tx, state)
                if state.get("pending_event"):
                    return {"success": False, "message": "❌ {} 请发送 /探索 1 或 /探索 2，或使用 /回头。".format(
                        self._format_active_hint(state))}
                selected = state.get("strategy")
                if selected is None and int(state.get("round", 0)) > 0:
                    selected = state.get("last_mode", "safe")
                if selected is None:
                    if normalized is None:
                        return {"success": False, "message": "请先用 /探索 冒险 或 /探索 稳妥 选择本局策略；之后自动推进，遇到事件再选择。"}
                    selected = normalized
                elif normalized is not None and normalized != selected:
                    label = "冒险" if selected == "adventure" else "稳妥"
                    return {"success": False, "message": "本局已选择{}策略，不能中途更换；直接 /探索 继续，或 /回头。".format(label)}
                state["strategy"] = selected
                return self._advance_until_choice(tx, state, selected)
        except DeepSeaVersionConflictError:
            return {"success": False, "message": "❌ 探险状态刚刚更新，请重新查看 /深海状态。"}
        except DeepSeaInventoryCapacityError as exc:
            return {"success": False, "message": "❌ 鱼塘容量不足（可用{}格，需要{}格），本次动作未保存，请先整理鱼塘再继续。".format(
                exc.resources["fish"]["available"], exc.resources["fish"]["incoming"])}
        except Exception as exc:
            logger.error("Deep-sea explore failed for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 本次探索未能保存，状态和奖励未变，请稍后重试。"}

    def choose(self, user_id: str, choice: str) -> Dict[str, Any]:
        user_id = str(user_id)
        choice = str(choice).strip()
        if choice not in ("1", "2"):
            return {"success": False, "message": "❌ 请发送 /探索 1 或 /探索 2。"}
        legacy_cleaned = self._cleanup_legacy(user_id)
        try:
            with self.adventure_repo.transaction(user_id) as tx:
                state = self._load_active(tx, user_id)
                if not state:
                    return {"success": False, "message": self._legacy_note(legacy_cleaned) + "❌ 当前没有等待选择的探险事件。"}
                pending = state.get("pending_event")
                if state.get("pending_settlement"):
                    return self._retry_pending_settlement(tx, state)
                if not pending:
                    return {"success": False, "message": "❌ 当前没有待选择事件；请查看 /深海状态。"}
                option_ids = {str(item["id"]) for item in pending.get("options", [])}
                if choice not in option_ids:
                    return {"success": False, "message": "❌ 当前事件没有这个选项，请重新查看 /深海状态。"}
                catalogs = self._safe_catalogs(state["zone"])
                event_key = pending["key"]
                mode = state.get("last_mode", "safe")
                event_message = resolve_event(state, event_key, mode, choice, rng=random,
                                              fish_catalog=catalogs[0], bait_catalog=catalogs[1],
                                              item_catalog=catalogs[2])
                state["pending_event"] = None
                self._validate_rewards(state, catalogs)
                if state.get("force_retreat"):
                    state.pop("force_retreat", None)
                    result = self._settle(tx, state, "returned", catalogs)
                    result["message"] = "{}\n⚓ {}\n{}".format(self._status_line(state), event_message, result["message"])
                    return result
                if int(state["oxygen"]) <= 0:
                    result = self._settle(tx, state, "rescued", catalogs)
                    result["message"] = "{}\n⚓ {}\n{}".format(self._status_line(state), event_message, result["message"])
                    return result
                if int(state["round"]) >= int(state["max_rounds"]):
                    result = self._settle(tx, state, "completed", catalogs)
                    result["message"] = "{}\n⚓ {}\n{}".format(self._status_line(state), event_message, result["message"])
                    return result
                sonar_notice = self._prepare_sonar_notice(state)
                saved = self._save(tx, state)
                result = self._advance_until_choice(tx, saved, state.get("strategy", mode))
                result["message"] = "⚓ {}{}\n\n{}".format(
                    event_message, "\n" + sonar_notice.rstrip() if sonar_notice else "", result["message"])
                return result

        except DeepSeaVersionConflictError:
            return {"success": False, "message": "❌ 探险状态刚刚更新，请重新查看 /深海状态。"}
        except DeepSeaInventoryCapacityError as exc:
            return {"success": False, "message": "❌ 鱼塘容量不足（可用{}格，需要{}格），本次选择未保存，请先整理鱼塘。".format(
                exc.resources["fish"]["available"], exc.resources["fish"]["incoming"])}
        except Exception as exc:
            logger.error("Deep-sea choice failed for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 选择未能保存，待选事件仍然保留，请稍后重试。"}

    def retreat(self, user_id: str) -> Dict[str, Any]:
        user_id = str(user_id)
        legacy_cleaned = self._cleanup_legacy(user_id)
        try:
            with self.adventure_repo.transaction(user_id) as tx:
                state = self._load_active(tx, user_id)
                if not state:
                    return {"success": False, "message": self._legacy_note(legacy_cleaned) + "❌ 当前没有进行中的探险。"}
                if state.get("pending_settlement"):
                    return self._retry_pending_settlement(tx, state)
                catalogs = self._safe_catalogs(state["zone"])
                state["pending_event"] = None
                return self._settle(tx, state, "returned", catalogs)
        except DeepSeaVersionConflictError:
            return {"success": False, "message": "❌ 探险状态刚刚更新，请重新查看 /深海状态。"}
        except DeepSeaInventoryCapacityError as exc:
            return {"success": False, "message": "❌ 鱼塘容量不足（可用{}格，需要{}格），探险保持进行中；整理鱼塘后再返航。".format(
                exc.resources["fish"]["available"], exc.resources["fish"]["incoming"])}
        except Exception as exc:
            logger.error("Deep-sea retreat failed for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 返航结算未完成，战利品和状态未变，请稍后重试。"}

    def get_status(self, user_id: str) -> Dict[str, Any]:
        user_id = str(user_id)
        legacy_cleaned = self._cleanup_legacy(user_id)
        try:
            with self.adventure_repo.transaction(user_id) as tx:
                state = self._load_active(tx, user_id)
                if not state:
                    return {"success": False, "message": self._legacy_note(legacy_cleaned) + "❌ 当前没有进行中的探险，请先使用 /深海 浅海、深海或深渊。"}
                message = self._legacy_note(legacy_cleaned) + self._status_line(state)
                if state.get("pending_settlement"):
                    pending_settlement = state["pending_settlement"]
                    terminal_state = pending_settlement.get("state", {})
                    message += "\n本次{}的收获已保留，但鱼塘放不下。整理鱼塘后发送 /回头 领取。".format(
                        {"completed": "自然完成", "returned": "返航", "rescued": "救援"}.get(
                            pending_settlement.get("kind"), "探险"))
                    return {"success": True, "message": message, "adventure": state,
                            "terminal_state": terminal_state}
                pending = state.get("pending_event")
                if pending:
                    message += "\n待选事件：{}。发送 /探索 1 或 /探索 2，也可 /回头。".format(pending.get("name", "未知"))
                else:
                    if state.get("strategy") or int(state.get("round", 0)) > 0:
                        message += self._continue_hint()
                    else:
                        message += "\n首次用 /探索 冒险 或 /探索 稳妥 选择本局策略。"
                return {"success": True, "message": message, "adventure": state}
        except Exception as exc:
            logger.error("Deep-sea status failed for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 暂时无法读取探险状态，请稍后重试。"}
