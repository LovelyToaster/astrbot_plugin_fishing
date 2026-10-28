"""Add a structured, non-refining equipment species-selection chance."""


def up(cursor):
    for table in ("rods", "accessories"):
        columns = {row[1] for row in cursor.execute("PRAGMA table_info({})".format(table))}
        if "bonus_species_reroll_chance" not in columns:
            cursor.execute("ALTER TABLE {} ADD COLUMN bonus_species_reroll_chance REAL NOT NULL DEFAULT 0.0".format(table))


def down(cursor):
    raise NotImplementedError("Preserve equipment effect data")
