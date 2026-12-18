"""Facade for rules-v3 deep-sea exploration and persisted v2 cleanup."""

from __future__ import annotations

import math
import uuid
from decimal import Decimal, ROUND_CEILING
from typing import Any, Dict, List, Optional, Tuple

from astrbot.api import logger

from ..repositories.sqlite_deep_sea_repo import (
    DeepSeaInventoryCapacityError,
    DeepSeaVersionConflictError,
    SqliteDeepSeaRepository,
)
from ..utils import get_now, get_today
from .deep_sea_hextech import build_deep_sea_snapshot
from . import deep_sea_map as rules
from .deep_sea_events import ITEM_EFFECT_WHITELIST
from .deep_sea_legacy_service import DeepSeaLegacyService


class DeepSeaService:
    """Run v3 direction-based maps and dispatch active v2 sessions safely."""

    ZONES = {
        "浅海区": {"key": "shallow", "fee": 10000, "description": "阳光斑斓，补给充足，适合熟悉探索。"},
        "深海区": {"key": "deep", "fee": 55000, "description": "光线渐暗，奖励和危险都更高。"},
        "深渊区": {"key": "abyss", "fee": 100000, "description": "高波动海域，深海之主潜伏在更深处。"},
    }
    ZONE_ALIASES = {
        "浅海": "浅海区", "浅海区": "浅海区",
        "深海": "深海区", "深海区": "深海区",
        "深渊": "深渊区", "深渊区": "深渊区",
    }
    DEFAULT_DAILY_LIMIT = 3
    DIRECTIONS = ("左游", "右游", "下潜", "上浮")

    def __init__(
        self,
        user_repo: Any,
        inventory_repo: Any,
        item_template_repo: Any,
        log_repo: Any,
        buff_repo: Any,
        config: Dict[str, Any],
        adventure_repo: Any = None,
        hextech_service: Any = None,
    ):
        # Retain the old constructor contract for existing plugin wiring.
        self.hextech_service = hextech_service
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
        self.legacy_service = DeepSeaLegacyService(
            user_repo, inventory_repo, item_template_repo, log_repo, buff_repo,
            self.config, adventure_repo=self.adventure_repo,
        )

    @staticmethod
    def _row_value(row: Any, key: str, default: Any = None) -> Any:
        return DeepSeaLegacyService._row_value(row, key, default)

    def _zone_config(self, zone: str) -> Dict[str, Any]:
        spec = self.ZONES[zone]
        fee = self.config.get("deep_sea_entry_fee_{}".format(spec["key"]), spec["fee"])
        return {**spec, "fee": max(1, int(fee))}

    def _rule_config(self) -> Dict[str, Any]:
        def integer(key: str, default: int, minimum: int = 0) -> int:
            try:
                return max(minimum, int(self.config.get(key, default)))
            except (TypeError, ValueError):
                return default

        try:
            ratio = float(self.config.get("deep_sea_base_reward_ratio", 0.2))
        except (TypeError, ValueError):
            ratio = 0.2
        if not math.isfinite(ratio):
            ratio = 0.2
        ratio = min(1.0, max(0.01, ratio))
        return {
            "oxygen_cost_horizontal": integer("deep_sea_oxygen_cost_horizontal", 6),
            "oxygen_cost_down": integer("deep_sea_oxygen_cost_down", 14),
            "oxygen_cost_up": integer("deep_sea_oxygen_cost_up", 8),
            "oxygen_supply_amount": integer("deep_sea_oxygen_supply_amount", 20),
            "base_reward_ratio": ratio,
        }

    def _daily_usage(self, user: Any, today: str) -> Tuple[int, int]:
        return self.legacy_service._daily_usage(user, today)

    def _new_state(self, user_id: str, zone: str, zone_config: Dict[str, Any]) -> Dict[str, Any]:
        cfg = self._rule_config()
        state = rules.create_map(
            zone,
            session_id=uuid.uuid4().hex,
            entry_fee=zone_config["fee"],
        )
        state["config"].update({
            "entry_fee": zone_config["fee"],
            "base_reward_ratio": cfg["base_reward_ratio"],
            "oxygen_cost_horizontal": cfg["oxygen_cost_horizontal"],
            "oxygen_cost_down": cfg["oxygen_cost_down"],
            "oxygen_cost_up": cfg["oxygen_cost_up"],
            "oxygen_supply_amount": cfg["oxygen_supply_amount"],
        })
        state.update({
            "user_id": str(user_id),
            "movement_version": 2,
            "max_actions": len(state["cells"]) - 1,
            "entry_fee": zone_config["fee"],
            "started_at": get_now().isoformat(timespec="seconds"),
            "version": 0,
            "entry_fee_refund": 0,
        })
        return state

    @staticmethod
    def _oxygen_alert(state: Dict[str, Any]) -> str:
        oxygen = int(state.get("oxygen", 0))
        if oxygen <= 0 or state.get("status") == "rescued":
            return "🛟 氧气耗尽，救援队已将你带回。\n"
        if oxygen < 20:
            return "🚨 氧气不足！剩余{}，请寻找补给或 /回头结算。\n".format(oxygen)
        return ""

    @staticmethod
    def _cargo_counts(state: Dict[str, Any]) -> Dict[str, int]:
        cargo = state.get("cargo") or {}
        return {
            "fish": sum(max(0, int(item.get("quantity", 1))) for item in cargo.get("fish", [])),
            "baits": sum(max(0, int(item.get("quantity", 1))) for item in cargo.get("baits", [])),
            "items": sum(max(0, int(item.get("quantity", 1))) for item in cargo.get("items", [])),
            "premium": max(0, int(cargo.get("premium", 0))),
        }

    @staticmethod
    def _new_site_count(state: Dict[str, Any]) -> int:
        return max(0, len(set(state.get("visited", [])) - {"0,2"}))

    def _projected_net(self, state: Dict[str, Any]) -> int:
        cargo = state.get("cargo") or {}
        return (
            int(state.get("base_coins", 0))
            + int(cargo.get("coins", 0))
            + int(state.get("entry_fee_refund", 0))
            - int(state.get("entry_fee", 0))
        )

    @staticmethod
    def _exploration_limit(state: Dict[str, Any]) -> int:
        if int(state.get("movement_version", 1)) >= 2:
            return len(state["cells"]) - 1
        return int(state.get("max_actions", rules.MAX_MOVES))

    def _break_even_hint(self, ratio: Any = None, max_sites: Optional[int] = None) -> str:
        if ratio is None:
            ratio = self._rule_config()["base_reward_ratio"]
        if max_sites is None:
            max_sites = rules.MAP_SIZE ** 2 - 1
        ratio_decimal = Decimal(str(ratio))
        sites = int((Decimal(1) / ratio_decimal).to_integral_value(rounding=ROUND_CEILING))
        if sites > max_sites:
            return "需探索{}个新地点才能覆盖门票，本局最多可探索{}个新地点。".format(sites, max_sites)
        return "探索{}个新地点可覆盖门票。".format(sites)

    def _preview_line(self, state: Dict[str, Any]) -> str:
        previews = rules.preview(state)
        pieces: List[str] = []
        for direction in self.DIRECTIONS:
            info = previews.get(direction)
            if not info:
                if int(state.get("movement_version", 1)) >= 2:
                    pieces.append("{}：已到地图边界".format(direction))
                continue
            if not info.get("available", True):
                pieces.append("{}：该方向已全部探索".format(direction))
                continue
            label = "已探索" if info["already_visited"] else info["name"]
            if info.get("requires_confirmation") and not info["already_visited"]:
                label += "⚠️"
            if info.get("skipped"):
                label += "（跳过{}个已探索地点）".format(info["skipped"])
            pieces.append("{}（{}点氧气）：{}".format(direction, info["oxygen_cost"], label))
        text = "可选方向：\n" + "\n".join(pieces)
        if previews and not any(info.get("available", True) for info in previews.values()):
            text += "\n\n🧭 上下左右均无可直达的新地点，可发送 /回头 结算本次探险。"
        sonar = self._sonar_preview(state)
        if sonar:
            text += "\n\n声呐揭示：\n" + "\n".join(
                "第{}层第{}列 {}{}".format(
                    int(item["position"][0]) + 1,
                    int(item["position"][1]) + 1,
                    item.get("name", "未知地点"),
                    "（已探索）" if item.get("already_visited") else "",
                )
                for item in sonar
            )
        return text

    @staticmethod
    def _sonar_preview(state: Dict[str, Any]) -> List[Dict[str, Any]]:
        if not hasattr(rules, "sonar_preview"):
            return []
        allowed = ("position", "name", "event_key", "dangerous", "already_visited")
        return [
            {key: item[key] for key in allowed if key in item}
            for item in rules.sonar_preview(state)[:2]
            if isinstance(item, dict) and "position" in item
        ]

    def _status_message(self, state: Dict[str, Any], oxygen_cost: Optional[int] = None) -> str:
        if state.get("pending_settlement"):
            pending = state["pending_settlement"]
            status_name = {"completed": "完成", "returned": "返航", "rescued": "救援"}.get(
                pending.get("kind"), "探险结束")
            return (
                "本次{}的收获已保留，但鱼塘放不下。整理鱼塘后发送 /回头 领取，不会重复发奖。"
            ).format(status_name)
        counts = self._cargo_counts(state)
        row, col = map(int, state.get("position", [0, 2]))
        oxygen_label = "氧气：{}/{}".format(int(state.get("oxygen", 0)),
            state.get("hextech_snapshot", {}).get("oxygen_max", 100))
        if oxygen_cost is not None:
            oxygen_label += "（本步-{}）".format(int(oxygen_cost))
        lines = [
            "🌊 {} · 第{}层第{}列\n{}",
            "\n本局净金币：{:+}\n基础打捞：+{}\n鱼：{}条　鱼饵：{}个　道具：{}件\n高级货币：{}",
        ]
        text = "\n".join(lines).format(
            state.get("zone", "深海"), row + 1, col + 1, oxygen_label,
            self._projected_net(state), int(state.get("base_coins", 0)),
            counts["fish"], counts["baits"], counts["items"], counts["premium"],
        )
        hint = self._hextech_hint(state)
        if hint:
            text += "\n\n" + hint
        text += "\n\n" + self._preview_line(state)
        if int(state.get("rules_version", 0)) == 3:
            ratio = (state.get("config") or {}).get("base_reward_ratio", 0.2)
            text += "\n\n基础打捞比例：{:.0%}，{}".format(
                float(ratio), self._break_even_hint(ratio, self._exploration_limit(state)))
            buffs = state.get("buffs") or []
            if buffs:
                text += "\n被动效果：" + "、".join(self._buff_display_name(buff) for buff in buffs)
        text += "\n\n发送方向指令移动，/回头结算"
        return text

    @staticmethod
    def _buff_display_name(buff: Any) -> str:
        labels = {"shield": "护盾（抵挡一次危险）", "sonar": "声呐", "blessing": "祝福"}
        if isinstance(buff, dict):
            key = buff.get("key") or buff.get("type") or buff.get("name")
        else:
            key = buff
        return labels.get(str(key), str(key))

    @staticmethod
    def _hextech_hint(state):
        snapshot = state.get("hextech_snapshot", {})
        if not snapshot.get("sources"):
            return ""
        runtime = state.get("hextech_runtime", {})
        lines = ["本局海克斯：" + "、".join(snapshot["sources"])]
        if snapshot.get("coin_bonus"):
            lines.append("额外金币加成：+{:.0%}".format(snapshot["coin_bonus"]))
        if snapshot.get("extra_oxygen"):
            lines.append("初始氧气与上限：+{}".format(snapshot["extra_oxygen"]))
        if snapshot.get("rescue_loss_percent", 10) < 10:
            lines.append("救援损失：额外金币和鱼的{}%".format(snapshot["rescue_loss_percent"]))
        if snapshot.get("emergency_oxygen"):
            lines.append("应急补氧：+{}，剩余{}次".format(
                snapshot["emergency_oxygen"], 0 if runtime.get("oxygen_used") else 1))
        if snapshot.get("premium_limit"):
            lines.append("秘藏额外高级货币：{}/{}（新地点触发概率{:.0%}）".format(
                runtime.get("premium_granted", 0), snapshot["premium_limit"],
                snapshot["premium_chance"]))
        return "\n".join(lines)

    @classmethod
    def _public_state(cls, state: Dict[str, Any]) -> Dict[str, Any]:
        """Return a public snapshot without undiscovered map cells or seeds."""
        keys = (
            "session_id", "user_id", "rules_version", "movement_version", "zone", "entry_fee", "position",
            "oxygen", "actions", "max_actions", "base_coins", "cargo", "status", "version",
            "pending_target", "pending_settlement", "started_at", "entry_fee_refund",
            "buffs", "sonar_revealed", "hextech_snapshot", "hextech_runtime",
        )
        result = {key: state[key] for key in keys if key in state and key != "pending_settlement"}
        if int(state.get("movement_version", 1)) >= 2:
            result["max_actions"] = cls._exploration_limit(state)
        pending = state.get("pending_settlement")
        if isinstance(pending, dict):
            result["pending_settlement"] = {
                "kind": pending.get("kind"),
                "rescued": bool(pending.get("rescued")),
            }
        if "cells" in state:
            result["sonar_preview"] = DeepSeaService._sonar_preview(state)
        return result

    def _safe_catalogs(self, zone: str) -> Tuple[List[Any], List[Any], List[Any]]:
        return self.legacy_service._safe_catalogs(zone)

    @staticmethod
    def _step_summary(result: Dict[str, Any]) -> str:
        rewards = result.get("rewards") or {}
        detail = rewards.get("message") or "移动完成。"
        if result.get("skipped"):
            detail = "已跳过{}个已探索地点，直达{}。\n{}".format(
                result["skipped"], result["event"]["name"], detail)
        return "{}\n本步基础打捞 +{}金币。".format(
            detail, int(rewards.get("base_coins", 0)))

    def _validate_rewards(self, state: Dict[str, Any], catalogs: Tuple[List[Any], List[Any], List[Any]]) -> None:
        fish_catalog, bait_catalog, item_catalog = catalogs
        fish_by_id = {
            int(self.legacy_service._template_value(row, "fish_id", -1)): row
            for row in fish_catalog
        }
        bait_by_id = {
            int(self.legacy_service._template_value(row, "bait_id", -1)): row
            for row in bait_catalog
        }
        valid_items = {
            int(self.legacy_service._template_value(row, "item_id", -1)): row
            for row in item_catalog
            if bool(self.legacy_service._template_value(row, "is_consumable", False))
            and self.legacy_service._template_value(row, "effect_type")
            in ITEM_EFFECT_WHITELIST
        }
        cargo = state.get("cargo")
        if not isinstance(cargo, dict):
            raise ValueError("invalid_state:cargo")
        normalized_fish = []
        for item in cargo.get("fish", []):
            if not isinstance(item, dict):
                continue
            fish_id = int(item.get("fish_id", -1))
            template = fish_by_id.get(fish_id)
            quantity = max(0, int(item.get("quantity", 0)))
            if template is not None and fish_id > 0 and quantity:
                normalized_fish.append({
                    "fish_id": fish_id,
                    "quantity": quantity,
                    "unit_value": max(0, int(self.legacy_service._template_value(template, "base_value", 0))),
                    "quality_level": 0,
                })
        normalized_baits = []
        for item in cargo.get("baits", []):
            if not isinstance(item, dict):
                continue
            bait_id = int(item.get("bait_id", -1))
            template = bait_by_id.get(bait_id)
            quantity = max(0, int(item.get("quantity", 0)))
            if template is not None and bait_id > 0 and quantity:
                normalized_baits.append({"bait_id": bait_id, "quantity": quantity})
        normalized_items = []
        for item in cargo.get("items", []):
            if not isinstance(item, dict):
                continue
            item_id = int(item.get("item_id", -1))
            quantity = max(0, int(item.get("quantity", 0)))
            if item_id in valid_items and quantity:
                normalized_items.append({"item_id": item_id, "quantity": quantity})
        cargo["fish"] = normalized_fish
        cargo["baits"] = normalized_baits
        cargo["items"] = normalized_items
        cargo["coins"] = max(0, int(cargo.get("coins", 0)))
        cargo["premium"] = max(0, int(cargo.get("premium", 0)))
        state["base_coins"] = max(0, int(state.get("base_coins", 0)))

    def _format_active_hint(self, state: Dict[str, Any]) -> str:
        if state.get("rules_version") == 2:
            if state.get("pending_settlement"):
                return "旧版结算已冻结；整理鱼塘后发送 /回头领取。"
            return "这是旧版探险，请用 /探索 完成或用 /回头领取结算。"
        if state.get("pending_settlement"):
            return "结算已冻结；整理鱼塘后发送 /回头重试领取。"
        return "你已有进行中的探险，请继续使用左游、右游、下潜、上浮，或发送 /回头结算。"

    def get_lobby(self, user_id: Optional[str] = None) -> str:
        ratio = self._rule_config()["base_reward_ratio"]
        lines = [
            "🌊【深海探险】亲自选择方向，沿直线跳过已探索地点；每个新地点只探索和领取一次。新规则在新开局生效。",
            "浅海区：{}金币；深海区：{}金币；深渊区：{}金币。".format(
                self._zone_config("浅海区")["fee"], self._zone_config("深海区")["fee"],
                self._zone_config("深渊区")["fee"]),
            "左右游耗氧{}，下潜{}，上浮{}；状态查询不耗资源。".format(
                self._rule_config()["oxygen_cost_horizontal"], self._rule_config()["oxygen_cost_down"],
                self._rule_config()["oxygen_cost_up"]),
            "基础打捞按新地点的门票比例{:.0%}累计；{}回头时显示本局净金币。".format(
                ratio, self._break_even_hint()),
            "进入：/深海 浅海、/深海 深海、/深海 深渊；移动：/左游 /右游 /下潜 /上浮；查看：/深海状态；结束：/回头。",
        ]
        if user_id is None:
            return "\n".join(lines)
        try:
            with self.adventure_repo.transaction(str(user_id)) as tx:
                user = tx.get_user()
                if user is None:
                    lines.append("你还没有注册，请先使用 /注册。")
                    return "\n".join(lines)
                today = get_today().isoformat()
                attempts, limit = self._daily_usage(user, today)
                lines.append("今日已用{} / {}局。".format(attempts, limit))
                active = tx.get_active()
                if active:
                    if int(active.get("rules_version", 0)) == 3:
                        active_ratio = (active.get("config") or {}).get(
                            "base_reward_ratio", ratio)
                        lines[3] = (
                            "基础打捞按新地点的门票比例{:.0%}累计；{}回头时显示本局净金币。"
                        ).format(
                            float(active_ratio),
                            self._break_even_hint(active_ratio, self._exploration_limit(active)),
                        )
                    lines.append(self._format_active_hint(active))
        except Exception as exc:
            logger.error("Failed to read deep-sea lobby for %s: %s", user_id, exc)
        return "\n".join(lines)

    def _active_rules_version(self, user_id: str) -> Optional[int]:
        with self.adventure_repo.transaction(user_id) as tx:
            state = tx.get_active()
            return int(state.get("rules_version", 0)) if state else None

    def _cleanup_orphan_legacy_buff(self, user_id: str) -> bool:
        # A pre-session-table buff already paid its rewards when the old system
        # ran. The legacy service only deletes that stale marker; it never pays it.
        return self.legacy_service._cleanup_legacy(user_id)

    def start_adventure(self, user_id: str, zone: str) -> Dict[str, Any]:
        user_id = str(user_id)
        zone = self.ZONE_ALIASES.get(str(zone).strip())
        if zone is None:
            return {"success": False, "message": "❌ 请选择浅海、深海或深渊。"}
        legacy_cleaned = False
        try:
            if self._active_rules_version(user_id) is None:
                legacy_cleaned = self._cleanup_orphan_legacy_buff(user_id)
            zone_config = self._zone_config(zone)
            state = self._new_state(user_id, zone, zone_config)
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
                if self.hextech_service is not None:
                    card = self.hextech_service.get_selected_card_in_transaction(user_id, tx.conn)
                    state["hextech_snapshot"] = build_deep_sea_snapshot(card)
                    if card and getattr(self.hextech_service, "stats_enabled", False) is True:
                        state["hextech_snapshot"]["stats_card"] = {
                            k: card[k] for k in ("tier", "balance_version", "gift_ids", "segment") if k in card
                        }
                    state["hextech_runtime"] = {"oxygen_used": False, "premium_granted": 0}
                    state["oxygen"] = state["hextech_snapshot"]["oxygen_max"]
                started = tx.start(state, zone_config["fee"], get_today().isoformat(), limit)
        except ValueError as exc:
            errors = {
                "active_session": "你已有进行中的探险，请先处理当前会话。",
                "insufficient_funds": "金币不足，无法支付入场费。",
                "daily_limit": "今日探险次数已用完。",
                "user_not_found": "你还没有注册，请先使用 /注册。",
            }
            return {"success": False, "message": "❌ " + errors.get(str(exc), "无法开始探险，请稍后重试。")}
        except Exception as exc:
            logger.error("Failed to start v3 deep-sea adventure for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 开局未完成，金币和次数没有扣除，请稍后重试。"}

        note = self.legacy_service._legacy_note(legacy_cleaned)
        start_ratio = float((started.get("config") or {}).get("base_reward_ratio", 0.2))
        return {
            "success": True,
            "message": (
                "{}🌊 {}\n门票：{}金币\n氧气：{}\n{}\n"
                "基础打捞比例：{:.0%}，{}\n\n"
                "{}\n\n发送方向指令移动，/回头结算"
            ).format(
                note, zone, started["entry_fee"], started["oxygen"],
                self._hextech_hint(started), start_ratio,
                self._break_even_hint(start_ratio, self._exploration_limit(started)),
                self._preview_line(started),
            ),
            "adventure": self._public_state(started),
        }

    def _settlement_message(self, state: Dict[str, Any], settlement: Dict[str, Any], kind: str) -> str:
        counts = self._cargo_counts(state)
        labels = {"returned": "🏃 回头结算", "rescued": "🛟 氧气耗尽，救援结算",
                  "completed": "🏆 探险结束（已探索全部地点）"}
        refund = int(settlement.get("entry_fee_refund", 0))
        text = "{}\n\n门票：{}金币\n基础打捞：+{}金币\n额外金币：+{}\n净金币：{:+}".format(
            labels.get(kind, "🌊 探险结算"), settlement["entry_fee"],
            settlement.get("base_coins", 0), settlement.get("extra_coins", settlement.get("coins", 0)),
            settlement["wallet_delta"],
        )
        if refund:
            text += "\n未移动，门票已退还{}金币；本次探险次数仍计入今日次数。".format(refund)
        text += "\n\n鱼：{}条　鱼饵：{}个　道具：{}件\n高级货币：+{}".format(
            counts["fish"], counts["baits"], counts["items"], counts["premium"])
        if kind == "rescued":
            loss = state.get("rescue_loss") or {}
            text += "\n救援损失额外战利品：金币{}、鱼{}条；基础打捞和高级货币保留。".format(
                int(loss.get("coins", 0)), int(loss.get("fish", 0)))
        return text

    def _record_hextech(self, tx, state, settlement):
        snapshot = state.get("hextech_snapshot", {})
        if not snapshot.get("sources") or getattr(self.hextech_service, "stats_enabled", False) is not True:
            return
        from .hextech_stats_service import record
        from .deep_sea_map import abyss_bonus
        record(self, tx.conn, state["user_id"], "深海", {
            "eligible": 1, "bonus": abyss_bonus(state, settlement.get("rescued")),
            "premium": state.get("hextech_runtime", {}).get("premium_granted", 0),
        }, zone=state["zone"], event=state["session_id"], source="玩法", effect="深海",
           card=snapshot.get("stats_card"))

    def _settle(self, tx: Any, state: Dict[str, Any], kind: str) -> Dict[str, Any]:
        state["status"] = kind
        state["entry_fee_refund"] = (
            int(state["entry_fee"]) if kind == "returned" and int(state.get("actions", 0)) == 0 else 0
        )
        catalogs = self._safe_catalogs(state["zone"])
        self._validate_rewards(state, catalogs)
        try:
            settlement = tx.settle(state, rescued=kind == "rescued")
            self._record_hextech(tx, state, settlement)
        except DeepSeaInventoryCapacityError as exc:
            frozen = tx.save_pending_settlement(state, kind)
            fish = exc.resources.get("fish", {})
            return {
                "success": False,
                "message": "❌ 鱼塘容量不足（可用{}格，需要{}格）。本次收获已保留；整理鱼塘后发送 /回头 领取，不会重新抽取或重复发奖。".format(
                    fish.get("available", 0), fish.get("incoming", 0)),
                "adventure": self._public_state(frozen),
                "pending_settlement": frozen.get("pending_settlement"),
            }
        return {
            "success": True,
            "message": self._settlement_message(state, settlement, kind),
            "settlement": settlement,
            "net_profit": settlement["wallet_delta"],
        }

    def _retry_pending_settlement(self, tx: Any, active: Dict[str, Any]) -> Dict[str, Any]:
        pending = active.get("pending_settlement") or {}
        terminal_state = pending.get("state")
        kind = pending.get("kind")
        if not isinstance(terminal_state, dict) or kind not in ("completed", "returned", "rescued"):
            raise ValueError("invalid_pending_settlement")
        try:
            settlement = tx.settle(terminal_state, rescued=bool(pending.get("rescued")))
            self._record_hextech(tx, terminal_state, settlement)
        except DeepSeaInventoryCapacityError as exc:
            fish = exc.resources.get("fish", {})
            return {
                "success": False,
                "message": "❌ 鱼塘容量仍不足（可用{}格，需要{}格）。奖励保持冻结；整理鱼塘后再次 /回头。".format(
                    fish.get("available", 0), fish.get("incoming", 0)),
                "adventure": self._public_state(active),
            }
        return {
            "success": True,
            "message": self._settlement_message(terminal_state, settlement, kind),
            "settlement": settlement,
            "net_profit": settlement["wallet_delta"],
        }

    def move(self, user_id: str, direction: str) -> Dict[str, Any]:
        user_id = str(user_id)
        direction = str(direction).strip()
        if direction not in self.DIRECTIONS:
            return {"success": False, "message": "❌ 请选择左游、右游、下潜或上浮。"}
        try:
            with self.adventure_repo.transaction(user_id) as tx:
                state = tx.get_active()
                if state is None:
                    return {"success": False, "message": "❌ 当前没有进行中的探险，请先使用 /深海 浅海、深海或深渊。"}
                if int(state.get("rules_version", 0)) != 3:
                    return {"success": False, "message": "❌ 这是旧版探险，请用 /探索 继续，或 /回头结束旧局。"}
                if state.get("pending_settlement"):
                    return self._retry_pending_settlement(tx, state)

                catalogs = self._safe_catalogs(state["zone"])
                pending = state.get("pending_target") or {}
                confirmed = pending.get("direction") == direction
                result = rules.move(state, direction, catalogs=catalogs, confirmed=confirmed)
                next_state = result["state"]
                if result.get("requires_confirmation"):
                    saved = tx.save(next_state)
                    message = result.get("message", "请再次发送同方向确认高风险移动。")
                    alert = self._oxygen_alert(state)
                    if alert and not message.startswith(alert.strip()):
                        message = alert + message
                    return {
                        "success": False,
                        "message": message + "\n" + self._preview_line(saved),
                        "adventure": self._public_state(saved),
                        "requires_confirmation": True,
                    }
                if not result["success"] and not result.get("auto_return"):
                    if next_state.get("pending_target") != state.get("pending_target"):
                        state = tx.save(next_state)
                    body = result.get("message", "本次移动未执行。")
                    alert = self._oxygen_alert(state)
                    cost = rules.preview(state).get(direction, {}).get("oxygen_cost")
                    if cost is not None and int(state.get("oxygen", 0)) < int(cost):
                        body = "氧气不足以移动{}，该方向需要{}氧气，当前剩余{}。".format(
                            direction, cost, int(state.get("oxygen", 0)))
                    elif alert and body.startswith(alert.strip()):
                        body = body[len(alert.strip()):].lstrip("\n")
                    return {
                        "success": False,
                        "message": alert + body + "\n\n" + self._status_message(state),
                        "adventure": self._public_state(state),
                    }

                if result.get("auto_rescue"):
                    next_state["rescue_loss"] = result.get("rescue_loss") or (
                        (result.get("rewards") or {}).get("rescue_loss") or {}
                    )
                    kind = "rescued"
                elif result.get("auto_complete"):
                    kind = "completed"
                elif result.get("auto_return") or next_state.get("status") == "returned":
                    kind = "returned"
                else:
                    kind = None
                if kind:
                    outcome = self._settle(tx, next_state, kind)
                    body = self._step_summary(result) if result["success"] else result["message"]
                    if result["success"] and result.get("auto_return"):
                        body += "\n已达到旧版移动上限，自动返航。"
                    alert = self._oxygen_alert(next_state)
                    if not result.get("auto_rescue"):
                        cost = result.get("oxygen_cost", 0)
                        body += "\n氧气剩余{}（本步-{}）".format(
                            int(next_state.get("oxygen", 0)), int(cost or 0))
                    settlement_message = outcome["message"]
                    if result.get("auto_rescue"):
                        settlement_message = settlement_message.replace(
                            "🛟 氧气耗尽，救援结算", "本局救援结算", 1)
                    outcome["message"] = alert + body + "\n" + settlement_message
                    return outcome

                saved = tx.save(next_state)
                body = self._step_summary(result)
                alert = self._oxygen_alert(saved)
                cost = result.get("oxygen_cost", 0)
                return {
                    "success": True,
                    "message": alert + body + "\n\n" + self._status_message(saved, cost),
                    "adventure": self._public_state(saved),
                    "event": {
                        key: result["event"][key]
                        for key in ("name", "family", "depth", "dangerous")
                        if result.get("event") and key in result["event"]
                    },
                    "rewards": result.get("rewards", {}),
                }
        except DeepSeaVersionConflictError:
            return {"success": False, "message": "❌ 探险状态刚刚更新，请重新查看 /深海状态。"}
        except DeepSeaInventoryCapacityError as exc:
            return {"success": False, "message": "❌ 鱼塘容量不足（可用{}格，需要{}格），本次移动未保存。".format(
                exc.resources["fish"]["available"], exc.resources["fish"]["incoming"])}
        except Exception as exc:
            logger.error("Deep-sea move failed for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 本次移动未能保存，氧气、位置和奖励没有改变，请稍后重试。"}

    def retreat(self, user_id: str) -> Dict[str, Any]:
        user_id = str(user_id)
        try:
            version = self._active_rules_version(user_id)
        except Exception as exc:
            logger.error("Failed to inspect deep-sea session for retreat %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 暂时无法读取探险状态，请稍后重试。"}
        if version == 2:
            return self.legacy_service.retreat(user_id)
        if version is None:
            legacy_cleaned = self._cleanup_orphan_legacy_buff(user_id)
            note = self.legacy_service._legacy_note(legacy_cleaned)
            return {"success": False, "message": note + "❌ 当前没有进行中的探险。"}
        try:
            with self.adventure_repo.transaction(user_id) as tx:
                state = tx.get_active()
                if state is None:
                    return {"success": False, "message": "❌ 当前没有进行中的探险。"}
                if int(state.get("rules_version", 0)) != 3:
                    return {"success": False, "message": "❌ 当前探险规则版本无法识别，请联系管理员。"}
                if state.get("pending_settlement"):
                    return self._retry_pending_settlement(tx, state)
                return self._settle(tx, state, "returned")
        except DeepSeaVersionConflictError:
            return {"success": False, "message": "❌ 探险状态刚刚更新，请重新查看 /深海状态。"}
        except DeepSeaInventoryCapacityError as exc:
            return {"success": False, "message": "❌ 鱼塘容量不足（可用{}格，需要{}格），本次返航已冻结。".format(
                exc.resources["fish"]["available"], exc.resources["fish"]["incoming"])}
        except Exception as exc:
            logger.error("Deep-sea retreat failed for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 返航结算未完成，战利品和状态未变，请稍后重试。"}

    def get_status(self, user_id: str) -> Dict[str, Any]:
        user_id = str(user_id)
        try:
            version = self._active_rules_version(user_id)
            if version == 2:
                return self.legacy_service.get_status(user_id)
            if version is None:
                legacy_cleaned = self._cleanup_orphan_legacy_buff(user_id)
                note = self.legacy_service._legacy_note(legacy_cleaned)
                return {"success": False, "message": note + "❌ 当前没有进行中的探险，请先使用 /深海 浅海、深海或深渊。"}
            with self.adventure_repo.transaction(user_id) as tx:
                state = tx.get_active()
                if not state:
                    return {"success": False, "message": "❌ 当前没有进行中的探险，请先使用 /深海 浅海、深海或深渊。"}
                if int(state.get("rules_version", 0)) != 3:
                    return {"success": False, "message": "❌ 当前探险规则版本无法识别，请联系管理员。"}
                return {
                    "success": True,
                    "message": self._oxygen_alert(state) + self._status_message(state),
                    "adventure": self._public_state(state),
                }
        except Exception as exc:
            logger.error("Deep-sea status failed for %s: %s", user_id, exc)
            return {"success": False, "message": "❌ 暂时无法读取探险状态，请稍后重试。"}

    def explore(self, user_id: str, mode: Optional[str] = None) -> Dict[str, Any]:
        """Compatibility entry point for already-active v2 sessions only."""
        try:
            if self._active_rules_version(str(user_id)) == 2:
                return self.legacy_service.explore(str(user_id), mode)
        except Exception as exc:
            logger.error("Deep-sea legacy dispatch failed for %s: %s", user_id, exc)
        return {
            "success": False,
            "message": "❌ 新规则已取消策略/数字探索；请使用左游、右游、下潜或上浮移动。",
        }

    def choose(self, user_id: str, choice: str) -> Dict[str, Any]:
        """Compatibility entry point for pending choices in v2 sessions only."""
        try:
            if self._active_rules_version(str(user_id)) == 2:
                return self.legacy_service.choose(str(user_id), choice)
        except Exception as exc:
            logger.error("Deep-sea legacy choice dispatch failed for %s: %s", user_id, exc)
        return {
            "success": False,
            "message": "❌ 新规则没有策略或数字选项；请使用左游、右游、下潜或上浮移动。",
        }
