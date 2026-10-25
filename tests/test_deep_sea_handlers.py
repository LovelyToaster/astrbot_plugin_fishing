import ast
import importlib
import json
import sys
import types
import unittest
from pathlib import Path


def _install_astrbot_stub():
    event_module = types.ModuleType("astrbot.api.event")

    class _Filter:
        @staticmethod
        def command(*args, **kwargs):
            return lambda function: function

    event_module.filter = _Filter()
    event_module.AstrMessageEvent = object
    astrbot_module = types.ModuleType("astrbot")
    api_module = types.ModuleType("astrbot.api")
    api_module.event = event_module
    astrbot_module.api = api_module
    names = ("astrbot", "astrbot.api", "astrbot.api.event")
    module_name = "handlers.deep_sea_handlers"
    previous = {name: sys.modules.get(name) for name in names + (module_name,)}
    sys.modules["astrbot"] = astrbot_module
    sys.modules["astrbot.api"] = api_module
    sys.modules["astrbot.api.event"] = event_module
    try:
        sys.modules.pop(module_name, None)
        return importlib.import_module("handlers.deep_sea_handlers")
    finally:
        for name, module in previous.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


handlers = _install_astrbot_stub()


class FakeEvent:
    def __init__(self, message_str):
        self.message_str = message_str

    def plain_result(self, message):
        return message


class FakeService:
    def __init__(self):
        self.calls = []

    def get_lobby(self, user_id):
        self.calls.append(("get_lobby", user_id))
        return "lobby"

    def start_adventure(self, user_id, zone):
        self.calls.append(("start_adventure", user_id, zone))
        return {"success": True, "message": "started"}

    def explore(self, user_id, mode=None):
        self.calls.append(("explore", user_id, mode))
        return {"success": True, "message": "explored"}

    def choose(self, user_id, choice):
        self.calls.append(("choose", user_id, choice))
        return {"success": True, "message": "chosen"}

    def move(self, user_id, direction):
        self.calls.append(("move", user_id, direction))
        return {"success": True, "message": "moved"}

    def retreat(self, user_id):
        self.calls.append(("retreat", user_id))
        return {"success": True, "message": "returned"}

    def get_status(self, user_id):
        self.calls.append(("get_status", user_id))
        return {"success": True, "message": "status"}



class FakePlugin:
    def __init__(self):
        self.deep_sea_service = FakeService()

    @staticmethod
    def _get_effective_user_id(event):
        return "user-1"


def _messages(generator):
    """Advance handler generators directly; they do not await any I/O."""
    messages = []
    while True:
        step = generator.__anext__()
        try:
            step.send(None)
        except StopIteration as result:
            messages.append(result.value)
        except StopAsyncIteration:
            break
    return messages


