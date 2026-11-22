"""
银行系统服务层
"""
from ..utils import get_server_now, as_server_time

from datetime import datetime, timedelta
from typing import List, Tuple, Optional
import sqlite3
import threading

from astrbot.api import logger

from ..repositories.sqlite_bank_repo import SqliteBankRepository
from ..repositories.sqlite_user_repo import SqliteUserRepository
from ..domain.bank_models import BankAccount, DepositRecord, DepositType
from ..domain.models import TaxRecord
from ..repositories.abstract_repository import AbstractLogRepository
from ..utils import get_now
from .account_lock import account_action


class BankService:
    """银行业务逻辑服务"""

    def __init__(
        self,
        bank_repo: SqliteBankRepository,
        user_repo: SqliteUserRepository,
        log_repo: AbstractLogRepository = None,  # 日志仓储，用于记录税收
        # 活期利率配置
        current_interest_rate: float = 0.0002,  # 活期基础利率，默认 0.02% / 小时 (7.3% 游戏年化)
        min_interest_rate: float = 0.00005,  # 最低活期利率，默认 0.005%
        max_interest_rate: float = 0.0005,  # 最高活期利率，默认 0.05%
        rate_volatility: float = 0.00003,  # 利率波动幅度，默认 0.003%
        # 定期利率配置
        base_fixed_rate: float = 0.0005,  # 基础定期利率，默认 0.05%
        max_fixed_rate: float = 0.08,  # 最高定期利率，默认 8.00%
        # 资金池影响参数
        pool_base_amount: int = 10000000,  # 资金池基准值，默认 1000 万
        pool_exponent: float = 0.3,  # 资金池影响指数，默认 0.3
        pool_factor_min: float = 0.7,  # 资金池因子最小值，默认 0.7
        # 游戏时间配置
        game_day_hours: float = 1.0,  # 1 游戏日的小时数，默认 1 小时
        daily_reset_hour: int = 0,  # 每日刷新时间点（小时）
        # 税收配置（统一使用税收系统的配置）
        tax_config: dict = None,  # 税收配置字典，包含开关、起征点、税率等
    ):
        self.bank_repo = bank_repo
        self.user_repo = user_repo
        self.log_repo = log_repo  # 日志仓储
        self.base_interest_rate = current_interest_rate  # 基础活期利率
        self.game_day_hours = game_day_hours  # 1 游戏日的小时数
        self.daily_reset_hour = daily_reset_hour  # 每日刷新时间点
        
        # 银行税收配置（使用税收系统统一配置）
        if tax_config is None:
            tax_config = {}
        self.tax_config = tax_config
        self.bank_tax_enabled = tax_config.get("is_tax", True)  # 是否启用税收
        self.bank_tax_threshold = tax_config.get("threshold", 1000000)  # 直接使用税收系统的起征点
        self.bank_tax_rate = tax_config.get("min_rate", 0.001)  # 直接使用税收系统的起点税率

        # 动态利率配置
        self.min_interest_rate = min_interest_rate  # 最低利率
        self.max_interest_rate = max_interest_rate  # 最高利率
        # 利率变化间隔 = 1 游戏日（与利息结算同步）
        self.rate_change_interval = int(self.game_day_hours * 3600)  # 利率变化间隔（秒）
        self.last_rate_update = get_server_now()  # 上次利率更新时间
        self.current_interest_rate = self.base_interest_rate  # 当前实际利率
        self._interest_period_rate = None

        # 利率波动幅度（随机因子）
        self.rate_volatility = rate_volatility  # 每次变化的最大波动幅度

        # 资金池影响参数
        self.pool_base_amount = pool_base_amount  # 资金池基准值
        self.pool_exponent = pool_exponent  # 资金池影响指数
        self.pool_factor_min = pool_factor_min  # 资金池因子最小值

        # 定期利率配置（动态计算）
        # 新的定期利率采用动态计算：利率 = min(基础利率 + 天数奖励，最高 8.00%)
        # 使用单调递增公式，存期越长利率越高
        self.max_fixed_rate = max_fixed_rate  # 最高定期利率
        self.base_fixed_rate = base_fixed_rate  # 基础定期利率
        # 分段利率配置：(天数阈值，该段每增加 1 天的利率增量)
        # 15天: 0.60%, 30天: 1.50%, 60天: 3.60%, 120天: 8.00%
        self.tiered_rates = [
            (15, 0.00036667),  # 1-15 天：每天 +0.0367% (15天达到 0.60%)
            (30, 0.0006),      # 16-30 天：每天 +0.0600% (30天达到 1.50%)
            (60, 0.0007),      # 31-60 天：每天 +0.0700% (60天达到 3.60%)
            (120, 0.00073333), # 61-120 天：每天 +0.0733% (120天达到 8.00%)
        ]

        # 线程锁，用于保护利率更新
        self._rate_lock = threading.Lock()

    def _ensure_naive(self, dt: datetime) -> datetime:
        return as_server_time(dt)

    def _get_game_day(self, dt: datetime = None) -> datetime:
        """
        获取指定时间对应的游戏日日期

        游戏日定义：从指定的刷新时间点（daily_reset_hour）开始到下一个刷新时间点之前

        Args:
            dt: 指定时间，默认为当前时间

        Returns:
            游戏日的开始时间点（时区无知）
        """
        if dt is None:
            dt = get_server_now()
        else:
            # 确保输入是时区无知的
            dt = self._ensure_naive(dt)

        # 创建今天的刷新时间点
        today_reset = dt.replace(
            hour=self.daily_reset_hour,
            minute=0,
            second=0,
            microsecond=0
        )

        # 如果当前时间已经过了今天的刷新时间点，返回今天的刷新时间点
        if dt >= today_reset:
            return today_reset
        else:
            # 否则返回昨天的刷新时间点
            return today_reset - timedelta(days=1)

    def _get_game_days_elapsed(self, start_date: datetime) -> int:
        """
        计算从指定时间到现在经过的游戏日数

        游戏日按 game_day_hours 计算，例如 game_day_hours=1 时，
        现实 1 小时 = 1 游戏日

        Args:
            start_date: 开始时间

        Returns:
            经过的游戏日数（整数）
        """
        if start_date is None:
            return 0

        # 确保 start_date 是 naive
        start_date_naive = self._ensure_naive(start_date)

        # 计算经过的现实时间（小时）
        now = get_server_now()
        hours_elapsed = (now - start_date_naive).total_seconds() / 3600

        # 转换为游戏日：现实小时数 / game_day_hours = 游戏日数
        # 例如：经过 24 现实小时，game_day_hours=1 时，= 24 游戏日
        game_days = int(hours_elapsed / self.game_day_hours)

        return max(0, game_days)

    def get_or_create_account(self, user_id: str, *, conn=None) -> BankAccount:
        """获取或创建银行账户"""
        account = self.bank_repo.get_account(user_id, conn=conn)
        if not account:
            account = self.bank_repo.create_account(user_id, conn=conn)
        return account

    def get_fixed_interest_rate(self, days: int) -> float:
        """
        获取指定天数的定期利率（动态计算，单调递增）

        利率计算公式：采用分段累进利率
        - 存期越长，利率越高
        - 72-96 天达到较高利率区间
        - 最高不超过 15%

        Args:
            days: 存款天数（游戏日）

        Returns:
            定期利率（小数形式，如 0.05 表示 5%）
        """
        if days <= 0:
            return 0.0

        # 分段累进计算
        rate = self.base_fixed_rate
        prev_tier_day = 0

        for tier_days, rate_per_day in self.tiered_rates:
            if days > tier_days:
                # 当前段已满，累加完整区间的利率
                rate += (tier_days - prev_tier_day) * rate_per_day
                prev_tier_day = tier_days
            else:
                # 在当前段内，按比例计算
                rate += (days - prev_tier_day) * rate_per_day
                break

        # 限制在最高利率以内
        return min(rate, self.max_fixed_rate)

    def calculate_dynamic_interest_rate(self) -> float:
        """计算动态活期利率（基于时间和资金池）"""
        import random

        with self._rate_lock:
            now = get_server_now()
            # 确保两个 datetime 都是时区无知的
            now = self._ensure_naive(now)
            last_rate_update = self._ensure_naive(self.last_rate_update)
            time_since_last_update = (now - last_rate_update).total_seconds()

            if time_since_last_update >= self.rate_change_interval:
                total_current_balance = self._get_total_current_balance()

                if total_current_balance > 0:
                    pool_factor = max(
                        self.pool_factor_min,
                        1.0 - (total_current_balance / self.pool_base_amount) ** self.pool_exponent
                    )
                else:
                    pool_factor = 1.0

                time_factor = random.uniform(-self.rate_volatility, self.rate_volatility)
                new_rate = self.base_interest_rate * pool_factor + time_factor
                new_rate = max(self.min_interest_rate, min(self.max_interest_rate, new_rate))

                self.current_interest_rate = new_rate
                self.last_rate_update = now

                logger.info(f"活期利率更新：{new_rate*100:.3f}% (资金池：{total_current_balance:,})")

        return self.current_interest_rate

    def _get_total_current_balance(self) -> int:
        """获取所有用户的活期存款总额"""
        try:
            conn = self.bank_repo._get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT SUM(current_balance) FROM bank_accounts")
            result = cursor.fetchone()
            return result[0] if result[0] else 0
        except Exception as e:
            logger.error(f"获取活期存款总额失败：{e}")
            return 0

    def latest_interest_boundary(self, now: datetime) -> datetime:
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        interval = max(1, self.rate_change_interval)
        elapsed = int((now - midnight).total_seconds())
        return midnight + timedelta(seconds=elapsed // interval * interval)

    def _get_settlement_countdown(self) -> str:
        """Return the remaining time until the next current-interest boundary."""
        now = get_server_now()
        boundary = self.latest_interest_boundary(now)
        tomorrow = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        next_settlement = min(boundary + timedelta(seconds=max(1, self.rate_change_interval)), tomorrow)
        remaining_minutes = int((next_settlement - now).total_seconds() / 60)
        if remaining_minutes < 60:
            return f"{remaining_minutes} 分钟"
        if remaining_minutes < 1440:
            return f"{remaining_minutes / 60:.1f} 小时"
        return f"{remaining_minutes / 1440:.1f} 游戏日"

    def get_interest_rate_info(self) -> str:
        """获取当前利率信息"""
        current_rate = self.calculate_dynamic_interest_rate()
        rate_percent = current_rate * 100

        if current_rate > self.base_interest_rate:
            trend = "📈 上升"
        elif current_rate < self.base_interest_rate:
            trend = "📉 下降"
        else:
            trend = "➡️ 平稳"

        total_balance = self._get_total_current_balance()

        # 计算几个典型天数的定期利率示例
        rate_examples = []
        for days in [1, 7, 15, 30, 60]:
            r = self.get_fixed_interest_rate(days)
            rate_examples.append(f"{days}天 {r*100:.2f}%")

        return (
            f"📊 活期利率信息\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💰 当前利率：{rate_percent:.3f}% {trend}\n"
            f"📦 基础利率：{self.base_interest_rate*100:.3f}%\n"
            f"💵 银行资金池：{total_balance:,} 金币\n"
            f"📅 下次更新：{(self.last_rate_update + timedelta(seconds=self.rate_change_interval)).strftime('%H:%M:%S')}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💡 提示：资金池越大，利率越低；资金池越小，利率越高\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📈 定期利率参考：{', '.join(rate_examples)}\n"
            f"💎 最高利率：{self.max_fixed_rate*100:.1f}%"
        )

    def _deposit(self, record):
        uid = record.user_id
        amount = record.amount
        try:
            with self.bank_repo.write_transaction() as conn:
                user = self.user_repo.get_by_id(uid, conn=conn)
                if not user:
                    return None, "❌ 找不到玩家资料，请确认已注册"
                if not self.user_repo.apply_balance_delta(
                    conn, uid, coins_delta=-amount, required_coins=amount,
                ):
                    return None, f"❌ 金币不足，当前金币：{user.coins:,}"

                self.get_or_create_account(uid, conn=conn)
                current = amount if record.deposit_type == DepositType.CURRENT else 0
                if not self.bank_repo.adjust_deposit_balances(
                    conn, uid, current_delta=current, fixed_delta=amount - current,
                ):
                    raise sqlite3.IntegrityError("银行账户余额更新失败")
                record.record_id = self.bank_repo.create_deposit_record(record, conn=conn)
                account = self.bank_repo.get_account(uid, conn=conn)
        except sqlite3.Error:
            logger.error(f"银行存款失败 ({uid})", exc_info=True)
            return None, "❌ 存款失败，请稍后重试"

        self.user_repo.record_balance_statistics(uid, -amount, source="user_balance_update")
        return account, None

    @account_action
    def deposit_current(self, user_id: str, amount: int) -> Tuple[bool, str, Optional[DepositRecord]]:
        if amount <= 0:
            return False, "❌ 存款金额必须大于 0", None

        record = DepositRecord(
            user_id=user_id, deposit_type=DepositType.CURRENT, amount=amount,
            interest_rate=self.current_interest_rate, start_date=get_server_now(), status="completed",
        )
        account, error = self._deposit(record)
        if error:
            return False, error, None
        return True, (
            f"✅ 活期存款成功！\n"
            f"💰 存款金额：{amount:,} 金币\n"
            f"📈 当前利率：{record.interest_rate*100:.2f}%\n"
            f"📊 活期余额：{account.current_balance:,} 金币\n"
            f"💡 提示：利息按游戏日自动结算并加入本金，实现复利收益"
        ), record

    @account_action
    def deposit_fixed(self, user_id: str, amount: int, days: int) -> Tuple[bool, str, Optional[DepositRecord]]:
        if amount <= 0:
            return False, "❌ 存款金额必须大于 0", None
        if days <= 0:
            return False, "❌ 存款天数必须大于 0", None

        now = get_server_now()
        actual_hours = days * self.game_day_hours
        interest_rate = self.get_fixed_interest_rate(days)
        record = DepositRecord(
            user_id=user_id, deposit_type=DepositType.FIXED, amount=amount,
            interest_rate=interest_rate, term_days=days, start_date=now,
            end_date=now + timedelta(hours=actual_hours), status="active",
        )
        account, error = self._deposit(record)
        if error:
            return False, error, None
        return True, (
            f"✅ 定期存款成功！\n"
            f"💰 存款金额：{amount:,} 金币\n"
            f"📅 存款天数：{days} 游戏日\n"
            f"🕐 到期时间：{actual_hours:.1f} 现实小时\n"
            f"📈 执行利率：{interest_rate*100:.2f}%\n"
            f"🎁 预计利息：{round(amount * interest_rate):,} 金币\n"
            f"🔖 存款 编号：#{record.record_id}\n"
            f"📊 定期余额：{account.fixed_balance:,} 金币"
        ), record

    @account_action
    def withdraw_current(self, user_id: str, amount: int) -> Tuple[bool, str]:
        if amount <= 0:
            return False, "❌ 取款金额必须大于 0"

        try:
            with self.bank_repo.write_transaction() as conn:
                if not self.user_repo.get_by_id(user_id, conn=conn):
                    return False, "❌ 找不到玩家资料，请确认已注册"
                account = self.bank_repo.get_account(user_id, conn=conn)
                if not account:
                    return False, "❌ 银行账户不存在"
                if not self.bank_repo.adjust_deposit_balances(conn, user_id, current_delta=-amount):
                    return False, f"❌ 余额不足，当前余额：{account.current_balance:,} 金币"
                if not self.user_repo.apply_balance_delta(conn, user_id, coins_delta=amount):
                    raise sqlite3.IntegrityError("金币无法入账")
        except sqlite3.Error:
            logger.error(f"活期取款失败 ({user_id})", exc_info=True)
            return False, "❌ 取款失败，请稍后重试"

        self.user_repo.record_balance_statistics(user_id, amount, source="user_balance_update")
        return True, (
            f"✅ 活期取款成功！\n"
            f"💰 取款金额：{amount:,} 金币\n"
            f"📊 活期余额：{account.current_balance - amount:,} 金币\n"
            f"⏰ 下次利息结算：{self._get_settlement_countdown()}\n"
            f"💡 提示：利息按游戏日自动结算并加入本金，实现复利收益"
        )

    @account_action
    def withdraw_all_matured_fixed(self, user_id: str) -> Tuple[bool, str]:
        try:
            with self.bank_repo.write_transaction() as conn:
                if not self.user_repo.get_by_id(user_id, conn=conn):
                    return False, "❌ 找不到玩家资料，请确认已注册"
                records = self.bank_repo.get_deposit_records_by_user(
                    user_id, DepositType.FIXED, "active", conn=conn,
                )
                if not records:
                    return False, "❌ 你没有定期存款"

                now = get_server_now()
                matured = [record for record in records if record.end_date and self._ensure_naive(record.end_date) <= now]
                if not matured:
                    upcoming = sorted(records, key=lambda record: self._ensure_naive(record.end_date) or now)[:5]
                    message = "💡 你的定期存款尚未到期\n\n📅 最近到期的定期存款:\n"
                    for index, record in enumerate(upcoming, 1):
                        if record.end_date:
                            hours = (self._ensure_naive(record.end_date) - now).total_seconds() / 3600
                            message += (
                                f"  {index}. #{record.record_id} - {record.amount:,} 金币，{record.term_days}游戏日\n"
                                f"     💰 利率：{record.interest_rate*100:.2f}%\n"
                                f"     ⏰ 剩余：{hours:.1f} 小时\n\n"
                            )
                    return False, message

                principal = sum(record.amount for record in matured)
                account = self.bank_repo.get_account(user_id, conn=conn)
                if not account or not self.bank_repo.adjust_deposit_balances(
                    conn, user_id, fixed_delta=-principal,
                ):
                    return False, "❌ 定期存款余额不足，暂时无法取出，请联系管理员核对"

                withdrawal = principal
                total_tax = 0
                details = []
                settled_at = get_now()
                for record in matured:
                    interest = round(record.amount * record.interest_rate)
                    tax = 0
                    if self.bank_tax_enabled and record.amount >= self.bank_tax_threshold:
                        tax = round(interest * self.bank_tax_rate)
                    net_interest = interest - tax
                    total_tax += tax
                    withdrawal += net_interest
                    tax_info = f" (税收 {tax:,})" if tax else ""
                    details.append(f"#{record.record_id}: {record.amount:,} 金币 (+{net_interest:,} 利息{tax_info})")

                    if tax > 0 and self.log_repo:
                        self.log_repo.add_tax_record_in_transaction(conn, TaxRecord(
                            tax_id=0, user_id=user_id, tax_amount=tax, tax_rate=self.bank_tax_rate,
                            original_amount=interest, balance_after=record.amount + net_interest,
                            timestamp=settled_at, tax_type=f"定期利息税（本金 {record.amount:,}）",
                        ))
                    record.status = "withdrawn"
                    record.interest_earned = net_interest
                    if not self.bank_repo.update_deposit_record(record, expected_status="active", conn=conn):
                        raise sqlite3.IntegrityError("存款记录状态已变化")

                if not self.user_repo.apply_balance_delta(conn, user_id, coins_delta=withdrawal):
                    raise sqlite3.IntegrityError("金币无法入账")
        except sqlite3.Error:
            logger.error(f"定期取款失败 ({user_id})", exc_info=True)
            return False, "❌ 取款失败，请稍后重试"

        self.user_repo.record_balance_statistics(user_id, withdrawal, source="user_balance_update")
        details_text = "\n".join(details)
        tax_info = f"\n💸 利息税收：{total_tax:,} 金币" if total_tax else ""
        return True, (
            f"✅ 定期取款成功！\n"
            f"📦 取出笔数：{len(matured)} 笔\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"{details_text}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💰 总取款：{withdrawal:,} 金币{tax_info}\n"
            f"📊 定期余额：{account.fixed_balance - principal:,} 金币"
        )

    def get_deposit_details(self, user_id: str) -> Tuple[bool, str]:
        """
        获取存款详情

        返回：(成功标志，消息)
        """
        # 获取银行账户
        account = self.bank_repo.get_account(user_id)
        if not account:
            return False, "❌ 银行账户不存在，请先进行存款操作开户"

        # 活期存款余额（含已结算利息）
        current_balance = account.current_balance

        # 获取定期存款记录
        fixed_records = self.bank_repo.get_deposit_records_by_user(
            user_id, DepositType.FIXED, "active"
        )
        fixed_total_principal = sum(r.amount for r in fixed_records)

        # 计算总本金
        total_principal = current_balance + fixed_total_principal

        # 构建消息
        message = "📊 存款详情\n"
        message += "━━━━━━━━━━━━━━━━━━\n\n"

        message += "💰 活期存款:\n"
        message += f"  • 当前余额：{current_balance:,} 金币\n"
        message += "  • 说明：利息自动结算并滚入本金，实现复利收益\n"
        message += "\n"

        message += "💎 定期存款:\n"
        message += f"  • 存入本金：{fixed_total_principal:,} 金币\n"
        if fixed_records:
            message += f"  • 存款笔数：{len(fixed_records)} 笔\n"
            # 显示每笔定期的详细信息
            message += "\n  存款明细:\n"
            for i, record in enumerate(fixed_records[:5], 1):  # 只显示最近 5 笔
                status_icon = "⚠️" if record.is_matured() else "🔒"
                message += f"    {i}. {status_icon} #{record.record_id} - {record.amount:,} 金币 "
                message += f"({record.term_days}天，利率{record.interest_rate*100:.1f}%)\n"
            if len(fixed_records) > 5:
                message += f"    ... 还有 {len(fixed_records) - 5} 笔\n"

        message += f"\n━━━━━━━━━━━━━━━━━━\n"
        message += f"📊 总资产：{total_principal:,} 金币"

        return True, message

    def get_account_info(self, user_id: str) -> Tuple[bool, str]:
        """
        获取银行账户信息

        Args:
            user_id: 用户 ID

        Returns:
            (成功标志，消息文本)
        """
        account = self.bank_repo.get_account(user_id)
        if not account:
            return False, "❌ 银行账户不存在，请先进行存款操作开户"

        fixed_records = self.bank_repo.get_deposit_records_by_user(
            user_id, DepositType.FIXED, "active"
        )

        matured_count = sum(1 for r in fixed_records if r.is_matured())
        settlement_countdown = self._get_settlement_countdown()

        # 构建消息
        message = "🏦 银行账户信息\n"
        message += "━━━━━━━━━━━━━━━━━━\n"
        message += f"💰 活期余额：{account.current_balance:,} 金币\n"
        
        if account.fixed_balance > 0:
            message += f"💎 定期余额：{account.fixed_balance:,} 金币\n"
            if matured_count > 0:
                message += f"⚠️ 提示：{matured_count} 笔定期存款已到期，请及时取出！\n"
        
        message += f"📊 总资产：{account.current_balance + account.fixed_balance:,} 金币\n"
        message += "━━━━━━━━━━━━━━━━━━\n"
        message += f"⏰ 下次结息：{settlement_countdown}\n"
        message += f"📈 活期利率：{self.current_interest_rate*100:.3f}%\n"
        
        # 显示定期利率参考
        rate_examples = []
        for days in [7, 15, 30, 60, 96]:
            r = self.get_fixed_interest_rate(days)
            rate_examples.append(f"{days}天{r*100:.1f}%")
        message += f"📅 定期利率：{', '.join(rate_examples)}\n"
        message += f"💎 最高利率：{self.max_fixed_rate*100:.1f}%\n"
        message += "━━━━━━━━━━━━━━━━━━\n"
        message += "💡 说明:\n"
        message += "• 活期利息按游戏日自动结算并滚入本金，实现复利收益\n"
        message += "• 定期存款利率随存期增长，最高可达 15%\n"
        message += "• 利率根据银行资金池动态调整"

        return True, message

    def run_interest_period(self, slot, should_stop):
        if self._interest_period_rate is None or self._interest_period_rate[0] != slot:
            self._interest_period_rate = (slot, self.calculate_dynamic_interest_rate())
        _, rate = self._interest_period_rate
        failed = 0
        total_interest = 0
        for user_id in self.bank_repo.get_interest_account_ids():
            if should_stop() or self.latest_interest_boundary(get_server_now()) != slot:
                return
            try:
                total_interest += self._settle_current_interest(user_id, slot, rate)
            except Exception:
                failed += 1
                logger.error(f"活期利息结算失败 ({user_id})", exc_info=True)
        logger.info(f"活期利息结算完成，时点 {slot}，共计 {total_interest} 金币")
        if failed:
            raise RuntimeError(f"{failed} 个账户的活期利息等待重试")

    @account_action
    def _settle_current_interest(self, user_id, slot, rate):
        with self.bank_repo.write_transaction() as conn:
            if self.latest_interest_boundary(get_server_now()) != slot:
                return 0
            account = self.bank_repo.get_account(user_id, conn=conn)
            if not account or account.current_balance <= 0:
                return 0
            last_settled = self._ensure_naive(account.last_interest_date)
            if last_settled is not None and last_settled >= slot:
                return 0

            interest = round(account.current_balance * rate)
            tax_amount = 0
            if self.bank_tax_enabled and account.current_balance >= self.bank_tax_threshold:
                tax_amount = round(interest * self.bank_tax_rate)
            net_interest = interest - tax_amount
            self.bank_repo.credit_current_interest(conn, user_id, net_interest, slot)
            if tax_amount > 0 and self.log_repo:
                self.log_repo.add_tax_record_in_transaction(conn, TaxRecord(
                    tax_id=0, user_id=user_id, tax_amount=tax_amount, tax_rate=self.bank_tax_rate,
                    original_amount=interest, balance_after=account.current_balance + net_interest,
                    timestamp=get_now(), tax_type=f"活期利息税（余额 {account.current_balance:,}）",
                ))
        return net_interest
