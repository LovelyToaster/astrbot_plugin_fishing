"""
借贷系统服务层
"""
from ..utils import get_server_now, as_server_time

import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta
from typing import List, Tuple

from astrbot.api import logger

from ..repositories.sqlite_loan_repo import SqliteLoanRepository
from ..repositories.sqlite_user_repo import SqliteUserRepository
from ..domain.loan_models import Loan
from .account_lock import locked_accounts


class LoanService:
    """借贷业务逻辑服务"""

    def __init__(
        self,
        loan_repo: SqliteLoanRepository,
        user_repo: SqliteUserRepository,
        default_interest_rate: float = 0.05,
        system_loan_ratio: float = 0.10,
        system_loan_days: int = 7
    ):
        self.loan_repo = loan_repo
        self.user_repo = user_repo
        self.default_interest_rate = default_interest_rate
        self.system_loan_ratio = system_loan_ratio  # 系统借款比例（历史最高金币的10%）
        self.system_loan_days = system_loan_days  # 系统借款期限（天）

    def _move_principal(self, conn, lender_id, borrower_id, principal):
        if not self.user_repo.apply_balance_delta(
            conn, lender_id, coins_delta=-principal, required_coins=principal,
        ):
            raise sqlite3.IntegrityError("放贷人余额无法扣款")
        if not self.user_repo.apply_balance_delta(conn, borrower_id, coins_delta=principal):
            raise sqlite3.IntegrityError("借款人余额无法入账")

    @staticmethod
    def _local_time(value):
        return as_server_time(value)

    def create_loan(
        self,
        lender_id: str,
        borrower_id: str,
        principal: int,
        interest_rate: float = None
    ) -> Tuple[bool, str, Loan]:
        """
        创建借条
        
        返回: (成功标志, 消息, 借条对象)
        """
        # 参数验证
        if lender_id == borrower_id:
            return False, "❌ 不能借钱给自己", None
        
        if principal <= 0:
            return False, "❌ 借款金额必须大于0", None

        # 使用默认利率或自定义利率
        if interest_rate is None:
            interest_rate = self.default_interest_rate

        # 计算应还金额
        due_amount = int(principal * (1 + interest_rate))

        # 创建借条对象
        loan = Loan(
            lender_id=lender_id,
            borrower_id=borrower_id,
            principal=principal,
            interest_rate=interest_rate,
            borrowed_at=get_server_now(),
            due_amount=due_amount,
            repaid_amount=0,
            status="pending" if lender_id != "SYSTEM" else "active"
        )

        try:
            # 如果是玩家间借款，先不扣款，只创建待确认记录
            if lender_id != "SYSTEM":
                loan_id = self.loan_repo.create_loan(loan)
                loan.loan_id = loan_id
                logger.info(f"创建待确认借条: {lender_id} -> {borrower_id}, 本金: {principal}")
                return True, (
                    f"📝 借款申请已发起！\n"
                    f"👤 借款人：{borrower_id}\n"
                    f"💰 金额：{principal:,} 金币\n"
                    f"📈 利率：{interest_rate*100:.2f}%\n"
                    f"🔖 借条编号：#{loan_id}\n\n"
                    f"💡 请借款人输入「确认借款 #{loan_id}」以领取金币。"
                ), loan

            with locked_accounts(lender_id, borrower_id), self.loan_repo.write_transaction() as conn:
                if self.loan_repo.get_repayable_loans(borrower_id, lender_id="SYSTEM", conn=conn):
                    return False, "❌ 你已有未还清的系统借款", None
                lender = self.user_repo.get_by_id(lender_id, conn=conn)
                if not lender:
                    return False, "❌ 放贷人账户不存在", None
                if lender.coins < principal:
                    return False, f"❌ 你的金币不足，当前余额：{lender.coins:,} 金币", None
                if not self.user_repo.get_by_id(borrower_id, conn=conn):
                    return False, "❌ 借款人账户不存在", None
                self._move_principal(conn, lender_id, borrower_id, principal)
                loan_id = self.loan_repo.create_loan(loan, conn=conn)
                loan.loan_id = loan_id

            logger.info(f"创建借条成功: {lender_id} -> {borrower_id}, 本金: {principal}, 利率: {interest_rate}")
            return True, f"✅ 借款成功！\n💰 本金：{principal:,} 金币\n📈 利率：{interest_rate*100:.2f}%\n💵 应还：{due_amount:,} 金币\n🔖 借条编号：#{loan_id}", loan

        except Exception as e:
            logger.error(f"创建借条失败: {e}")
            return False, f"❌ 创建借条失败：{str(e)}", None

    def confirm_loan(self, loan_id: int, user_id: str) -> Tuple[bool, str]:
        try:
            candidate = self.loan_repo.get_loan_by_id(loan_id)
            if not candidate:
                return False, "❌ 借条不存在"
            if candidate.borrower_id != user_id:
                return False, "❌ 你不是这笔借款的借款人"

            with locked_accounts(candidate.lender_id, user_id), self.loan_repo.write_transaction() as conn:
                loan = self.loan_repo.get_loan_by_id(loan_id, conn=conn)
                if not loan or loan.borrower_id != user_id or loan.lender_id != candidate.lender_id:
                    return False, "❌ 借条已变化，请重试"
                if loan.status != "pending":
                    return False, f"❌ 该借条状态为 {loan.status}，无法确认"
                now = get_server_now()
                if not loan.created_at:
                    return False, "❌ 借条申请时间无效，无法确认"
                if now > self._local_time(loan.created_at) + timedelta(hours=24):
                    self.loan_repo.update_loan_repayment(loan_id, 0, "cancelled", conn=conn)
                    return False, "❌ 该借款申请已超过24小时，已自动失效"

                lender = self.user_repo.get_by_id(loan.lender_id, conn=conn)
                if not lender:
                    return False, "❌ 放贷人账户不存在"
                if lender.coins < loan.principal:
                    return False, "❌ 放贷人账户金币不足，该借条已失效"
                if not self.user_repo.get_by_id(user_id, conn=conn):
                    return False, "❌ 借款人账户不存在"
                self._move_principal(conn, loan.lender_id, user_id, loan.principal)
                if not self.loan_repo.activate_loan(conn, loan_id, now):
                    raise sqlite3.IntegrityError("借条状态已变化")
        except sqlite3.Error:
            logger.error(f"确认借条失败 (#{loan_id})", exc_info=True)
            return False, "❌ 确认失败，请稍后重试"

        return True, f"✅ 借款确认成功！你已收到 {loan.principal:,} 金币。"

    def _apply_repayments(self, conn, borrower_id, loans, budget, *, preserve_status=False, credit_system=False):
        remaining = budget
        payments = []
        credits = defaultdict(int)
        for loan in loans:
            if remaining <= 0:
                break
            payment = min(remaining, loan.remaining_amount())
            if payment <= 0:
                continue
            repaid = loan.repaid_amount + payment
            paid = repaid >= loan.due_amount
            status = "paid" if paid else loan.status if preserve_status else "active"
            if not self.loan_repo.update_loan_repayment(loan.loan_id, repaid, status, conn=conn):
                raise sqlite3.IntegrityError("借条还款记录无法更新")
            if not loan.is_system_loan() or credit_system:
                credits[loan.lender_id] += payment
            payments.append((loan, payment, paid))
            remaining -= payment

        total = budget - remaining
        if total and not self.user_repo.apply_balance_delta(
            conn, borrower_id, coins_delta=-total, required_coins=total,
        ):
            raise sqlite3.IntegrityError("借款人余额无法扣款")
        for lender, payment in credits.items():
            if not self.user_repo.apply_balance_delta(conn, lender, coins_delta=payment):
                raise sqlite3.IntegrityError(f"放贷人余额无法入账 ({lender})")
        return total, payments

    def repay_all_loans(self, borrower_id: str) -> Tuple[bool, str]:
        try:
            candidates = self.loan_repo.get_repayable_loans(borrower_id)
            lenders = {loan.lender_id for loan in candidates if not loan.is_system_loan()}
            with locked_accounts(borrower_id, *lenders), self.loan_repo.write_transaction() as conn:
                borrower = self.user_repo.get_by_id(borrower_id, conn=conn)
                if not borrower or borrower.coins <= 0:
                    return False, "❌ 你兜里一分钱都没有，还什么债呀"
                loans = self.loan_repo.get_repayable_loans(borrower_id, conn=conn)
                if not loans:
                    return True, "✅ 你目前没有欠债，无债一身轻！"
                if any(not loan.is_system_loan() and loan.lender_id not in lenders for loan in loans):
                    return False, "❌ 欠款列表已变化，请重试"
                loans.sort(key=lambda loan: (
                    not loan.is_system_loan(), -loan.interest_rate,
                    self._local_time(loan.borrowed_at) if loan.borrowed_at else datetime.min, loan.loan_id,
                ))
                total, payments = self._apply_repayments(
                    conn, borrower_id, loans, borrower.coins, preserve_status=True,
                )
        except sqlite3.Error:
            logger.error(f"一键还债失败 ({borrower_id})", exc_info=True)
            return False, "❌ 一键还债失败，请稍后重试"

        details = []
        for loan, payment, _ in payments:
            lender = "系统" if loan.is_system_loan() else f"玩家({loan.lender_id})"
            details.append(f"#{loan.loan_id}({lender}): {payment:,}")
        return True, (
            f"🏦 **一键还债结算**\n💰 总计偿还：{total:,} 金币\n"
            f"👛 剩余余额：{borrower.coins - total:,} 金币\n\n📝 详情：\n" + "\n".join(details)
        )

    def repay_loan(self, borrower_id: str, lender_id: str, amount: int) -> Tuple[bool, str]:
        if amount <= 0:
            return False, "❌ 还款金额必须大于0"

        lender_name = "系统" if lender_id == "SYSTEM" else "对方"
        try:
            with locked_accounts(borrower_id, lender_id), self.loan_repo.write_transaction() as conn:
                borrower = self.user_repo.get_by_id(borrower_id, conn=conn)
                if not borrower:
                    return False, "❌ 借款人账户不存在"
                if borrower.coins < amount:
                    return False, f"❌ 你的金币不足，当前余额：{borrower.coins:,} 金币"
                loans = self.loan_repo.get_repayable_loans(borrower_id, lender_id=lender_id, conn=conn)
                if not loans:
                    return False, f"❌ 你没有欠{lender_name}的借条"
                total, payments = self._apply_repayments(conn, borrower_id, loans, amount)
                remaining = sum(loan.remaining_amount() for loan in loans) - total
        except sqlite3.Error:
            logger.error(f"还款失败 ({borrower_id} → {lender_id})", exc_info=True)
            return False, "❌ 还款失败，请稍后重试"

        message = f"✅ 还款成功！\n💰 已还：{total:,} 金币"
        paid_ids = [f"#{loan.loan_id}" for loan, _, paid in payments if paid]
        if paid_ids:
            message += f"\n🎉 已还清借条：{', '.join(paid_ids)}"
        if remaining > 0:
            message += f"\n📋 剩余欠款：{remaining:,} 金币"
        else:
            message += f"\n🎊 已还清所有欠{lender_name}的借条！"
        return True, message

    def force_collect(self, lender_id: str, borrower_id: str, amount: int = None) -> Tuple[bool, str]:
        if amount is not None and amount <= 0:
            return False, "❌ 收款金额必须大于0"
        try:
            with locked_accounts(lender_id, borrower_id), self.loan_repo.write_transaction() as conn:
                loans = self.loan_repo.get_repayable_loans(
                    borrower_id, lender_id=lender_id, include_overdue=False, conn=conn,
                )
                if not loans:
                    return False, "❌ 对方没有欠你的借条"
                debt = sum(loan.remaining_amount() for loan in loans)
                requested = debt if amount is None else min(amount, debt)
                borrower = self.user_repo.get_by_id(borrower_id, conn=conn)
                if not borrower:
                    return False, "❌ 借款人账户不存在"
                available = min(requested, borrower.coins)
                if available <= 0:
                    return False, "❌ 对方金币余额为0，无法收款"
                total, payments = self._apply_repayments(
                    conn, borrower_id, loans, available, credit_system=True,
                )
        except sqlite3.Error:
            logger.error(f"强制收款失败 ({lender_id} ← {borrower_id})", exc_info=True)
            return False, "❌ 强制收款失败，请稍后重试"

        message = f"✅ 强制收款成功！\n💰 已收：{total:,} 金币"
        paid_ids = [f"#{loan.loan_id}" for loan, _, paid in payments if paid]
        if paid_ids:
            message += f"\n🎉 已还清借条：{', '.join(paid_ids)}"
        if debt > total:
            message += f"\n📋 剩余欠款：{debt - total:,} 金币"
        if total < requested:
            message += f"\n⚠️ 对方余额不足，仅收到 {total:,} / {requested:,} 金币"
        return True, message

    def _get_active_and_overdue_loans(self, user_id: str, role: str) -> List[Loan]:
        """获取用户的活跃+逾期借条（统一查询避免遗漏）"""
        if role == "lender":
            active = self.loan_repo.get_loans_by_lender(user_id, status="active")
            overdue = self.loan_repo.get_loans_by_lender(user_id, status="overdue")
        else:
            active = self.loan_repo.get_loans_by_borrower(user_id, status="active")
            overdue = self.loan_repo.get_loans_by_borrower(user_id, status="overdue")
        # 去重合并
        seen = set()
        result = []
        for loan in active + overdue:
            if loan.loan_id not in seen:
                seen.add(loan.loan_id)
                result.append(loan)
        return result

    def get_user_loans_summary(self, user_id: str) -> str:
        """获取用户借贷汇总信息"""
        # 作为放贷人的借条（包含逾期）
        lent_loans = self._get_active_and_overdue_loans(user_id, "lender")
        total_lent = sum(loan.principal for loan in lent_loans)
        total_receivable = sum(loan.remaining_amount() for loan in lent_loans)

        # 作为借款人的借条（包含逾期）
        borrowed_loans = self._get_active_and_overdue_loans(user_id, "borrower")
        total_borrowed = sum(loan.principal for loan in borrowed_loans)
        total_payable = sum(loan.remaining_amount() for loan in borrowed_loans)

        msg = "📊 你的借贷汇总\n\n"
        msg += f"💸 放贷中：{len(lent_loans)} 笔\n"
        msg += f"   本金：{total_lent:,} 金币\n"
        msg += f"   应收：{total_receivable:,} 金币\n\n"
        msg += f"💰 借款中：{len(borrowed_loans)} 笔\n"
        msg += f"   本金：{total_borrowed:,} 金币\n"
        msg += f"   应还：{total_payable:,} 金币\n"

        return msg

    def get_all_loans_list(self, user_id: str = None) -> str:
        """获取所有借条列表（可选过滤某个用户，包含逾期借条）"""
        if user_id:
            lent_loans = self._get_active_and_overdue_loans(user_id, "lender")
            borrowed_loans = self._get_active_and_overdue_loans(user_id, "borrower")
            all_loans = lent_loans + borrowed_loans
            
            # 去重（避免同一笔借条出现两次）
            seen = set()
            unique_loans = []
            for loan in all_loans:
                if loan.loan_id not in seen:
                    seen.add(loan.loan_id)
                    unique_loans.append(loan)
            
            loans = sorted(unique_loans, key=lambda x: x.borrowed_at, reverse=True)
        else:
            loans = self.loan_repo.get_all_active_loans()

        if not loans:
            return "📋 当前没有进行中的借条"

        msg = "📋 借条列表\n\n"
        for i, loan in enumerate(loans[:20], 1):  # 限制显示20条
            remaining = loan.remaining_amount()
            
            # 实时检查逾期状态
            if loan.is_overdue() and loan.status == "active":
                self.loan_repo.update_loan_repayment(loan.loan_id, loan.repaid_amount, "overdue")
                loan.status = "overdue"
            
            # 状态标识
            status_icon = ""
            if loan.is_system_loan():
                if loan.status == "overdue":
                    status_icon = "🔴逾期"
                elif loan.due_date:
                    days_left = (loan.due_date - get_server_now()).days
                    if days_left <= 1:
                        status_icon = "⏰紧急"
                    elif days_left <= 3:
                        status_icon = "⚠️即将到期"
            
            msg += f"{i}. 借条 #{loan.loan_id} {status_icon}\n"
            
            # 放贷人显示
            lender_display = "系统" if loan.lender_id == "SYSTEM" else loan.lender_id
            msg += f"   放贷人：{lender_display}\n"
            msg += f"   借款人：{loan.borrower_id}\n"
            msg += f"   本金：{loan.principal:,} 金币\n"
            msg += f"   利率：{loan.interest_rate*100:.2f}%\n"
            msg += f"   应还：{loan.due_amount:,} 金币\n"
            msg += f"   已还：{loan.repaid_amount:,} 金币\n"
            msg += f"   剩余：{remaining:,} 金币\n"
            
            # 系统借款显示期限
            if loan.is_system_loan() and loan.due_date:
                days_left = (loan.due_date - get_server_now()).days
                hours_left = int((loan.due_date - get_server_now()).total_seconds() / 3600)
                
                if days_left > 0:
                    msg += f"   ⏰ 剩余：{days_left}天\n"
                elif hours_left > 0:
                    msg += f"   ⏰ 剩余：{hours_left}小时\n"
                else:
                    msg += f"   ⏰ 已逾期\n"
                    
            msg += f"   时间：{loan.borrowed_at.strftime('%Y-%m-%d %H:%M')}\n\n"

        if len(loans) > 20:
            msg += f"... 还有 {len(loans) - 20} 笔借条未显示"

        return msg

    def borrow_from_system(self, borrower_id: str, amount: int = None) -> Tuple[bool, str, Loan]:
        """
        向系统借款
        
        amount为None时自动借最大额度
        返回: (成功标志, 消息, 借条对象)
        """
        try:
            with locked_accounts(borrower_id), self.loan_repo.write_transaction() as conn:
                # 检查借款人账户
                borrower = self.user_repo.get_by_id(borrower_id, conn=conn)
                if not borrower:
                    return False, "❌ 账户不存在", None

                # 检查是否已有未还清的系统借款
                existing_loan = self.loan_repo.get_active_system_loan(borrower_id, conn=conn)
                if existing_loan:
                    remaining = existing_loan.remaining_amount()
                    return False, f"❌ 你已有未还清的系统借款\n💰 剩余欠款：{remaining:,} 金币\n💡 请先还清后再借款", None

                # 检查是否有逾期借款
                if self.loan_repo.has_overdue_system_loan(borrower_id, conn=conn):
                    return False, "❌ 你有逾期未还的系统借款，暂时无法借款\n💡 请先还清逾期欠款", None

                # 计算可借额度（历史最高金币的10%）
                max_coins = getattr(borrower, 'max_coins', borrower.coins)
                max_borrow_amount = int(max_coins * self.system_loan_ratio)

                if max_borrow_amount <= 0:
                    return False, "❌ 你的借款额度不足\n💡 额度 = 历史最高金币 × 10%\n💡 多赚点金币再来吧~", None

                # 确定借款金额
                if amount is None:
                    amount = max_borrow_amount
                else:
                    if amount <= 0:
                        return False, "❌ 借款金额必须大于0", None
                    if amount > max_borrow_amount:
                        return False, f"❌ 借款金额超出额度\n💰 你的最大额度：{max_borrow_amount:,} 金币\n💡 额度 = 历史最高金币({max_coins:,}) × 10%", None

                # 计算应还金额和还款期限
                due_amount = int(amount * (1 + self.default_interest_rate))
                due_date = get_server_now() + timedelta(days=self.system_loan_days)

                # 创建系统借条
                loan = Loan(
                    lender_id="SYSTEM",
                    borrower_id=borrower_id,
                    principal=amount,
                    interest_rate=self.default_interest_rate,
                    borrowed_at=get_server_now(),
                    due_amount=due_amount,
                    repaid_amount=0,
                    status="active",
                    due_date=due_date
                )

                if not self.user_repo.apply_balance_delta(conn, borrower_id, coins_delta=amount):
                    raise sqlite3.IntegrityError("系统借款无法入账")
                loan_id = self.loan_repo.create_loan(loan, conn=conn)
                loan.loan_id = loan_id

            logger.info(f"系统借款成功: {borrower_id}, 金额: {amount}, 期限: {self.system_loan_days}天")
            
            return True, (
                f"✅ 系统借款成功！\n"
                f"💰 本金：{amount:,} 金币\n"
                f"📈 利率：{self.default_interest_rate*100:.2f}%\n"
                f"💵 应还：{due_amount:,} 金币\n"
                f"⏰ 还款期限：{due_date.strftime('%Y-%m-%d %H:%M')}\n"
                f"⚠️ 逾期将禁止参与骰宝和擦弹游戏\n"
                f"🔖 借条编号：#{loan_id}"
            ), loan

        except Exception as e:
            logger.error(f"系统借款失败: {e}")
            return False, f"❌ 系统借款失败：{str(e)}", None

    def check_user_overdue_status(self, user_id: str) -> Tuple[bool, str]:
        """
        检查用户是否有逾期借款（用于游戏限制）
        实时判断并更新逾期状态
        
        返回: (是否逾期, 提示消息)
        """
        # 排除系统用户
        if user_id == "SYSTEM":
            return False, ""

        # 获取用户的所有系统借款
        loans = self.loan_repo.get_loans_by_borrower(user_id)
        system_loans = [loan for loan in loans if loan.is_system_loan() and loan.status in ('active', 'overdue')]
        
        overdue_loans = []
        for loan in system_loans:
            if loan.is_overdue():
                # 实时更新逾期状态
                if loan.status == "active":
                    self.loan_repo.update_loan_repayment(loan.loan_id, loan.repaid_amount, "overdue")
                    loan.status = "overdue"
                overdue_loans.append(loan)
        
        if overdue_loans:
            total_debt = sum(loan.remaining_amount() for loan in overdue_loans)
            return True, (
                f"❌ 你有逾期未还的系统借款，暂时无法参与该游戏\n"
                f"💰 逾期欠款：{total_debt:,} 金币\n"
                f"💡 请尽快还款以解除限制"
            )
        
        return False, ""

    def get_total_debt(self, user_id: str) -> int:
        """
        获取用户的总欠款（包括系统借款和玩家借款）
        
        返回: 总欠款金额
        """
        all_borrowed = self._get_active_and_overdue_loans(user_id, "borrower")
        return sum(loan.remaining_amount() for loan in all_borrowed)