class DeepSeaHandlerTests(unittest.TestCase):
    def setUp(self):
        self.plugin = FakePlugin()

    def run_handler(self, handler, message):
        return _messages(handler(self.plugin, FakeEvent(message)))

    def test_lobby_alias_and_zone_alias_start(self):
        self.assertEqual(self.run_handler(handlers.deep_sea_start, "/深海"), ["lobby"])
        self.assertEqual(
            self.plugin.deep_sea_service.calls,
            [("get_lobby", "user-1")],
        )

        for alias, zone in (
            ("浅海", "浅海区"),
            ("浅海区", "浅海区"),
            ("深海", "深海区"),
            ("深海区", "深海区"),
            ("深渊", "深渊区"),
            ("深渊区", "深渊区"),
        ):
            with self.subTest(alias=alias):
                self.plugin = FakePlugin()
                self.assertEqual(
                    self.run_handler(handlers.deep_sea_start, f"深海   {alias}"),
                    ["started"],
                )
                self.assertEqual(
                    self.plugin.deep_sea_service.calls,
                    [("start_adventure", "user-1", zone)],
                )

    def test_invalid_zone_does_not_start_or_consume_an_action(self):
        self.run_handler(handlers.deep_sea_start, "深海 火星海")
        self.assertEqual(self.plugin.deep_sea_service.calls, [])

    def test_explore_modes_and_choice_parsing(self):
        self.run_handler(handlers.deep_sea_explore, "/探索")
        self.run_handler(handlers.deep_sea_explore, "探索   冒险")
        self.run_handler(handlers.deep_sea_explore, "探索 2")
        self.assertEqual(
            self.plugin.deep_sea_service.calls,
            [
                ("explore", "user-1", None),
                ("explore", "user-1", "adventure"),
                ("choose", "user-1", "2"),
            ],
        )

    def test_invalid_explore_arguments_do_not_call_service(self):
        self.run_handler(handlers.deep_sea_explore, "探索 3")
        self.run_handler(handlers.deep_sea_explore, "探索 冒险 1")
        self.assertEqual(self.plugin.deep_sea_service.calls, [])

    def test_direction_commands_call_service_with_exact_signature(self):
        for handler, direction in (
            (handlers.deep_sea_move_left, "左游"),
            (handlers.deep_sea_move_right, "右游"),
            (handlers.deep_sea_move_down, "下潜"),
            (handlers.deep_sea_move_up, "上浮"),
        ):
            with self.subTest(direction=direction):
                self.plugin = FakePlugin()
                self.assertEqual(self.run_handler(handler, f"/{direction}"), ["moved"])
                self.assertEqual(
                    self.plugin.deep_sea_service.calls,
                    [("move", "user-1", direction)],
                )

    def test_direction_commands_reject_parameters_without_moving(self):
        for handler, direction in (
            (handlers.deep_sea_move_left, "左游"),
            (handlers.deep_sea_move_right, "右游"),
            (handlers.deep_sea_move_down, "下潜"),
            (handlers.deep_sea_move_up, "上浮"),
        ):
            with self.subTest(direction=direction):
                self.plugin = FakePlugin()
                result = self.run_handler(handler, f"{direction} 多余参数")
                self.assertIn("直接发送这条指令即可", result[0])
                self.assertEqual(self.plugin.deep_sea_service.calls, [])

    def test_retreat_and_status_commands(self):
        self.run_handler(handlers.deep_sea_retreat, "/回头")
        self.run_handler(handlers.deep_sea_status, "深海状态")
        self.assertEqual(self.plugin.deep_sea_service.calls[-2:], [
            ("retreat", "user-1"),
            ("get_status", "user-1"),
        ])

    def test_main_registers_current_commands_without_legacy_aliases(self):
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / "main.py").read_text(encoding="utf-8"))
        plugin_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "FishingPlugin"
        )
        registered = {}
        for function in plugin_class.body:
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in function.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                if not isinstance(decorator.func, ast.Attribute) or decorator.func.attr != "command":
                    continue
                command = decorator.args[0].value
                aliases = set()
                for keyword in decorator.keywords:
                    if keyword.arg == "alias" and isinstance(keyword.value, ast.Set):
                        aliases = {item.value for item in keyword.value.elts}
                registered[command] = aliases

        self.assertIn("探索", registered)  # Legacy-session transition entry only.
        self.assertIn("回头", registered)
        self.assertTrue({"下潜", "上浮", "左游", "右游"}.issubset(registered))
        self.assertNotIn("返航", registered)

    def test_deep_sea_configuration_schema_is_valid_and_bounded(self):
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "_conf_schema.json").read_text(encoding="utf-8"))
        fields = schema["deep_sea"]["items"]
        self.assertEqual(fields["entry_fee_shallow"]["default"], 10000)
        self.assertEqual(fields["entry_fee_deep"]["default"], 55000)
        self.assertEqual(fields["entry_fee_abyss"]["default"], 100000)
        self.assertEqual(fields["rounds_abyss"]["default"], 8)
        self.assertEqual(fields["gold_cap_multiplier"]["default"], 3)
        self.assertEqual(fields["oxygen_cost_horizontal"]["default"], 6)
        self.assertEqual(fields["oxygen_cost_down"]["default"], 14)
        self.assertEqual(fields["oxygen_cost_up"]["default"], 8)
        self.assertEqual(fields["oxygen_supply_amount"]["default"], 20)
        self.assertEqual(fields["base_reward_ratio"]["default"], 0.2)
        self.assertEqual(fields["max_moves"]["default"], 20)
        for legacy_key in ("rounds_shallow", "rounds_deep", "rounds_abyss", "gold_cap_multiplier"):
            self.assertIn("仅旧局", fields[legacy_key]["description"])
        for name, field in fields.items():
            self.assertGreaterEqual(field["default"], field["min"])
            self.assertLessEqual(field["default"], field["max"])

        main_source = (root / "main.py").read_text(encoding="utf-8")
        for service_key, config_key in (
            ("deep_sea_entry_fee_shallow", "entry_fee_shallow"),
            ("deep_sea_entry_fee_deep", "entry_fee_deep"),
            ("deep_sea_entry_fee_abyss", "entry_fee_abyss"),
            ("deep_sea_rounds_shallow", "rounds_shallow"),
            ("deep_sea_rounds_deep", "rounds_deep"),
            ("deep_sea_rounds_abyss", "rounds_abyss"),
            ("deep_sea_gold_cap_multiplier", "gold_cap_multiplier"),
            ("deep_sea_oxygen_cost_horizontal", "oxygen_cost_horizontal"),
            ("deep_sea_oxygen_cost_down", "oxygen_cost_down"),
            ("deep_sea_oxygen_cost_up", "oxygen_cost_up"),
            ("deep_sea_oxygen_supply_amount", "oxygen_supply_amount"),
            ("deep_sea_base_reward_ratio", "base_reward_ratio"),
            ("deep_sea_max_moves", "max_moves"),
        ):
            self.assertIn(
                f'"{service_key}": deep_sea_config.get("{config_key}",',
                main_source,
            )


if __name__ == "__main__":
    unittest.main()
