from ..utils import get_server_now, as_server_time
from .stock.legacy_settlement import legacy_cutover_done
import random
from datetime import datetime, timedelta, time as dt_time
from typing import Dict, List, Any, Optional

from astrbot.api import logger

from ..domain.models import Exchange
from ..repositories.abstract_repository import AbstractExchangeRepository


class ExchangePriceService:
    """交易所价格管理服务"""
    
    def __init__(self, exchange_repo: AbstractExchangeRepository, config: Dict[str, Any]):
        self.exchange_repo = exchange_repo
        self.config = config.get("exchange", {})
        self._update_schedule = self._parse_update_schedule(self.config.get("update_timing"))
        
        # 商品定义
        self.commodities = {
            "dried_fish": {"name": "鱼干", "description": "经过晾晒处理的鱼类，保质期较长"},
            "fish_roe": {"name": "鱼卵", "description": "珍贵的鱼类卵子，营养价值极高"},
            "fish_oil": {"name": "鱼油", "description": "从鱼类中提取的油脂，用途广泛"}
        }
        
    def get_market_status(self) -> Dict[str, Any]:
        """获取市场状态"""
        try:
            today_str = get_server_now().strftime("%Y-%m-%d")
            prices = self.exchange_repo.get_prices_for_date(today_str)
            
            if not prices:
                # 如果没有今日价格，尝试获取昨日价格
                yesterday_str = (get_server_now() - timedelta(days=1)).strftime("%Y-%m-%d")
                y_prices = self.exchange_repo.get_prices_for_date(yesterday_str)
                if y_prices:
                    price_data = {p.commodity_id: p.price for p in y_prices}
                    return {
                        "success": True,
                        "prices": price_data,
                        "commodities": self.commodities,
                        "market_sentiment": "neutral",
                        "price_trend": "stable",
                        "supply_demand": "平衡",
                        "date": today_str
                    }
                # 昨日也没有则返回初始价格
                initial_prices = self.config.get("initial_prices", {
                    "dried_fish": 6000,
                    "fish_roe": 12000,
                    "fish_oil": 10000
                })
                return {
                    "success": True,
                    "prices": initial_prices,
                    "commodities": self.commodities,
                    "market_sentiment": "neutral",
                    "price_trend": "stable",
                    "supply_demand": "平衡",
                    "date": today_str
                }

            price_data = {p.commodity_id: p.price for p in prices}
            return {
                "success": True,
                "prices": price_data,
                "commodities": self.commodities,
                "market_sentiment": "neutral",
                "price_trend": "stable",
                "supply_demand": "平衡",
                "date": today_str
            }
        except Exception as e:
            logger.error(f"获取市场状态失败: {e}")
            return {"success": False, "message": f"获取市场状态失败: {e}"}

    def get_price_history(self, days: int = 7) -> Dict[str, Any]:
        """获取价格历史"""
        try:
            end_date = get_server_now()
            start_date = end_date - timedelta(days=days-1)  # 包含今天
            
            history = {}
            labels = []
            all_updates = []  # 存储所有价格更新点
            
            # 获取所有价格更新记录
            current_date = start_date
            while current_date <= end_date:
                date_str = current_date.strftime("%Y-%m-%d")
                prices = self.exchange_repo.get_prices_for_date(date_str)
                
                for price_obj in prices:
                    all_updates.append({
                        'date': price_obj.date,
                        'time': price_obj.time,
                        'commodity_id': price_obj.commodity_id,
                        'price': price_obj.price,
                        'update_type': price_obj.update_type,
                        'datetime': f"{price_obj.date} {price_obj.time}"
                    })
                
                current_date += timedelta(days=1)
            
            # 按时间排序
            all_updates.sort(key=lambda x: x['datetime'])
            
            # 生成标签（显示日期和时间）
            for update in all_updates:
                date_obj = datetime.strptime(update['date'], "%Y-%m-%d")
                time_obj = datetime.strptime(update['time'], "%H:%M:%S")
                # 统一到秒，避免 "HH:MM:SS" 与 "HH:MM" 的字符串比较问题
                label = f"{date_obj.strftime('%m-%d')} {time_obj.strftime('%H:%M:%S')}"
                if label not in labels:
                    labels.append(label)
            
            # 为每种商品生成价格序列
            for commodity_id in self.commodities.keys():
                history[commodity_id] = []
                commodity_updates = [u for u in all_updates if u['commodity_id'] == commodity_id]
                
                # 为安全起见确保按时间升序（all_updates 已排序，这里等同于稳定过滤）
                # commodity_updates 已按 all_updates 的顺序排列

                last_known_price: Optional[int] = None  # 跨 label 继承用

                # 为每个标签点找到对应的价格
                for label in labels:
                    # 找到该时间点之前的最新价格
                    label_time = label.split(' ')[1]  # 提取时间部分
                    label_date = label.split(' ')[0]  # 提取日期部分
                    
                    # 找到该时间点之前（含该时刻）的最新价格（同一天）
                    latest_price = None
                    for update in commodity_updates:
                        update_date = datetime.strptime(update['date'], "%Y-%m-%d").strftime('%m-%d')
                        if update_date == label_date and update['time'] <= label_time:
                            latest_price = update['price']
                        # 这里不 break，确保拿到“该时刻之前”的最后一条

                    if latest_price is not None:
                        last_known_price = latest_price
                        history[commodity_id].append(latest_price)
                    else:
                        # 没有同日早于该时刻的记录，则延续上一个 label 的价格
                        if last_known_price is not None:
                            history[commodity_id].append(last_known_price)
                        else:
                            # 序列开头仍未知时，才使用初始价格
                            initial_price = self.config.get("initial_prices", {}).get(commodity_id, 1000)
                            last_known_price = initial_price
                            history[commodity_id].append(initial_price)
            
            return {
                "success": True,
                "history": history,
                "labels": labels,
                "days": days,
                "updates": all_updates  # 包含所有更新信息
            }
        except Exception as e:
            logger.error(f"获取价格历史失败: {e}")
            return {"success": False, "message": str(e)}

    def manual_update_prices(self) -> Dict[str, Any]:
        """手动更新价格（管理员）"""
        try:
            with self.exchange_repo.write_transaction() as conn:
                if legacy_cutover_done(conn):
                    return {"success": False, "message": "旧商品已结算。"}
                logger.info("管理员手动触发价格更新...")
                # 为本次批量更新生成统一的批次时间，确保多商品在同一时间点对齐
                batch_now = get_server_now()
                today_str = batch_now.strftime("%Y-%m-%d")
                batch_time_str = batch_now.strftime("%H:%M:%S")
                batch_created_at = batch_now.isoformat()

                # 先获取“上一次价格”作为基准（优先今日最新，其次昨日，最后初始）
                base_prices: Dict[str, int] = {}
                today_prices = self.exchange_repo.get_prices_for_date(today_str, conn=conn)
                if today_prices:
                    # 取今日各商品的最新一条（按时间升序覆盖即可）
                    for p in sorted(today_prices, key=lambda x: x.time):
                        base_prices[p.commodity_id] = p.price

                # 对缺失的商品，回退到昨日
                if len(base_prices) < len(self.commodities):
                    yesterday_str = (batch_now - timedelta(days=1)).strftime("%Y-%m-%d")
                    y_prices = self.exchange_repo.get_prices_for_date(yesterday_str, conn=conn)
                    for p in sorted(y_prices, key=lambda x: x.time):
                        if p.commodity_id not in base_prices:
                            base_prices[p.commodity_id] = p.price

                # 仍缺失则使用初始价格
                if len(base_prices) < len(self.commodities):
                    for commodity_id in self.commodities.keys():
                        if commodity_id not in base_prices:
                            base_prices[commodity_id] = self.config.get("initial_prices", {}).get(commodity_id, 1000)

                logger.info(f"基于当前价格更新：{base_prices}")

                # 计算新价格
                new_prices = {}
                for commodity_id in self.commodities.keys():
                    last_price = base_prices.get(commodity_id, 100)
                    new_price = self._calculate_new_price(commodity_id, last_price)
                    new_prices[commodity_id] = new_price

                    # 记录价格变化
                    change_percent = ((new_price - last_price) / last_price) * 100
                    logger.info(f"价格变化 {commodity_id}: {last_price} -> {new_price} ({change_percent:+.2f}%)")
                    # 使用统一的批次时间写入，避免同一批次内不同商品 time 不一致
                    self.exchange_repo.add_exchange_price(Exchange(
                        date=today_str,
                        time=batch_time_str,
                        commodity_id=commodity_id,
                        price=new_price,
                        update_type="manual",
                        created_at=batch_created_at
                    ), conn=conn)

                logger.info(f"强制价格更新完成，新价格：{new_prices}")

                return {
                    "success": True,
                    "message": "价格更新成功",
                    "prices": new_prices
                }
        except Exception as e:
            logger.error(f"手动更新价格失败: {e}")
            return {"success": False, "message": f"更新失败: {str(e)}"}

    def reset_prices_to_initial(self) -> Dict[str, Any]:
        """重置价格到初始值（管理员）"""
        try:
            with self.exchange_repo.write_transaction() as conn:
                if legacy_cutover_done(conn):
                    return {"success": False, "message": "旧商品已结算。"}
                # 统一批次时间，确保写入的 time 一致
                batch_now = get_server_now()
                today_str = batch_now.strftime("%Y-%m-%d")
                batch_time_str = batch_now.strftime("%H:%M:%S")
                batch_created_at = batch_now.isoformat()

                # 删除今日现有价格
                self.exchange_repo.delete_prices_for_date(today_str, conn=conn)

                # 设置初始价格
                initial_prices = self.config.get("initial_prices", {
                    "dried_fish": 6000,
                    "fish_roe": 12000,
                    "fish_oil": 10000
                })

                for commodity_id, price in initial_prices.items():
                    self.exchange_repo.add_exchange_price(Exchange(
                        date=today_str,
                        time=batch_time_str,
                        commodity_id=commodity_id,
                        price=price,
                        update_type="manual",
                        created_at=batch_created_at
                    ), conn=conn)

                return {
                    "success": True,
                    "message": "价格已重置到初始值",
                    "prices": initial_prices
                }
        except Exception as e:
            logger.error(f"重置价格失败: {e}")
            return {"success": False, "message": f"重置失败: {str(e)}"}

    def _calculate_new_price(self, commodity_id: str, current_price: int) -> int:
        """计算新价格"""
        # 获取商品配置
        commodity_config = self.config.get("commodities", {}).get(commodity_id, {})
        volatility = commodity_config.get("volatility", 0.1)
        max_change_rate = self.config.get("max_change_rate", 0.2)
        
        # 随机调整
        random_factor = random.uniform(-1, 1)
        change_rate = random_factor * volatility
        
        # 应用变化率限制
        change_rate = max(-max_change_rate, min(max_change_rate, change_rate))
        
        # 计算新价格
        new_price = int(current_price * (1 + change_rate))
        
        # 确保价格不会过低
        min_price = max(1, int(current_price * 0.1))
        new_price = max(min_price, new_price)
        
        return new_price

    def _parse_update_schedule(self, value: Any) -> List[dt_time]:
        """Parse update_timing config into a sorted list of time objects."""
        candidates: List[str] = []
        if isinstance(value, str):
            normalized = value.replace("、", ",")
            normalized = normalized.replace("，", ",")
            candidates = [part.strip() for part in normalized.split(",") if part.strip()]
        elif isinstance(value, (list, tuple)):
            for item in value:
                if item is None:
                    continue
                for sub_part in str(item).replace("、", ",").split(","):
                    sub_part = sub_part.strip()
                    if sub_part:
                        candidates.append(sub_part)

        parsed: List[dt_time] = []
        for candidate in candidates:
            try:
                parsed_time = datetime.strptime(candidate, "%H:%M").time()
            except ValueError:
                try:
                    parsed_time = datetime.strptime(candidate, "%H").time()
                except ValueError:
                    logger.warning(f"Invalid update_timing entry skipped: {candidate}")
                    continue
            parsed.append(parsed_time.replace(second=0, microsecond=0))

        if not parsed:
            return [dt_time(hour=9), dt_time(hour=15), dt_time(hour=21)]

        unique_sorted = sorted({(t.hour, t.minute) for t in parsed})
        return [dt_time(hour=hour, minute=minute) for hour, minute in unique_sorted]

    def get_update_schedule(self) -> List[dt_time]:
        """Expose configured update schedule as datetime.time objects."""
        return list(self._update_schedule)

    def _get_update_times(self) -> List[dt_time]:
        if not self._update_schedule:
            self._update_schedule = [dt_time(hour=9), dt_time(hour=15), dt_time(hour=21)]
        return self._update_schedule

    def current_price_slot(self, now: datetime) -> Optional[datetime]:
        for at in reversed(self._get_update_times()):
            if now.time() >= at:
                return now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
        return None

    def run_price_window(self, slot: datetime, should_stop):
        repo = self.exchange_repo
        with repo.write_transaction() as conn:
            if legacy_cutover_done(conn):
                return
            now = get_server_now()
            if should_stop() or self.current_price_slot(now) != slot:
                return

            today = slot.strftime("%Y-%m-%d")
            window_start = slot.strftime("%H:%M:%S")
            window_end = next(
                (at.strftime("%H:%M:%S") for at in self._get_update_times() if at > slot.time()),
                None,
            )
            prices = repo.get_prices_for_date(today, conn=conn)
            updated = {
                p.commodity_id for p in prices
                if p.update_type == "auto" and p.time >= window_start
                and (window_end is None or p.time < window_end)
            }
            missing = [commodity_id for commodity_id in self.commodities if commodity_id not in updated]
            if not missing:
                return

            last_prices = {p.commodity_id: p.price for p in prices}
            if any(commodity_id not in last_prices for commodity_id in missing):
                yesterday = (slot - timedelta(days=1)).strftime("%Y-%m-%d")
                for price in repo.get_prices_for_date(yesterday, conn=conn):
                    last_prices.setdefault(price.commodity_id, price.price)
            defaults = self.config.get("initial_prices", {
                "dried_fish": 6000, "fish_roe": 12000, "fish_oil": 10000,
            })

            for commodity_id in missing:
                base = last_prices.get(commodity_id, defaults.get(commodity_id, 1000))
                repo.add_exchange_price(Exchange(
                    date=today, time=window_start, commodity_id=commodity_id,
                    price=self._calculate_new_price(commodity_id, base),
                    update_type="auto", created_at=now.isoformat(),
                ), conn=conn)
        logger.info(f"交易所价格已更新，窗口 {slot}，共 {len(missing)} 种商品")
