import unittest

from handlers.display_format import equipment_entry, equipment_message, equipment_pages, gacha_reward_lines, split_message


class DisplayFormatTests(unittest.TestCase):
    def test_equipment_pagination_preserves_every_entry(self):
        rods = [{"name": f"鱼竿{i}", "instance_id": i, "display_code": f"R{i}", "rarity": 1,
                 "max_durability": 100, "current_durability": 50} for i in range(31)]
        pages = equipment_pages(rods, True)
        self.assertEqual([len(page) for page in pages], [10, 10, 10, 1])
        self.assertIn("第 4/4 页", equipment_message(rods, True, 4))
        self.assertIn("编号 R30", equipment_message(rods, True, 4))
        self.assertIsNone(equipment_message(rods, True, 5))

    def test_equipment_bonus_and_long_description(self):
        rod = {"name": "长描述", "rarity": 9, "is_equipped": True, "is_locked": True,
               "bonus_fish_quality_modifier": 1.2, "bonus_rare_fish_chance": 0.05,
               "bonus_species_reroll_chance": 0.1, "max_durability": None,
               "description": "甲" * 5000}
        entry = equipment_entry(rod, True)
        self.assertIn("【加成】\n鱼类品质加成 20.00%\n稀有权重加成 5.00%\n精准捕捞加成 10.00%", entry)
        self.assertIn("长描述 · 精炼 1  " + "⭐" * 9, entry)
        self.assertIn("耐久：无限", entry)
        pages = equipment_pages([rod], True)
        self.assertEqual(sum(part.count("甲") for page in pages for part in page), 5000)
        self.assertTrue(all(len(part) <= 2500 for page in pages for part in page))

    def test_reward_identity_quantities_highest_and_up(self):
        rewards = [
            {"type": "rod", "id": 1, "name": "同名", "rarity": 9},
            {"type": "item", "id": 1, "name": "同名", "rarity": 5, "quantity": 3, "is_up": True},
            {"type": "item", "id": 1, "name": "同名", "rarity": 5, "quantity": 2},
            {"type": "coins", "quantity": 100}, {"type": "coins", "quantity": 50},
            {"type": "title", "id": 3, "name": "称号"},
        ]
        text = "\n".join(gacha_reward_lines(rewards))
        before, after = text.split("【其他奖励】")
        self.assertIn("同名 ×1  " + "⭐" * 9, before)
        self.assertIn("同名 ×3  🎯UP  " + "⭐" * 5, before)
        self.assertIn("同名 ×2  " + "⭐" * 5, after)
        self.assertIn("金币 +150", after)
        self.assertIn("🏷️ 称号 · 称号 ×1", after)

    def test_only_coins_no_empty_section_and_long_split(self):
        self.assertEqual(gacha_reward_lines([{"type": "coins", "quantity": 7}]), ["💰 金币 +7"])
        text = "测" * 5500
        parts = split_message([text])
        self.assertEqual(sum(p.count("测") for p in parts), len(text))
        self.assertEqual(len(parts), 3)

import ast
from pathlib import Path
from types import SimpleNamespace


def load_functions(path, names, namespace):
    tree = ast.parse(Path(path).read_text(encoding="utf-8-sig"))
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    module = ast.Module(body=nodes, type_ignores=[])
    exec(compile(module, str(path), "exec"), namespace)
    return namespace


def collect_async_generator(generator):
    values = []
    while True:
        try:
            generator.__anext__().send(None)
        except StopIteration as result:
            values.append(result.value)
        except StopAsyncIteration:
            return values


class HandlerFlowTests(unittest.TestCase):
    def test_inventory_pages_use_effective_user_and_show_errors(self):
        ns = load_functions("handlers/inventory_handlers.py", {"_equipment_inventory"},
                            {"equipment_message": equipment_message, "equipment_pages": equipment_pages})
        calls = []
        items = [{"name": str(i), "instance_id": i, "rarity": 1} for i in range(11)]
        def fetch(user):
            calls.append(user)
            return {"success": True, "rods": items}
        plugin = SimpleNamespace(_get_effective_user_id=lambda event: "proxy", inventory_service=SimpleNamespace(get_user_rod_inventory=fetch))
        def run(message):
            event = SimpleNamespace(message_str=message, plain_result=lambda text: text)
            return collect_async_generator(ns["_equipment_inventory"](plugin, event, True))
        self.assertIn("第 2/2 页", run("/鱼竿 2")[0])
        self.assertEqual(calls, ["proxy"])
        self.assertIn("页码有误", run("/鱼竿 -1")[0])
        self.assertIn("共 2 页", run("/鱼竿 3")[0])

    def test_draw_handler_calls_settlement_once(self):
        ns = load_functions("handlers/gacha_handlers.py", {"_hextech_gacha_summary", "_format_draw_messages", "gacha"},
                            {"EFFECTS": {}, "gacha_reward_lines": gacha_reward_lines,
                             "split_message": split_message, "AstrMessageEvent": object})
        calls = []
        def draw(user, pool, num_draws):
            calls.append((user, pool, num_draws))
            return {"success": True, "results": [{"type": "item", "id": 1, "name": "饵料", "rarity": 5, "quantity": 3}], "pity": 4, "pity_threshold": 80}
        plugin = SimpleNamespace(_get_effective_user_id=lambda event: "user", gacha_service=SimpleNamespace(perform_draw=draw))
        event = SimpleNamespace(message_str="/抽卡 7", plain_result=lambda text: text)
        result = collect_async_generator(ns["gacha"](plugin, event))
        self.assertEqual(calls, [("user", 7, 1)])
        self.assertIn("饵料 ×3", result[0])
        self.assertIn("还差 76 抽", result[0])


if __name__ == '__main__':
    unittest.main()
