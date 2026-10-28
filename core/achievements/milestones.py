"""Additional permanent achievements and their premium rewards."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Milestone:
    id: int
    name: str
    description: str
    category: str
    metric: str
    target_value: int
    premium_reward: int
    reward = None

    def get_progress(self, context):
        return context.metrics.get(self.metric, 0)

    def check(self, context):
        return self.get_progress(context) >= self.target_value


def _series(start, name, category, metric, targets, rewards, unit):
    return [Milestone(start + index, "{} {}".format(name, index + 1),
                      "{}达到{}{}".format(name, target, unit), category,
                      metric, target, reward)
            for index, (target, reward) in enumerate(zip(targets, rewards))]


def all_milestones():
    result = []
    result += _series(100, "垂钓之路", "钓鱼", "fish_count", [10, 500, 5000, 25000, 50000, 100000, 250000, 500000], [1, 2, 4, 6, 8, 10, 12, 15], "条")
    result += _series(108, "万钧之力", "钓鱼", "weight_kg", [1000, 50000, 100000, 500000, 1000000], [3, 5, 6, 8, 10], "公斤")
    result += _series(113, "图鉴旅程", "收藏", "fish_species", [75, 100], [6, 8], "种")
    result += _series(115, "巨物记录", "收藏", "max_fish_kg", [250, 500, 1000], [4, 6, 8], "公斤")
    result += _series(118, "鱼竿进阶", "装备", "rod_rarity", [4, 5, 6, 7, 8, 9], [3, 5, 8, 10, 12, 15], "星及以上")
    result += _series(124, "饰品进阶", "装备", "accessory_rarity", [3, 4, 6, 7, 8, 9], [2, 3, 8, 10, 12, 15], "星及以上")
    result += _series(130, "精炼之路", "装备", "refine_success", [1, 5, 10, 25, 50], [1, 2, 3, 5, 8], "次")
    result += _series(135, "深海旅人", "深海", "deep_sea_runs", [1, 5, 10, 25, 50], [1, 2, 3, 5, 8], "局")
    result += _series(140, "探索者", "深海", "deep_sea_sites", [10, 50, 100, 250, 500], [1, 2, 3, 5, 8], "个新地点")
    result += _series(145, "常来常往", "日常", "checkin_days", [7, 30, 100, 365], [1, 3, 5, 10], "天")
    result += _series(149, "经营达人", "经济", "earned_coins", [10000, 100000, 10000000, 100000000], [1, 2, 6, 10], "金币")
    return result
