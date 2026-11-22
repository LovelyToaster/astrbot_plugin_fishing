from .account_lock import account_action
from typing import Dict, Any, Optional, List, Tuple
from datetime import timedelta, datetime
import logging
import json
import random

try:
    logger = __import__("astrbot.api", fromlist=["logger"]).logger
except Exception:
    logger = logging.getLogger(__name__)

from ..repositories.abstract_repository import (
    AbstractCatRepository,
    AbstractUserRepository,
    AbstractInventoryRepository,
    AbstractItemTemplateRepository,
    AbstractLogRepository,
    AbstractUserBuffRepository,
)
from ..domain.models import (
    CatTemplate,
    UserCatInstance,
    CatDisease,
    UserCatDisease,
    CatEvent,
    UserCatEventRecord,
    UserBuff,
)
from ..utils import get_now, calculate_fish_unit_value, get_user_coins_chance_by_repo


class CatService:
    def __init__(
        self,
        cat_repo: AbstractCatRepository,
        user_repo: AbstractUserRepository,
        inventory_repo: AbstractInventoryRepository,
        item_template_repo: AbstractItemTemplateRepository,
        log_repo: AbstractLogRepository,
        buff_repo: AbstractUserBuffRepository,
        config: Dict[str, Any],
    ):
        self.cat_repo = cat_repo
        self.user_repo = user_repo
        self.inventory_repo = inventory_repo
        self.item_template_repo = item_template_repo
        self.log_repo = log_repo
        self.buff_repo = buff_repo
        self.config = config
        self.max_cats_per_user = config.get("cat", {}).get("max_cats_per_user", 5)
        self.adopt_cost = config.get("cat", {}).get("adopt_cost", 500)
        
        self._decay_interval = config.get("cat", {}).get("decay_interval_minutes", 30)
        self._fishing_service: Any = None  # 将在外部设置，用于触发周期鱼池刷新

    def _apply_event_coins(self, user_id, delta):
        with self.user_repo.write_transaction() as conn:
            current = self.user_repo.get_by_id(user_id, conn=conn)
            if not current:
                return
            applied_delta = max(-current.coins, int(delta))
            if not self.user_repo.apply_balance_delta(conn, user_id, coins_delta=applied_delta):
                raise ValueError("猫咪事件金币结算失败")
        self.user_repo.record_balance_statistics(user_id, applied_delta, source="cat_event")

    def _run_cat_transaction(self, user_id, action, *args):
        try:
            with self.user_repo.write_transaction() as conn:
                before = self.user_repo.get_by_id(user_id, conn=conn)
                result = action(user_id, *args, conn=conn)
                after = self.user_repo.get_by_id(user_id, conn=conn)
            if before and after:
                self.user_repo.record_balance_statistics(user_id, after.coins - before.coins, source="cat")
            return result
        except Exception as exc:
            logger.error(f"猫咪操作结算失败 ({user_id}): {exc}")
            return {"success": False, "message": "猫咪操作失败，请稍后重试"}

    @account_action
    def adopt_cat(self, user_id: str, nickname: Optional[str] = None) -> Dict[str, Any]:
        return self._run_cat_transaction(user_id, self._adopt_cat, nickname)

    def _adopt_cat(self, user_id: str, nickname: Optional[str] = None, *, conn) -> Dict[str, Any]:
        user = self.user_repo.get_by_id(user_id, conn=conn)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        current_cats = self.cat_repo.get_user_cat_count(user_id, conn=conn)
        if current_cats >= self.max_cats_per_user:
            return {
                "success": False,
                "message": f"你已达到最大猫咪数量({self.max_cats_per_user}只)",
            }

        if user.coins < self.adopt_cost:
            return {"success": False, "message": f"金币不足，领养需要 {self.adopt_cost} 金币"}

        cats = self.cat_repo.get_all_cats(conn=conn)
        if not cats:
            return {"success": False, "message": "当前没有可领养的猫咪"}

        user.coins -= self.adopt_cost
        if not self.user_repo.apply_balance_delta(conn, user_id, coins_delta=-self.adopt_cost, required_coins=self.adopt_cost):
            raise ValueError("猫咪操作扣款失败")

        selected_cat = random.choice(cats)

        final_nickname = nickname if nickname is not None else selected_cat.name
        
        rare_bonus_extra, coin_bonus_extra = self._generate_initial_bonus()
        
        cat_instance = UserCatInstance(
            cat_instance_id=0,
            user_id=user_id,
            cat_id=selected_cat.cat_id,
            nickname=final_nickname,
            obtained_at=get_now(),
            hunger=100,
            mood=100,
            health=100,
            level=1,
            exp=0,
            star=1,
            rare_bonus_extra=rare_bonus_extra,
            coin_bonus_extra=coin_bonus_extra,
            color=self._random_color(),
            pattern=self._random_pattern(),
        )

        created = self.cat_repo.add_cat_instance(cat_instance, conn=conn)
        if isinstance(created, UserCatInstance):
            cat_instance = created
        elif isinstance(created, int):
            fetched = self.cat_repo.get_cat_instance(created, conn=conn)
            if not fetched:
                raise ValueError("领养后未找到猫咪记录")
            cat_instance = fetched

        self._safe_log(user_id, "cat_adopt", f"领养猫咪: {selected_cat.name}({cat_instance.cat_instance_id})", conn=conn)
        logger.info(f"用户 {user_id} 领养猫咪成功: {selected_cat.name}#{cat_instance.cat_instance_id}")

        return {
            "success": True,
            "message": f"恭喜！你领养了一只 {selected_cat.name}！",
            "cat": cat_instance,
            "cat_template": selected_cat,
        }

    def feed_cat(self, user_id: str, cat_instance_id: int, fish_id: int, quality_level: int = 0) -> Dict[str, Any]:
        cat = self.cat_repo.get_cat_instance(cat_instance_id)
        if not cat or cat.user_id != user_id:
            return {"success": False, "message": "猫咪不存在"}

        if cat.hunger >= 100:
            return {"success": False, "message": "猫咪饱食度已满，无法再喂食"}

        fish_template = self.item_template_repo.get_fish_by_id(fish_id)
        if not fish_template:
            return {"success": False, "message": "鱼类编号没填对，请查看鱼塘中的编号"}

        fish_inv = self.inventory_repo.get_fish_inventory(user_id)
        user_fish = next((f for f in fish_inv if f.fish_id == fish_id and f.quality_level == quality_level), None)
        if not user_fish or user_fish.quantity < 1:
            quality_hint = " (高品质)" if quality_level else ""
            return {"success": False, "message": f"你的鱼塘中没有这条鱼 (编号：{fish_id}){quality_hint}"}

        rarity = fish_template.rarity
        hunger = 8 + rarity * 2
        exp = rarity
        mood = max(0, rarity - 3)

        old_hunger = cat.hunger
        old_mood = cat.mood
        cat.hunger = min(100, cat.hunger + hunger)
        cat.mood = min(100, cat.mood + mood)
        cat.last_feed_time = get_now()
        cat.exp += exp

        self.inventory_repo.update_fish_quantity(
            user_id, fish_id, -1, user_fish.quality_level, user_fish.unit_value
        )

        level_up, did_star_up_from_level, new_level = self._check_level_up(cat)
        if did_star_up_from_level or cat.star >= 10:
            star_up_result = None
        else:
            star_up_result = self._check_star_up(cat, rarity)
        
        self.cat_repo.update_cat_instance(cat)

        self._safe_log(
            user_id,
            "cat_feed",
            f"喂猫: cat={cat_instance_id}, fish={fish_id}(rarity={rarity}), hunger={old_hunger}->{cat.hunger}",
        )

        result: Dict[str, Any] = {
            "success": True,
            "fish_name": fish_template.name,
            "rarity": rarity,
            "old_hunger": old_hunger,
            "new_hunger": cat.hunger,
            "hunger_change": hunger,
            "old_mood": old_mood,
            "new_mood": cat.mood,
            "mood_change": mood,
            "exp_gain": exp,
            "level_up": level_up,
            "new_level": new_level if level_up else None,
            "star": cat.star,
        }

        if star_up_result:
            result["star_up"] = star_up_result

        event_result = self.trigger_random_event(user_id, cat_instance_id, "feed")
        if event_result:
            result["event"] = event_result

        disease_result = self.check_disease_onset(user_id, cat_instance_id)
        if disease_result:
            result["disease"] = disease_result

        fresh = self.cat_repo.get_cat_instance(cat_instance_id)
        if fresh:
            result["new_hunger"] = fresh.hunger
            result["new_mood"] = fresh.mood
            result["star"] = fresh.star

        return result

    def play_with_cat(self, user_id: str, cat_instance_id: int) -> Dict[str, Any]:
        cat = self.cat_repo.get_cat_instance(cat_instance_id)
        if not cat or cat.user_id != user_id:
            return {"success": False, "message": "猫咪不存在"}

        if cat.mood >= 100:
            return {"success": False, "message": "猫咪心情已满，无法再逗猫"}

        old_mood = cat.mood
        mood_gain = random.randint(5, 15)
        cat.mood = min(100, cat.mood + mood_gain)
        cat.last_play_time = get_now()
        cat.exp += 10

        level_up, _, new_level = self._check_level_up(cat)
        self.cat_repo.update_cat_instance(cat)

        self._safe_log(
            user_id,
            "cat_play",
            f"逗猫: cat={cat_instance_id}, mood={old_mood}->{cat.mood}",
        )

        result: Dict[str, Any] = {
            "success": True,
            "old_mood": old_mood,
            "new_mood": cat.mood,
            "mood_change": mood_gain,
            "exp_gain": 10,
            "level_up": level_up,
            "new_level": new_level if level_up else None,
        }

        event_result = self.trigger_random_event(user_id, cat_instance_id, "play")
        if event_result:
            result["event"] = event_result

        fresh = self.cat_repo.get_cat_instance(cat_instance_id)
        if fresh:
            result["new_mood"] = fresh.mood

        return result

    def trigger_random_event(
        self, user_id: str, cat_instance_id: int, action: str
    ) -> Optional[Dict[str, Any]]:
        eligible_events = [
            e for e in self._get_cat_events() if action in e.get("trigger_actions", [])
        ]
        if not eligible_events:
            return None

        weights = [e.get("weight", 1) for e in eligible_events]
        selected = random.choices(eligible_events, weights=weights, k=1)[0]

        cat = self.cat_repo.get_cat_instance(cat_instance_id)
        if not cat:
            return None

        result_msg = f"【{selected['name']}】{selected['description']}"
        reward_info: Dict[str, Any] = {}

        reward_type = selected.get("reward_type")
        reward_value = selected.get("reward_value")
        if reward_type == "coins" and reward_value:
            user = self.user_repo.get_by_id(user_id)
            if user:
                self._apply_event_coins(user_id, int(reward_value))
                reward_info["coins"] = int(reward_value)

        elif reward_type == "exp" and reward_value:
            cat.exp += int(reward_value)
            reward_info["exp"] = int(reward_value)

        elif reward_type == "item" and selected.get("reward_item_id"):
            reward_item_id = selected["reward_item_id"]
            try:
                item_id = int(reward_item_id)
            except (ValueError, TypeError):
                item = self.item_template_repo.get_by_name(reward_item_id)
                if item:
                    item_id = item.item_id
                else:
                    logger.warning(f"无法找到物品: {reward_item_id}")
                    reward_info["item"] = reward_item_id
                    reward_info["quantity"] = 0
                    item_id = None
            
            if item_id is not None:
                quantity = int(selected.get("reward_value", 1) or 1)
                self._add_item_to_user(user_id, item_id, quantity)
                reward_info["item"] = item_id
                reward_info["quantity"] = quantity

        elif reward_type == "fish" and reward_value:
            fish = self._roll_fish_by_zone(user_id)
            if fish:
                coins_chance = get_user_coins_chance_by_repo(
                    self.inventory_repo, self.item_template_repo, user_id
                )
                unit_value = calculate_fish_unit_value(fish.base_value, 0, coins_chance)
                self.inventory_repo.add_fish_to_inventory(
                    user_id, fish.fish_id, quantity=1, quality_level=0, unit_value=unit_value
                )
                reward_info["fish"] = {"fish_id": fish.fish_id, "name": fish.name, "rarity": fish.rarity}
            else:
                logger.warning("无法获取鱼")

        elif reward_type == "buff" and selected.get("buff_type"):
            buff = UserBuff(
                id=0,
                user_id=user_id,
                buff_type=str(selected["buff_type"]),
                payload=json.dumps({"cat_instance_id": cat_instance_id}, ensure_ascii=False),
                started_at=get_now(),
                expires_at=get_now() + timedelta(minutes=int(selected.get("buff_duration_minutes", 60))),
            )
            self.buff_repo.add(buff)
            reward_info["buff"] = selected["buff_type"]

        penalty_type = selected.get("penalty_type")
        penalty_value = int(selected.get("penalty_value", 0) or 0)
        if penalty_type:
            if penalty_type in ("hunger", "mood", "health"):
                current_val = int(getattr(cat, penalty_type))
                if penalty_value > 0:
                    setattr(cat, penalty_type, min(100, current_val + penalty_value))
                else:
                    setattr(cat, penalty_type, max(0, current_val + penalty_value))
            elif penalty_type == "coins" and penalty_value < 0:
                user = self.user_repo.get_by_id(user_id)
                if user:
                    self._apply_event_coins(user_id, penalty_value)
                    reward_info["coins_penalty"] = abs(penalty_value)

        event_record = UserCatEventRecord(
            record_id=0,
            user_id=user_id,
            cat_instance_id=cat_instance_id,
            event_id=int(selected.get("event_id", 0)),
            event_name=str(selected.get("name", "未知事件")),
            event_type=str(selected.get("event_type", "normal")),
            description=str(selected.get("description", "")),
            reward_info=json.dumps(reward_info, ensure_ascii=False) if reward_info else None,
            triggered_at=get_now(),
        )
        self._add_cat_event_record(event_record)
        self.cat_repo.update_cat_instance(cat)

        self._safe_log(
            user_id,
            "cat_event",
            f"触发猫咪事件: cat={cat_instance_id}, event={selected.get('name', 'unknown')}",
        )

        return {**selected, "message": result_msg, "reward_info": reward_info}

    def check_disease_onset(self, user_id: str, cat_instance_id: int) -> Optional[Dict[str, Any]]:
        cat = self.cat_repo.get_cat_instance(cat_instance_id)
        if not cat:
            return None

        existing = self._get_active_disease(cat_instance_id)
        if existing:
            return None

        diseases = self._get_cat_diseases()
        for disease in diseases:
            conditions_met = True
            # 修正逻辑：只有当属性 低于或等于 阈值时，才满足发病条件
            if disease.get("min_health_threshold", 0) > 0 and cat.health > int(disease["min_health_threshold"]):
                conditions_met = False
            if disease.get("min_hunger_threshold", 0) > 0 and cat.hunger > int(disease["min_hunger_threshold"]):
                conditions_met = False
            if disease.get("min_mood_threshold", 0) > 0 and cat.mood > int(disease["min_mood_threshold"]):
                conditions_met = False

            if conditions_met and random.random() < float(disease.get("onset_chance", 0.1)):
                user_disease = UserCatDisease(
                    id=0,
                    user_id=user_id,
                    cat_instance_id=cat_instance_id,
                    disease_id=int(disease["disease_id"]),
                    disease_name=str(disease["name"]),
                    started_at=get_now(),
                )
                self._add_cat_disease_record(user_disease)
                self._safe_log(
                    user_id,
                    "cat_disease_onset",
                    f"猫咪发病: cat={cat_instance_id}, disease={disease.get('name', 'unknown')}",
                )
                return disease

        return None

    @account_action
    def treat_cat(self, user_id: str, cat_instance_id: int) -> Dict[str, Any]:
        return self._run_cat_transaction(user_id, self._treat_cat, cat_instance_id)

    def _treat_cat(self, user_id: str, cat_instance_id: int, *, conn) -> Dict[str, Any]:
        disease = self._get_active_disease(cat_instance_id, conn=conn)
        if not disease:
            return {"success": False, "message": "猫咪没有生病"}

        disease_info = next(
            (d for d in self._get_cat_diseases(conn=conn) if int(d["disease_id"]) == disease.disease_id),
            None,
        )
        cat = self.cat_repo.get_cat_instance(cat_instance_id, conn=conn)
        if not cat or cat.user_id != user_id:
            return {"success": False, "message": "猫咪不存在"}

        user = self.user_repo.get_by_id(user_id, conn=conn)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        cost = int(disease_info.get("treatment_cost", 0)) if disease_info else 0
        if user.coins < cost:
            return {"success": False, "message": f"金币不足，治疗需要 {cost} 金币"}
        user.coins -= cost
        if not self.user_repo.apply_balance_delta(conn, user_id, coins_delta=-cost, required_coins=cost):
            raise ValueError("猫咪操作扣款失败")

        disease.is_treated = True
        disease.treatment_start = get_now()
        self._update_cat_disease_record(disease, conn=conn)

        cat.health = min(100, cat.health + 20)
        self.cat_repo.update_cat_instance(cat, conn=conn)

        self._safe_log(
            user_id,
            "cat_treat",
            f"治疗猫咪: cat={cat_instance_id}, disease={disease.disease_name}",
            conn=conn,
        )

        return {
            "success": True,
            "message": f"你的猫咪「{cat.nickname}」接受了治疗，{disease.disease_name}已痊愈！健康恢复了20点",
        }

    def get_cat_status(self, user_id: str, cat_instance_id: int) -> Dict[str, Any]:
        cat = self.cat_repo.get_cat_instance(cat_instance_id)
        if not cat or cat.user_id != user_id:
            return {"success": False, "message": "猫咪不存在"}

        disease = self._get_active_disease(cat_instance_id)
        disease_info = None
        if disease:
            disease_info = next(
                (d for d in self._get_cat_diseases() if int(d["disease_id"]) == disease.disease_id),
                None,
            )

        cat_template = self.cat_repo.get_cat_by_id(cat.cat_id)
        events = self._get_recent_events(user_id, cat_instance_id, limit=4)

        base_rare_bonus = cat_template.rare_bonus if cat_template else 0.0
        base_coin_bonus = cat_template.coin_bonus if cat_template else 0.0
        
        rare_bonus = base_rare_bonus + cat.rare_bonus_extra
        coin_bonus = base_coin_bonus + cat.coin_bonus_extra
        
        if disease_info:
            rare_bonus += float(disease_info.get("fishing_bonus_modifier", 0.0))

        return {
            "success": True,
            "cat": cat,
            "cat_template": cat_template,
            "disease": disease_info,
            "is_sick": disease is not None,
            "fishing_bonus": rare_bonus,
            "coin_bonus": coin_bonus,
            "rare_bonus_extra": cat.rare_bonus_extra,
            "coin_bonus_extra": cat.coin_bonus_extra,
            "recent_events": events,
        }

    def list_user_cats(self, user_id: str) -> List[UserCatInstance]:
        return self.cat_repo.get_user_cats(user_id)

    def batch_play_with_cats(self, user_id: str) -> Dict[str, Any]:
        cats = self.list_user_cats(user_id)
        if not cats:
            return {"success": False, "message": "你还没有领养猫咪"}

        results = []
        success_count = 0
        skip_mood_full = 0
        total_mood_gain = 0
        total_exp_gain = 0
        star_up_count = 0

        for cat in cats:
            try:
                if cat.mood >= 100:
                    results.append({
                        "cat_name": cat.nickname,
                        "status": "skipped",
                        "reason": "心情已满"
                    })
                    skip_mood_full += 1
                    continue

                old_mood = cat.mood
                mood_gain = random.randint(5, 15)
                cat.mood = min(100, cat.mood + mood_gain)
                cat.last_play_time = get_now() # 更新互动时间
                cat.exp += 10

                level_up, _, new_level = self._check_level_up(cat)
                self.cat_repo.update_cat_instance(cat)

                self._safe_log(
                    user_id,
                    "cat_play",
                    f"批量逗猫: cat={cat.cat_instance_id}, mood={old_mood}->{cat.mood}",
                )

                event_result = self.trigger_random_event(user_id, cat.cat_instance_id, "play")

                fresh = self.cat_repo.get_cat_instance(cat.cat_instance_id)
                if fresh:
                    cat = fresh

                result_entry = {
                    "cat_name": cat.nickname,
                    "status": "success",
                    "old_mood": old_mood,
                    "new_mood": cat.mood,
                    "mood_gain": mood_gain,
                    "exp_gain": 10
                }
                if level_up:
                    result_entry["level_up"] = new_level
                if event_result:
                    result_entry["event"] = event_result.get("name")
                    result_entry["event_type"] = event_result.get("event_type")
                    result_entry["event_desc"] = event_result.get("description", "")

                disease_result = self.check_disease_onset(user_id, cat.cat_instance_id)
                if disease_result:
                    result_entry["disease"] = disease_result.get("name")

                results.append(result_entry)
                success_count += 1
                total_mood_gain += mood_gain
                total_exp_gain += 10

            except Exception as e:
                logger.warning(f"批量逗猫处理猫咪 {cat.cat_instance_id} 失败: {e}")
                results.append({
                    "cat_name": cat.nickname,
                    "status": "error",
                    "reason": "处理失败"
                })

        return {
            "success": True,
            "total_cats": len(cats),
            "success_count": success_count,
            "skip_mood_full": skip_mood_full,
            "total_mood_gain": total_mood_gain,
            "total_exp_gain": total_exp_gain,
            "star_up_count": star_up_count,
            "details": results
        }

    def batch_feed_cats(self, user_id: str) -> Dict[str, Any]:
        cats = self.list_user_cats(user_id)
        if not cats:
            return {"success": False, "message": "你还没有领养猫咪"}

        fish_inv = self.inventory_repo.get_fish_inventory(user_id)
        if not fish_inv:
            return {"success": False, "message": "你的鱼塘中没有鱼"}

        fish_by_rarity = {}
        for fish in fish_inv:
            if fish.quantity > 0:
                fish_tpl = self.item_template_repo.get_fish_by_id(fish.fish_id)
                if fish_tpl:
                    rarity = fish_tpl.rarity
                    if rarity not in fish_by_rarity:
                        fish_by_rarity[rarity] = []
                    fish_by_rarity[rarity].append({
                        "fish_id": fish.fish_id,
                        "quality_level": fish.quality_level,
                        "unit_value": fish.unit_value,
                        "name": fish_tpl.name,
                        "quantity": fish.quantity
                    })

        if not fish_by_rarity:
            return {"success": False, "message": "你的鱼塘中没有可用的鱼"}

        sorted_rarities = sorted(fish_by_rarity.keys(), reverse=True)

        results = []
        success_count = 0
        skip_no_fish = 0
        skip_hunger_full = 0
        total_hunger_gain = 0
        total_mood_gain = 0
        total_exp_gain = 0
        used_fish_count = 0
        star_up_count = 0

        for cat in cats:
            try:
                if cat.hunger >= 100:
                    results.append({
                        "cat_name": cat.nickname,
                        "status": "skipped",
                        "reason": "饱食度已满"
                    })
                    skip_hunger_full += 1
                    continue

                fish_to_use = None
                fish_rarity = None
                for rarity in sorted_rarities:
                    for fish_info in fish_by_rarity[rarity]:
                        if fish_info["quantity"] > 0:
                            fish_to_use = fish_info
                            fish_rarity = rarity
                            break
                    if fish_to_use:
                        break

                if not fish_to_use:
                    results.append({
                        "cat_name": cat.nickname,
                        "status": "skipped",
                        "reason": "没有可用的鱼"
                    })
                    skip_no_fish += 1
                    continue

                old_hunger = cat.hunger
                old_mood = cat.mood
                hunger_gain = 8 + fish_rarity * 2
                mood_gain = max(0, fish_rarity - 3)
                exp_gain = fish_rarity

                cat.hunger = min(100, cat.hunger + hunger_gain)
                cat.mood = min(100, cat.mood + mood_gain)
                cat.last_feed_time = get_now() # 更新喂食时间
                cat.exp += exp_gain

                level_up, did_star_up_from_level, new_level = self._check_level_up(cat)
                if did_star_up_from_level or cat.star >= 10:
                    star_up_result = None
                else:
                    star_up_result = self._check_star_up(cat, fish_rarity)
                self.cat_repo.update_cat_instance(cat)

                self.inventory_repo.update_fish_quantity(
                    user_id,
                    fish_to_use["fish_id"],
                    -1,
                    fish_to_use["quality_level"],
                    fish_to_use["unit_value"],
                )
                fish_to_use["quantity"] -= 1

                self._safe_log(
                    user_id,
                    "cat_feed",
                    f"批量喂猫: cat={cat.cat_instance_id}, fish={fish_to_use['fish_id']}(rarity={fish_rarity})",
                )

                event_result = self.trigger_random_event(user_id, cat.cat_instance_id, "feed")
                disease_result = self.check_disease_onset(user_id, cat.cat_instance_id)

                fresh = self.cat_repo.get_cat_instance(cat.cat_instance_id)
                if fresh:
                    cat = fresh

                result_entry = {
                    "cat_name": cat.nickname,
                    "status": "success",
                    "fish_name": fish_to_use["name"],
                    "rarity": fish_rarity,
                    "old_hunger": old_hunger,
                    "new_hunger": cat.hunger,
                    "hunger_gain": hunger_gain,
                    "old_mood": old_mood,
                    "new_mood": cat.mood,
                    "mood_gain": mood_gain,
                    "exp_gain": exp_gain
                }
                if level_up:
                    result_entry["level_up"] = new_level
                if star_up_result:
                    result_entry["star_up"] = star_up_result
                    star_up_count += 1
                if event_result:
                    result_entry["event"] = event_result.get("name")
                    result_entry["event_type"] = event_result.get("event_type")
                    result_entry["event_desc"] = event_result.get("description", "")
                if disease_result:
                    result_entry["disease"] = disease_result.get("name")

                results.append(result_entry)
                success_count += 1
                total_hunger_gain += hunger_gain
                total_mood_gain += mood_gain
                total_exp_gain += exp_gain
                used_fish_count += 1

            except Exception as e:
                logger.warning(f"批量喂猫处理猫咪 {cat.cat_instance_id} 失败: {e}")
                results.append({
                    "cat_name": cat.nickname,
                    "status": "error",
                    "reason": "处理失败"
                })

        return {
            "success": True,
            "total_cats": len(cats),
            "success_count": success_count,
            "skip_no_fish": skip_no_fish,
            "skip_hunger_full": skip_hunger_full,
            "total_hunger_gain": total_hunger_gain,
            "total_mood_gain": total_mood_gain,
            "total_exp_gain": total_exp_gain,
            "used_fish_count": used_fish_count,
            "star_up_count": star_up_count,
            "details": results
        }

    def calculate_cat_fishing_bonus(self, user_id: str) -> Dict[str, float]:
        bonus = {
            "rare_bonus": 0.0,
            "coin_bonus": 0.0,
        }
        try:
            cats = self.list_user_cats(user_id)
            for cat in cats:
                status = self.get_cat_status(user_id, cat.cat_instance_id)
                if status.get("success"):
                    bonus["rare_bonus"] += status.get("fishing_bonus", 0.0)
                    bonus["coin_bonus"] += status.get("coin_bonus", 0.0)
        except Exception as e:
            logger.error(f"计算猫咪加成失败: {e}")
        return bonus

    def _check_level_up(self, cat: UserCatInstance) -> Tuple[bool, bool, int]:
        max_level = 10
        did_level_up = False
        did_star_up = False
        exp_needed = self._calc_exp_for_level(cat.level, cat.star)
        
        while cat.exp >= exp_needed and cat.level < max_level:
            cat.level += 1
            self._add_bonus_on_level_up(cat)
            did_level_up = True
            exp_needed = self._calc_exp_for_level(cat.level, cat.star)
        
        if cat.level >= max_level and cat.exp >= exp_needed and cat.star < 10:
            self._do_star_up(cat)
            did_star_up = True
            did_level_up = True
        
        return did_level_up, did_star_up, cat.level

    def _calc_exp_for_level(self, level: int, star: int) -> int:
        return int(100 * star * (1 + 0.5 * (level - 1)))

    def _check_star_up(self, cat: UserCatInstance, fish_rarity: int) -> Optional[Dict[str, Any]]:
        if fish_rarity > cat.star and cat.star < 10:
            if random.random() < 0.5:
                old_star = cat.star
                cat.star = min(10, cat.star + 1)
                self._add_bonus_on_star_up(cat)
                self._add_bonus_for_skipped_levels(cat, skipped_levels=10)
                return {"old_star": old_star, "new_star": cat.star}
        return None

    def _do_star_up(self, cat: UserCatInstance) -> None:
        if cat.star < 10:
            cat.star = min(10, cat.star + 1)
            cat.level = 1
            cat.exp = 0
            self._add_bonus_on_star_up(cat)

    def _generate_initial_bonus(self) -> Tuple[float, float]:
        rare_bonus_extra = round(random.uniform(0.015, 0.025), 4)
        coin_bonus_extra = round(random.uniform(0.01, 0.02), 4)
        return rare_bonus_extra, coin_bonus_extra

    def _add_bonus_on_level_up(self, cat: UserCatInstance) -> None:
        cat.rare_bonus_extra = round(cat.rare_bonus_extra + random.uniform(0.002, 0.005), 4)
        cat.coin_bonus_extra = round(cat.coin_bonus_extra + random.uniform(0.002, 0.004), 4)

    def _add_bonus_on_star_up(self, cat: UserCatInstance) -> None:
        cat.rare_bonus_extra = round(cat.rare_bonus_extra + random.uniform(0.015, 0.021), 4)
        cat.coin_bonus_extra = round(cat.coin_bonus_extra + random.uniform(0.011, 0.016), 4)

    def _add_bonus_for_skipped_levels(self, cat: UserCatInstance, skipped_levels: int = 10) -> None:
        cat.rare_bonus_extra = round(cat.rare_bonus_extra + random.uniform(0.002, 0.005) * skipped_levels, 4)
        cat.coin_bonus_extra = round(cat.coin_bonus_extra + random.uniform(0.002, 0.004) * skipped_levels, 4)

    def _random_color(self) -> str:
        return random.choice(["橙色", "黑色", "白色", "灰色", "黑白", "橘白", "三花"])

    def _random_pattern(self) -> str:
        return random.choice(["纯色", "虎斑", "奶牛斑", "橘斑", "龟甲"])

    def _safe_log(self, user_id: str, log_type: str, message: str, *, conn=None) -> None:
        try:
            self.log_repo.add_log(user_id, log_type, message, conn=conn)
        except Exception as e:
            logger.warning(f"记录猫咪日志失败: {e}")

    def _get_cat_events(self) -> List[Dict[str, Any]]:
        try:
            from ..initial_data import CAT_EVENTS

            return list(CAT_EVENTS)
        except Exception:
            pass

        try:
            events = getattr(self.cat_repo, "get_all_events")()
            result: List[Dict[str, Any]] = []
            for e in events:
                if isinstance(e, CatEvent):
                    result.append(
                        {
                            "event_id": e.event_id,
                            "name": e.name,
                            "description": e.description,
                            "event_type": e.event_type,
                            "trigger_actions": e.trigger_actions,
                            "weight": e.weight,
                            "reward_type": e.reward_type,
                            "reward_value": e.reward_value,
                            "reward_item_id": e.reward_item_id,
                            "penalty_type": e.penalty_type,
                            "penalty_value": e.penalty_value,
                            "buff_type": e.buff_type,
                            "buff_duration_minutes": e.buff_duration_minutes,
                            "is_common": e.is_common,
                        }
                    )
            return result
        except Exception:
            return []

    def _get_cat_diseases(self, *, conn=None) -> List[Dict[str, Any]]:
        try:
            from ..initial_data import CAT_DISEASES

            return list(CAT_DISEASES)
        except Exception:
            pass

        try:
            diseases = self.cat_repo.get_all_diseases(conn=conn)
            result: List[Dict[str, Any]] = []
            for d in diseases:
                if isinstance(d, CatDisease):
                    result.append(
                        {
                            "disease_id": d.disease_id,
                            "name": d.name,
                            "description": d.description,
                            "symptom": d.symptom,
                            "min_health_threshold": d.min_health_threshold,
                            "min_hunger_threshold": d.min_hunger_threshold,
                            "min_mood_threshold": d.min_mood_threshold,
                            "onset_chance": d.onset_chance,
                            "treatment_cost": d.treatment_cost,
                            "health_decay_per_hour": d.health_decay_per_hour,
                            "fishing_bonus_modifier": d.fishing_bonus_modifier,
                        }
                    )
            return result
        except Exception:
            return []

    def _get_active_disease(self, cat_instance_id: int, *, conn=None) -> Optional[UserCatDisease]:
        if hasattr(self.cat_repo, "get_active_disease"):
            return getattr(self.cat_repo, "get_active_disease")(cat_instance_id, conn=conn)
        if hasattr(self.cat_repo, "get_cat_active_diseases"):
            diseases = getattr(self.cat_repo, "get_cat_active_diseases")(cat_instance_id, conn=conn)
            return diseases[0] if diseases else None
        return None

    def _add_cat_disease_record(self, disease: UserCatDisease) -> None:
        if hasattr(self.cat_repo, "add_cat_disease"):
            getattr(self.cat_repo, "add_cat_disease")(disease)
            return
        if hasattr(self.cat_repo, "add_user_disease"):
            getattr(self.cat_repo, "add_user_disease")(disease)

    def _select_fish_by_rarity(self, rarity: int) -> Optional[Any]:
        """根据稀有度选择一条鱼"""
        fish = self.item_template_repo.get_random_fish(rarity)
        if not fish:
            fishes = self.item_template_repo.get_fishes_by_rarity(rarity)
            if fishes:
                fish = random.choice(fishes)
        return fish

    def _roll_fish_by_zone(self, user_id: str) -> Optional[Any]:
        """根据用户当前钓鱼区域的稀有度分布随机获取一条鱼"""
        # 触发周期鱼池刷新检查，避免跨周期后仍用旧计数
        if self._fishing_service and hasattr(self._fishing_service, '_reset_rare_fish_pool_quota'):
            try:
                self._fishing_service._reset_rare_fish_pool_quota()
            except Exception:
                pass
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return None

        zone = self.inventory_repo.get_zone_by_id(user.fishing_zone_id)
        if not zone:
            return None

        if self._fishing_service and hasattr(self._fishing_service, 'fishing_zone_service'):
            strategy = self._fishing_service.fishing_zone_service.get_strategy(user.fishing_zone_id)
            rarity_dist = strategy.get_fish_rarity_distribution(user)
        else:
            zone_config = zone.configs or {}
            rarity_dist = list(zone_config.get("rarity_distribution", [0.3, 0.3, 0.2, 0.15, 0.04, 0.01]))

        quota = zone.rare_fish_quota_per_cycle if zone.rare_fish_quota_per_cycle is not None else zone.daily_rare_fish_quota
        caught = zone.rare_fish_caught_this_cycle if zone.rare_fish_caught_this_cycle is not None else zone.rare_fish_caught_today
        is_rare_fish_available = caught < quota

        if not is_rare_fish_available:
            for idx in range(3, len(rarity_dist)):
                rarity_dist[idx] = 0.0
            total = sum(rarity_dist)
            if total > 0:
                rarity_dist = [x / total for x in rarity_dist]

        roll = random.random()
        cumsum = 0.0
        rarity = 1
        for i, prob in enumerate(rarity_dist):
            cumsum += prob
            if roll < cumsum:
                rarity = i + 1
                break

        fish = self._select_fish_by_rarity(rarity)
        if fish and is_rare_fish_available and rarity >= 4:
            if zone.rare_fish_caught_this_cycle is not None:
                zone.rare_fish_caught_this_cycle += 1
            else:
                zone.rare_fish_caught_this_cycle = zone.rare_fish_caught_today + 1
            zone.rare_fish_caught_today = zone.rare_fish_caught_this_cycle  # 同步旧字段
            self.inventory_repo.update_fishing_zone(zone)
        return fish

    def _update_cat_disease_record(self, disease: UserCatDisease, *, conn=None) -> None:
        if hasattr(self.cat_repo, "update_cat_disease"):
            getattr(self.cat_repo, "update_cat_disease")(disease, conn=conn)
            return
        if hasattr(self.cat_repo, "update_user_disease"):
            getattr(self.cat_repo, "update_user_disease")(disease, conn=conn)

    def _add_cat_event_record(self, event: UserCatEventRecord) -> None:
        if hasattr(self.cat_repo, "add_cat_event"):
            getattr(self.cat_repo, "add_cat_event")(event)
            return
        if hasattr(self.cat_repo, "add_event_record"):
            getattr(self.cat_repo, "add_event_record")(event)

    def _get_recent_events(
        self, user_id: str, cat_instance_id: int, limit: int = 5
    ) -> List[UserCatEventRecord]:
        if hasattr(self.cat_repo, "get_recent_events"):
            return getattr(self.cat_repo, "get_recent_events")(user_id, cat_instance_id, limit)
        if hasattr(self.cat_repo, "get_cat_event_records"):
            return getattr(self.cat_repo, "get_cat_event_records")(cat_instance_id, limit)
        if hasattr(self.cat_repo, "get_user_event_records"):
            return getattr(self.cat_repo, "get_user_event_records")(user_id, limit)
        return []

    def _add_item_to_user(self, user_id: str, item_id: int, quantity: int) -> None:
        if hasattr(self.inventory_repo, "add_item_to_user"):
            getattr(self.inventory_repo, "add_item_to_user")(user_id, item_id, quantity)
            return
        if hasattr(self.inventory_repo, "update_item_quantity"):
            getattr(self.inventory_repo, "update_item_quantity")(user_id, item_id, quantity)

    @property
    def maintenance_interval_seconds(self):
        return self._decay_interval * 60

    def run_maintenance_round(self, should_stop):
        self._process_cat_decay(should_stop)
        if not should_stop():
            self._process_cat_diseases(should_stop)

    def _process_cat_decay(self, should_stop):
        all_cats = self.cat_repo.get_all_cat_instances()
        now = get_now()
        for cat in all_cats:
            if should_stop():
                return
            try:
                changed = False
                last_feed = cat.last_feed_time or cat.obtained_at
                last_play = cat.last_play_time or cat.obtained_at
                
                hours_since_feed = (now - last_feed).total_seconds() / 3600
                hours_since_play = (now - last_play).total_seconds() / 3600
                
                # 饱食度衰减：改为每小时 3 点，且保留进度余数以确保离线/在线逻辑一致
                if hours_since_feed >= 1:
                    hours_to_decay = int(hours_since_feed)
                    cat.hunger = max(0, cat.hunger - hours_to_decay * 3)
                    cat.last_feed_time = last_feed + timedelta(hours=hours_to_decay)
                    changed = True
                    
                # 心情衰减：改为每 2 小时 2 点（每小时 1 点），且保留进度余数
                if hours_since_play >= 2:
                    steps_to_decay = int(hours_since_play / 2)
                    cat.mood = max(0, cat.mood - steps_to_decay * 2)
                    cat.last_play_time = last_play + timedelta(hours=steps_to_decay * 2)
                    changed = True
                
                if changed:
                    self.cat_repo.update_cat_instance(cat)
            except Exception as e:
                logger.warning(f"处理猫咪 {cat.cat_instance_id} 衰减失败: {e}")

    def _process_cat_diseases(self, should_stop):
        all_cats = self.cat_repo.get_all_cat_instances()
        decay_ratio = self._decay_interval / 60.0
        for cat in all_cats:
            if should_stop():
                return
            try:
                disease = self._get_active_disease(cat.cat_instance_id)
                if not disease:
                    # 只有当属性真的低于阈值时才尝试触发疾病，且增加随机性
                    if (cat.hunger < 30 or cat.mood < 30 or cat.health < 50) and random.random() < 0.2:
                        self.check_disease_onset(cat.user_id, cat.cat_instance_id)
                    
                    if cat.hunger >= 70 and cat.mood >= 70 and cat.health < 100:
                        health_recovery = min(5, 100 - cat.health)
                        if health_recovery > 0:
                            cat.health = min(100, cat.health + health_recovery)
                            self.cat_repo.update_cat_instance(cat)
                    continue
                
                disease_info = next(
                    (d for d in self._get_cat_diseases() if int(d["disease_id"]) == disease.disease_id),
                    None,
                )
                if not disease_info:
                    continue
                
                decay_per_hour = disease_info.get("health_decay_per_hour", 0)
                if decay_per_hour > 0:
                    health_decay = int(decay_per_hour * decay_ratio)
                    if health_decay < 1 and decay_per_hour > 0:
                        health_decay = 1
                    cat.health = max(0, cat.health - health_decay)
                    self.cat_repo.update_cat_instance(cat)
                    
            except Exception as e:
                logger.warning(f"处理猫咪 {cat.cat_instance_id} 疾病失败: {e}")
