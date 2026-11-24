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
    result += _series(153, "垂钓传奇", "钓鱼", "fish_count", [1000000, 2500000, 5000000], [15, 20, 30], "条")
    result += _series(156, "深海远航", "深海", "deep_sea_runs", [100, 250, 500], [10, 15, 20], "局（成功或撤退结算）")
    result += _series(159, "每日常客", "日常", "checkin_days", [730, 1095, 1825], [15, 20, 30], "天")
    result += _series(162, "鱼市常客", "经济", "fish_sold", [1000, 10000, 100000], [2, 5, 10], "条鱼")
    result += _series(165, "深海归来", "深海", "deep_sea_settled", [10, 50, 200], [3, 8, 15], "局（含失败）")
    result += _series(168, "命运旅程", "趣味", "wheel_completed", [10, 50, 200], [3, 8, 15], "局")
    result += _series(171, "擦弹经历", "趣味", "wipe_completed", [10, 50, 200], [2, 5, 10], "次")
    result += [Milestone(174 + index, "活跃达人 {}".format(index + 1),
                         "累计{}天达到100活跃度".format(target), "日常",
                         "daily_activity_completed", target, reward)
               for index, (target, reward) in enumerate(
                   zip([7, 30, 100, 365], [1, 3, 5, 10]))]
    result += [
        Milestone(178, "股票初体验", "首次买入一只股票并成交。", "经济", "stock_bought_symbols", 1, 2),
        Milestone(179, "有买有卖", "首次卖出股票并成交。", "经济", "stock_first_sale", 1, 2),
        Milestone(180, "限价成交", "完成一笔限价单的全部成交。", "经济", "stock_filled_order", 1, 3),
        Milestone(181, "多元配置 I", "累计买入 3 只不同的股票。", "经济", "stock_bought_symbols", 3, 4),
        Milestone(182, "多元配置 II", "累计买入全部 7 只股票。", "经济", "stock_bought_symbols", 7, 8),
        Milestone(183, "股息入账 I", "首次收到股票分红。", "经济", "stock_dividend_hours", 1, 3),
        Milestone(184, "股息入账 II", "在 3 个不同整点收到股票分红。", "经济", "stock_dividend_hours", 3, 8),
    ]
    return result
