from ..database.time_values import server_time_sql
"""
借贷系统数据仓储层
"""
from ..utils import get_server_now, as_server_time
from ..database.connections import open_database_connection

import sqlite3
import threading
from datetime import datetime
from typing import Optional, List

from astrbot.api import logger

from ..database.connection_manager import write_connection, write_transaction
from ..domain.loan_models import Loan


class SqliteLoanRepository:
    """借贷数据仓储的SQLite实现"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()

    def _get_connection(self) -> sqlite3.Connection:
        # TIMESTAMP 列保留字符串，由领域映射解析 ISO 时间。
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path)
            self._local.connection = conn
        return conn

    def write_transaction(self):
        return write_transaction(self._get_connection())

    def _row_to_loan(self, row: sqlite3.Row) -> Optional[Loan]:
        """将数据库行转换为Loan对象"""
        if not row:
            return None
        
        row_keys = row.keys()
        
        return Loan(
            loan_id=row["loan_id"],
            lender_id=row["lender_id"],
            borrower_id=row["borrower_id"],
            principal=row["principal"],
            interest_rate=row["interest_rate"],
            borrowed_at=self._parse_datetime(row["borrowed_at"]),
            due_amount=row["due_amount"],
            repaid_amount=row["repaid_amount"],
            status=row["status"],
            due_date=self._parse_datetime(row["due_date"]) if "due_date" in row_keys and row["due_date"] else None,
            created_at=self._parse_datetime(row["created_at"]),
            updated_at=self._parse_datetime(row["updated_at"])
        )

    def _parse_datetime(self, dt_val):
        """安全解析日期时间，兼容所有常见格式"""
        if dt_val is None:
            return None
        if isinstance(dt_val, datetime):
            return as_server_time(dt_val, naive=True)
        if isinstance(dt_val, (str, bytes)):
            val = dt_val.decode('utf-8') if isinstance(dt_val, bytes) else dt_val
            val = val.strip()
            if not val:
                return None
            # 统一分隔符：ISO 8601 的 T → 空格
            val = val.replace('T', ' ')
            for fmt in (
                "%Y-%m-%d %H:%M:%S.%f",
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M",
                "%Y-%m-%d",
            ):
                try:
                    return datetime.strptime(val, fmt)
                except ValueError:
                    continue
            # 最后尝试 fromisoformat（兼容带时区的格式）
            try:
                return as_server_time(dt_val if isinstance(dt_val, str) else val, naive=True)
            except (ValueError, TypeError):
                pass
            logger.warning(f"无法解析日期时间值: {dt_val!r}")
        return None

    def create_loan(self, loan: Loan, *, conn=None) -> int:
        """创建借条"""
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()

            now = get_server_now()
            cursor.execute("""
                INSERT INTO loans (
                    lender_id, borrower_id, principal, interest_rate,
                    borrowed_at, due_amount, repaid_amount, status,
                    due_date, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                loan.lender_id, loan.borrower_id, loan.principal, loan.interest_rate,
                loan.borrowed_at or now, loan.due_amount, loan.repaid_amount, loan.status,
                loan.due_date, now, now
            ))
            return cursor.lastrowid

    def get_loan_by_id(self, loan_id: int, *, conn=None) -> Optional[Loan]:
        """根据ID获取借条"""
        if conn is None:
            conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM loans WHERE loan_id = ?", (loan_id,))
        row = cursor.fetchone()
        return self._row_to_loan(row)

    def get_active_loans_between_users(self, lender_id: str, borrower_id: str) -> List[Loan]:
        """获取两个用户之间的进行中借条"""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM loans
            WHERE lender_id = ? AND borrower_id = ? AND status = 'active'
            ORDER BY borrowed_at DESC
        """, (lender_id, borrower_id))
        return [self._row_to_loan(row) for row in cursor.fetchall()]

    def get_repayable_loans(self, borrower_id, *, lender_id=None, include_overdue=True, conn=None):
        if conn is None:
            conn = self._get_connection()
        status = "status IN ('active', 'overdue')" if include_overdue else "status = 'active'"
        sql = f"SELECT * FROM loans WHERE borrower_id = ? AND {status}"
        params = (borrower_id,)
        if lender_id is not None:
            sql += " AND lender_id = ?"
            params += (lender_id,)
        return [
            self._row_to_loan(row) for row in conn.execute(sql + " ORDER BY borrowed_at, loan_id", params)
        ]

    def activate_loan(self, conn, loan_id, borrowed_at):
        return conn.execute(
            """UPDATE loans SET status = 'active', borrowed_at = ?, updated_at = ?
               WHERE loan_id = ? AND status = 'pending'""",
            (borrowed_at, borrowed_at, loan_id),
        ).rowcount == 1

    def get_loans_by_lender(self, lender_id: str, status: Optional[str] = None) -> List[Loan]:
        """获取某人作为放贷人的所有借条"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        if status:
            cursor.execute("""
                SELECT * FROM loans
                WHERE lender_id = ? AND status = ?
                ORDER BY borrowed_at DESC
            """, (lender_id, status))
        else:
            cursor.execute("""
                SELECT * FROM loans
                WHERE lender_id = ?
                ORDER BY borrowed_at DESC
            """, (lender_id,))
        
        return [self._row_to_loan(row) for row in cursor.fetchall()]

    def get_loans_by_borrower(self, borrower_id: str, status: Optional[str] = None) -> List[Loan]:
        """获取某人作为借款人的所有借条"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        if status:
            cursor.execute("""
                SELECT * FROM loans
                WHERE borrower_id = ? AND status = ?
                ORDER BY borrowed_at DESC
            """, (borrower_id, status))
        else:
            cursor.execute("""
                SELECT * FROM loans
                WHERE borrower_id = ?
                ORDER BY borrowed_at DESC
            """, (borrower_id,))
        
        return [self._row_to_loan(row) for row in cursor.fetchall()]

    def update_loan_repayment(self, loan_id: int, repaid_amount: int, status: str, *, conn=None) -> bool:
        """更新还款金额和状态"""
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()

            cursor.execute("""
                UPDATE loans
                SET repaid_amount = ?, status = ?, updated_at = ?
                WHERE loan_id = ?
            """, (repaid_amount, status, get_server_now(), loan_id))

            return cursor.rowcount > 0

    def get_all_active_loans(self) -> List[Loan]:
        """获取所有进行中的借条"""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM loans
            WHERE status = 'active'
            ORDER BY borrowed_at DESC
        """)
        return [self._row_to_loan(row) for row in cursor.fetchall()]
    
    def get_overdue_loans(self) -> List[Loan]:
        """获取所有逾期的系统借款"""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute(f"""
            SELECT * FROM loans
            WHERE lender_id = 'SYSTEM' 
            AND status = 'active'
            AND due_date IS NOT NULL
            AND {server_time_sql("due_date")} < julianday(?)
        """, (as_server_time(get_server_now(), naive=False).isoformat(),))
        return [self._row_to_loan(row) for row in cursor.fetchall()]
    
    def get_active_system_loan(self, borrower_id: str, *, conn=None) -> Optional[Loan]:
        """获取用户当前进行中的系统借款（一次只能有一笔）"""
        if conn is None:
            conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM loans
            WHERE lender_id = 'SYSTEM' AND borrower_id = ? AND status = 'active'
            ORDER BY borrowed_at DESC
            LIMIT 1
        """, (borrower_id,))
        row = cursor.fetchone()
        return self._row_to_loan(row)
    
    def has_overdue_system_loan(self, borrower_id: str, *, conn=None) -> bool:
        """检查用户是否有逾期的系统借款"""
        if conn is None:
            conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute(f"""
            SELECT COUNT(*) FROM loans
            WHERE lender_id = 'SYSTEM' 
            AND borrower_id = ?
            AND status IN ('active', 'overdue')
            AND (status = 'overdue' OR {server_time_sql("due_date")} < julianday(?))
        """, (borrower_id, as_server_time(get_server_now(), naive=False).isoformat()))
        count = cursor.fetchone()[0]
        return count > 0
