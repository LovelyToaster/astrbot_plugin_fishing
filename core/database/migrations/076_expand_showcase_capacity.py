"""Give each existing player four additional showcase slots."""


def up(cursor):
    cursor.execute("UPDATE users SET showcase_capacity=COALESCE(showcase_capacity, 6)+4")


def down(cursor):
    raise NotImplementedError("Showcase slots may contain items and must not be removed automatically")
