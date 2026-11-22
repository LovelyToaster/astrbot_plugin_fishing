"""拉杆机的持久化状态；连接和事务由服务层传入。"""

import json


class SqliteSlotRepository:
    def get_state(self, conn):
        row = conn.execute("SELECT state_json FROM slot_game_state WHERE state_id=1").fetchone()
        return json.loads(row[0]) if row else None

    def save_state(self, conn, state):
        conn.execute("""INSERT INTO slot_game_state(state_id, state_json) VALUES (1, ?)
            ON CONFLICT(state_id) DO UPDATE SET state_json=excluded.state_json""",
            (json.dumps(state, ensure_ascii=False),))
