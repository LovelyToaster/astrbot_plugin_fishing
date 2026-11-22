"""将拉杆机奖池、次数和保底状态与余额纳入同一数据库事务。"""


def up(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS slot_game_state (
            state_id INTEGER PRIMARY KEY CHECK (state_id = 1),
            state_json TEXT NOT NULL
        )
    """)


def down(cursor):
    raise NotImplementedError("保留拉杆机结算状态，避免重复导入旧文件")
