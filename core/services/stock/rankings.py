"""按同一报价时刻计算股票资产和周收益率。"""


def get_rankings(conn, hour, minimum=100_000):
    start = hour - ((hour + 8 + 72) % 168)
    previous = dict(conn.execute(
        """SELECT q.symbol,q.close FROM stock_quotes q
           WHERE q.hour=(SELECT MAX(b.hour) FROM stock_quotes b WHERE b.symbol=q.symbol AND b.hour<?)""",
        (start,),
    ))
    current = dict(conn.execute("SELECT symbol,json_extract(state,'$.price') FROM stocks"))
    values = {}
    openings = {}
    for user, symbol, quantity in conn.execute("SELECT user_id,symbol,quantity FROM stock_positions"):
        values[user] = values.get(user,0)+quantity*current[symbol]
        openings[user,symbol] = quantity
    contributions = {}
    withdrawals = {}
    for user,symbol,side,quantity,price,fee,tax in conn.execute(
        "SELECT user_id,symbol,side,quantity,price,fee,tax FROM stock_trades WHERE hour>=?", (start,),
    ):
        key = user,symbol
        if side == "buy":
            openings[key] = openings.get(key,0)-quantity
            contributions[user] = contributions.get(user,0)+quantity*price+fee
        else:
            openings[key] = openings.get(key,0)+quantity
            withdrawals[user] = withdrawals.get(user,0)+quantity*price-fee-tax
    for user, amount in conn.execute(
        "SELECT user_id,SUM(amount) FROM stock_dividends WHERE hour>=? AND paid=1 GROUP BY user_id",
        (start,),
    ):
        withdrawals[user] = withdrawals.get(user,0)+amount
    invested = contributions.copy()
    for (user,symbol),quantity in openings.items():
        invested[user] = invested.get(user,0)+quantity*previous.get(symbol,current[symbol])
    assets, returns = [], []
    for user,nickname,coins,frozen in conn.execute(
        """SELECT u.user_id,u.nickname,u.coins,COALESCE(f.amount,0)
           FROM users u LEFT JOIN (
               SELECT user_id,SUM(reserved) AS amount FROM stock_orders WHERE status='open' GROUP BY user_id
           ) f USING(user_id) WHERE u.exchange_account_status=1 AND COALESCE(u.is_ai,0)=0"""
    ):
        principal = invested.get(user,0)
        if principal < minimum:
            continue
        value = values.get(user,0)
        assets.append((user,nickname,coins+value+frozen))
        returns.append((user,nickname,(value+withdrawals.get(user,0)-principal)/principal))
    return tuple(sorted(rows,key=lambda row: (-row[2],row[0]))[:10] for rows in (assets,returns))
