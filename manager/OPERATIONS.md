# 钓鱼后台运营 API

运营 API 使用现有 Quart 后台，提供卡池价格、基础掉落权重、鱼类基准售价和节日活动的查询与写入。现有网页管理入口仍按原方式登录。

## 生产快速查询

在本地仓库根目录，用现有部署身份通过 SSH 访问 NAS。

```powershell
ssh -o BatchMode=yes -i ./astrbot_fishing VerdantGem@10.0.0.13
```

以下命令在 NAS 的 SSH 会话中执行。函数把现有 `codex` 令牌传给 CLI 进程，可以在当前会话反复调用。

```sh
fishing_admin() (
    cd /vol2/1000/Docker/astrbot/data/plugins/astrbot_plugin_fishing || exit 1
    FISHING_ADMIN_API_TOKEN=$(python3 -c 'import json; from pathlib import Path; path = Path("/vol2/1000/Docker/astrbot/data/fishing_admin_credentials.json"); print(json.loads(path.read_text())["codex"]["token"])') || exit 1
    export FISHING_ADMIN_API_TOKEN
    export FISHING_ADMIN_API_URL=http://127.0.0.1:7777
    exec python3 scripts/fishing_admin.py "$@"
)

fishing_admin health
fishing_admin list events --limit 200
```

`list events` 返回活动总数和本页数据。若总数大于本页条数，用 `--offset` 翻页。当前生效的活动为 `status: active`，其余状态为 `draft`、`scheduled`、`disabled` 或 `ended`。已启用的活动可能还未到开始时间，或已经过期。按 ID 查询详情可用 `fishing_admin get events 1`。

## 生产变更流程

1. 先查询当前配置和对象 ID。涉及活动时一并检查时间窗和重叠倍率。
2. 按下方示例准备 JSON 请求。在 NAS 用 `fishing_admin preview /path/to/change.json` 校验并查看前后差异、影响和警告。也可用 `fishing_admin preview -` 从标准输入传入 JSON。
3. 获得本次操作的授权后，用 `fishing_admin apply 变更ID` 提交。用 `fishing_admin change 变更ID` 查回执，再读回实际配置。活动草稿保存后，另建 `event.publish` 提案发布。

## 启用

1. 把凭据 JSON 保存在钓鱼插件数据目录（与运行用的 `fish.db` 同级）的 `fishing_admin_credentials.json` 文件，权限设为 `0600`。也可通过 AstrBot 环境变量 `FISHING_ADMIN_API_CREDENTIALS` 提供相同 JSON。文件优先，未配置有效主体时 API 关闭。
2. 启动已包含数据库迁移 089 的插件。有效的凭据文件会让后台随插件启动，监听 `127.0.0.1`。通过环境变量配置时，用 `/开启钓鱼后台管理` 启动后台。
3. 从可达地址连接后台。命令行支持 HTTPS，或连接 SSH 隧道映射到本机的 HTTP 端口。在调用端设置 `FISHING_ADMIN_API_URL` 和 `FISHING_ADMIN_API_TOKEN`。URL 使用服务源地址，例如 `http://127.0.0.1:7777`。

服务环境中凭据的 JSON 结构如下，部署时将占位字符串替换成各主体自己的令牌。

```json
{
  "codex": {
    "token": "REPLACE_WITH_A_UNIQUE_RANDOM_TOKEN",
    "scopes": ["read", "values:write", "events:write", "events:publish"]
  }
}
```

`read` 可查询配置及该主体创建的变更。后三种权限分别允许调数值、保存活动草稿、发布或停用活动。应用变更时会重新检查当前权限。网页会话与运营令牌独立。

## 命令行

```text
python scripts/fishing_admin.py health
python scripts/fishing_admin.py list pools --q 创世
python scripts/fishing_admin.py get pools 1
python scripts/fishing_admin.py list fish --limit 50 --offset 0
python scripts/fishing_admin.py list zones
python scripts/fishing_admin.py preview change.json
python scripts/fishing_admin.py apply <change_id>
python scripts/fishing_admin.py change <change_id>
```

预览返回差异和警告，有效期 15 分钟。核对结果后使用返回的 `change_id` 提交。同一 ID 重试沿用已保存的结果。收到冲突时，读回配置并重新预览。提交回执带有变更主体、前后值、目标 ID 及运行态刷新结果。若刷新状态为 `pending`，可重新提交相同 ID 重试刷新，或查询回执诊断。恢复数值时，使用回执中的原值创建新的反向提案。

