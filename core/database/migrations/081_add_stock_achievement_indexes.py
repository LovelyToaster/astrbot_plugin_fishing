"""为按玩家查询已成交限价单与实付分红添加索引。"""


def up(cursor):
    cursor.execute("CREATE INDEX stock_orders_filled_user ON stock_orders(user_id) WHERE status='filled'")
    cursor.execute("CREATE INDEX stock_dividends_paid_user_hour ON stock_dividends(user_id,hour) WHERE paid=1 AND amount>0")


def down(cursor):
    cursor.execute("DROP INDEX stock_dividends_paid_user_hour")
    cursor.execute("DROP INDEX stock_orders_filled_user")
