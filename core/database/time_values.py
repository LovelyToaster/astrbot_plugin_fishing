"""旧服务器时间列的 SQL 比较：无时区值按 UTC-8，带偏移值按真实时刻。"""

import re


def server_time_sql(column):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?", column):
        raise ValueError("时间列必须是固定列名")
    return f"""(CASE
        WHEN substr({column}, -1) IN ('Z', 'z')
          OR (length({column}) >= 22 AND substr({column}, -6, 1) IN ('+', '-')
              AND substr({column}, -3, 1) = ':')
        THEN julianday({column})
        ELSE julianday({column}, '+8 hours')
    END)"""