### 变更请求

每次预览只处理一个业务对象。以下示例 ID 需换成查询得到的实际 ID。

```json
{"operation":"gacha.update_price","target_id":1,"fields":{"currency":"coins","amount":3000}}
```

币种为 `coins` 或 `premium`，金额为每抽的整数价格。金额为零时按现有免费卡池规则处理。

```json
{"operation":"gacha.update_weights","target_id":1,"fields":{"weights":{"11":25,"12":75}}}
```

权重键为卡池奖品条目 ID，可一次修改多个正整数权重。概率是基础池概率。保底和个人定向加成仍由抽卡服务计算。

```json
{"operation":"fish.update_value","target_id":1,"fields":{"base_value":120}}
```

售价采用鱼种当前既定结算币种，影响新估值。已有库存优先使用当时记录的结算单价。

```json
{
  "operation": "event.create_draft",
  "fields": {
    "name": "周末钓鱼",
    "event_key": "weekend_fishing",
    "start_time": "2030-01-05T00:00:00+08:00",
    "end_time": "2030-01-06T23:59:59+08:00",
    "coins_multiplier": 1.5
  }
}
```

活动时间必须带时区，后台按游戏时钟 UTC+8 和整秒精度存储。可选字段为 `event_tag`、`description`、`banner_text`、`event_zone_id`、`global_drop_enabled`、`global_drop_fish_ids`、`global_drop_zones`、`global_drop_weight_multiplier`、`rarity_boost`。混入鱼和鱼区使用已有 ID。配置 `event_zone_id` 时，发布后该鱼区按现有活动准入规则开放，草稿阶段不参与准入判定。金币倍率和稀有加成按现有全鱼区规则分别相乘和相加。预览返回叠加时段。

从保存草稿的回执取得 `target_id`。编辑用 `event.update_draft` 并提供要替换的字段。发布用 `event.publish`，提前停止用 `event.disable`，这两个操作都传入 `target_id` 与空的 `fields`。活动回执的 `status_at_apply` 记录提交时状态，实时状态以查询活动详情为准。

### 活动广播

在 AstrBot 的钓鱼插件配置中打开「钓鱼活动广播」，在「活动广播群号」中逐项添加 QQ 群号，并填写负责这些群的 QQ OneBot 机器人实例 ID（默认 `aiocqhttp`）。保存配置后按 AstrBot 提示重载插件。清空群号列表即可关闭广播。

通过网页新建并启用活动、首次启用新建的停用活动，或通过运营 API 应用 `event.publish` 时，机器人会向配置中的每个群发送活动公告并提及全体成员。通过网页开启草稿也会触发。预定活动在发布时公告，正文会标明北京时间。保存草稿、编辑已发布活动、关闭后重新开启、重复提交发布和预览均无广播。历史非草稿活动和已经结束的活动无补发。

首次配置可填入授权测试群，发布一项未来开始的测试活动，在 QQ 客户端确认全体提及。群权限或提及额度明确不足时，机器人改发普通公告。广播异步提交，活动回执反映发布结果，可在 AstrBot 日志中搜索「活动 <活动 ID> 广播」查看各群的投递结果。超时或结果不明时，核对群聊天记录。为避免重复提及，程序不会自动重发这类公告，插件重启后也不补发。

## HTTP 路由

统一前缀为 `/admin/api/v1`，请求头使用 `Authorization: Bearer <token>`。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/health` | 确认 API 可达及当前主体权限 |
| GET | `/events`、`/fish`、`/gacha/pools`、`/zones` | 查询列表，支持 `q`、`limit` 和 `offset` |
| GET | `/events/{id}`、`/fish/{id}`、`/gacha/pools/{id}` | 获取对象详情 |
| POST | `/changes/preview` | 保存 JSON 提案并返回预览 |
| POST | `/changes/{id}/apply` | 提交已有提案 |
| GET | `/changes/{id}` | 查询本主体的提案或回执 |

权限错误返回 401 或 403，资源不存在返回 404，版本或状态冲突返回 409，过期提案返回 410，参数错误返回 422。变更失败且没有提交回执时可以重新预览。运行态提示与业务回执一并返回。
