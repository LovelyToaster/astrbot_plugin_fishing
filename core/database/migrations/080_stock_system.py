"""Create the stock market without changing legacy balances."""


def up(cursor):
    statements = (
        """CREATE TABLE stock_market (
            id INTEGER PRIMARY KEY CHECK(id=1), hour INTEGER NOT NULL,
            salt INTEGER NOT NULL, regime INTEGER NOT NULL DEFAULT 0,
            ready INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0,
            impact REAL NOT NULL DEFAULT 0.03
        )""",
        """CREATE TABLE stocks (
            symbol TEXT PRIMARY KEY, shares INTEGER NOT NULL CHECK(shares>0),
            initial_price INTEGER NOT NULL, reserve INTEGER NOT NULL CHECK(reserve>=0),
            state TEXT NOT NULL
        )""",
        """CREATE TABLE stock_quotes (
            symbol TEXT NOT NULL REFERENCES stocks(symbol), hour INTEGER NOT NULL,
            open INTEGER NOT NULL, high INTEGER NOT NULL, low INTEGER NOT NULL,
            close INTEGER NOT NULL, PRIMARY KEY(symbol,hour)
        )""",
        """CREATE TABLE stock_positions (
            user_id TEXT NOT NULL REFERENCES users(user_id), symbol TEXT NOT NULL REFERENCES stocks(symbol),
            quantity INTEGER NOT NULL CHECK(quantity>=0), cost INTEGER NOT NULL CHECK(cost>=0),
            last_buy INTEGER NOT NULL, PRIMARY KEY(user_id,symbol)
        )""",
        """CREATE TABLE stock_orders (
            id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(user_id),
            symbol TEXT NOT NULL REFERENCES stocks(symbol), side TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK(quantity>0), remaining INTEGER NOT NULL CHECK(remaining>=0),
            price INTEGER NOT NULL CHECK(price>0), reserved INTEGER NOT NULL CHECK(reserved>=0),
            status TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL,
            last_hour INTEGER
        )""",
        "CREATE INDEX stock_orders_open ON stock_orders(status,symbol,id)",
        """CREATE TABLE stock_trades (
            id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(user_id),
            symbol TEXT NOT NULL REFERENCES stocks(symbol), side TEXT NOT NULL,
            quantity INTEGER NOT NULL, price INTEGER NOT NULL, fee INTEGER NOT NULL,
            tax INTEGER NOT NULL, pnl INTEGER NOT NULL, hour INTEGER NOT NULL,
            order_id INTEGER REFERENCES stock_orders(id)
        )""",
        "CREATE INDEX stock_trades_daily ON stock_trades(user_id,symbol,hour)",
        """CREATE TABLE stock_confirmations (
            code TEXT PRIMARY KEY, sender TEXT NOT NULL, session TEXT NOT NULL, user_id TEXT NOT NULL,
            expires INTEGER NOT NULL, request TEXT NOT NULL, preview TEXT NOT NULL, result TEXT
        )""",
        """CREATE TABLE stock_transition (
            id INTEGER PRIMARY KEY CHECK(id=1), stopped INTEGER NOT NULL, cutover INTEGER
        )""",
        """CREATE TABLE stock_legacy_settlements (
            source TEXT NOT NULL, source_id INTEGER NOT NULL, user_id TEXT NOT NULL,
            commodity_id TEXT NOT NULL, quantity INTEGER NOT NULL, unit_price INTEGER NOT NULL,
            amount INTEGER NOT NULL, expired INTEGER NOT NULL, PRIMARY KEY(source,source_id)
        )""",
        """CREATE TABLE stock_news (
            hour INTEGER NOT NULL, symbol TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL,
            jump REAL NOT NULL DEFAULT 0, PRIMARY KEY(hour,symbol,kind)
        )""",
        """CREATE TABLE stock_dividends (
            hour INTEGER NOT NULL, symbol TEXT NOT NULL, user_id TEXT NOT NULL,
            amount INTEGER NOT NULL CHECK(amount>0), paid INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(hour,symbol,user_id)
        )""",
        """CREATE TABLE stock_metrics (
            hour INTEGER NOT NULL, metric TEXT NOT NULL, value REAL NOT NULL,
            PRIMARY KEY(metric,hour)
        )""",
        """CREATE TABLE stock_admin_log (
            id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
            detail TEXT NOT NULL, epoch INTEGER NOT NULL
        )""",
        "CREATE TABLE stock_observed_game_events (event_key TEXT PRIMARY KEY)",
        "CREATE INDEX stock_metric_fishing_time ON fishing_records(timestamp)",
        "CREATE INDEX stock_metric_gacha_time ON gacha_records(timestamp)",
        "CREATE INDEX stock_metric_deep_time ON deep_sea_settlements(settled_at)",
        "CREATE INDEX stock_metric_loan_time ON loans(created_at)",
        "CREATE INDEX stock_metric_tax_time ON taxes(timestamp)",
    )
    for statement in statements:
        cursor.execute(statement)


def down(cursor):
    raise NotImplementedError("股票账目须通过一致性备份恢复")
