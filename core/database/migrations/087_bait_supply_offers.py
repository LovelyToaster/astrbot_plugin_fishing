"""为已有数据库添加经鱼区收益校准的鱼饵商品。"""

from ..bait_supplies import seed_bait_supplies


def up(cursor):
    seed_bait_supplies(cursor)
