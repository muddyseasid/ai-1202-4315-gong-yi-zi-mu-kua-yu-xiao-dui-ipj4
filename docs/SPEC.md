# 公益字幕跨语校对接口与数据说明

无障碍字幕协调员查询公益短片字幕复校请求时，使用 `POST /api/find-cues`。可以在调用之前查看 `GET /healthz` 和 `GET /routes`。

## 查询契约

```json
{
  "at": 1796176800,
  "request": "replay-normal",
  "query": "找 proofread",
  "facts": {
    "source_lang": "en",
    "target_lang": "yue",
    "available": [
      "transcript",
      "timing"
    ],
    "min_seconds": 20,
    "require_credit": true
  },
  "limit": 6
}
```

`request` 是同一身份下的幂等键。`at` 使用 UTC Unix 秒，省略时取当前时间。`limit` 范围为 1 至 20。已验证身份可通过 `follows` 指向自己的上一条请求，查询词「还有呢」会沿用原问题，并读取当前词典、目录与授权。相同请求键不能用于不同的输入。批量查询发送到 `POST /api/find-cues/batch`，请求体为 `{"queries":[...]}`，最多 24 条，整批使用同一个发布版号。

| 请求字段 | JSON 类型 | 示例 |
|---|---|---|
| `source_lang` | 字符串 | `"en"` |
| `target_lang` | 字符串 | `"yue"` |
| `available` | 字符串数组 | `["transcript", "timing"]` |
| `min_seconds` | 整数 | `20` |
| `require_credit` | 布尔 | `true` |

查询也接受 ` 目标语=值`，可直接提供 `target_lang`。同一字段在两处给值时必须一致。

## 写入和发布

| 路由 | 关键字段 | 处理 |
|---|---|---|
| `POST /api/import` | `batch`, `rows` | 暂存待发布记录，返回通过数与隔离行。 |
| `POST /api/publish` | `expected`, `batch` 或 `aliases` | 对发布头做版本比较，生成新快照。 |
| `POST /api/rollback` | `expected`, `target` | 保留持续撤回标记与缩小后的授权范围。 |
| `POST /api/signals` | `event`, `target`, `kind`, `revision`, `at`, `data` | 按目标修订号写入实时事件，重试使用原事件键。 |
| `GET /api/state` | 操作员身份 | 查看版本历史和近期响应汇总。 |

发布响应的 `impact` 下用 `language_chain_backlog` 展示本版业务目录。运行状态的 `traffic.cue_revisions` 汇总近期查询中实际出具的结果和拒绝原因。

来源行具有 `key`、`revision`、`label`、`body`、`market`、`group`、`opens`、`closes`、`audience`、`tags` 和领域专用的 `fields`。词典条目包括 `term`、`target`、`locale`、`from`、`until` 与 `priority`。增量撤单只提交 `key`、`revision` 和 `withdraw: true`。时间窗口采用左闭右开。

## 检索与响应

本服务使用 `词项有序覆盖与倒排` 文本检索和 `prefix` 辅助路径。每路先确定名次，再加总 `1 / (28 + rank)`。无权限和已停用记录不进入倒排集合。授权变动以当前时间和请求时间中较晚的时间核验，特征观测仍读取请求时点。每个返回结果附业务判定理由、来源和对象修订号。`metrics.considered` 等于 `eligible + withheld`，`rendered` 受结果数量上限约束。

`status=insufficient_evidence` 表示没有可返回的业务结果。常见请求错误包括 `OBJECT_REQUIRED`、`REQUEST_ID_CONFLICT`、`EDITION_ADVANCED`。写请求和读取发布状态要求配置的操作员令牌，匿名查询只能使用读者权限，不能承接其他查询的会话上下文。

## 批量派单

协调员通过 `POST /api/dispatch`（CLI：`python3 -m captionvol dispatch --input 派单包.json`）给多位志愿者派单，返回每人可认领的片单与整批排他分配。路由与读者查询同权（匿名即以 `reader/anonymous` 作为协调员回显身份），志愿者身份与角色在请求体内声明。

```json
{
  "batch": "dispatch-20261203-01",
  "at": 1796176800,
  "policy": "balanced",
  "capacity": 1,
  "volunteers": [
    {
      "id": "vol-early",
      "name": "林早",
      "joined_at": 1796090000,
      "role": "reviewer",
      "request": "vol-early-q",
      "query": "找 proofread",
      "limit": 10,
      "facts": {
        "source_lang": "en", "target_lang": "yue",
        "available": ["transcript", "timing", "rare-dialect"],
        "min_seconds": 20, "require_credit": true
      }
    },
    {
      "id": "vol-late-specialist",
      "joined_at": 1796110000,
      "role": "reviewer",
      "request": "vol-late-q",
      "query": "找 proofread",
      "facts": {
        "source_lang": "en", "target_lang": "yue",
        "available": ["transcript", "rare-dialect"],
        "min_seconds": 20, "require_credit": true
      }
    }
  ]
}
```

外层也接受沿用批量复校接口的 `{"queries":[...]}`；志愿者条目即一条 `find-cues` 请求，另可带 `id`（缺省取 `request`）、`name`、`joined_at`/`registered_at`、`role`（默认 `reviewer`）与顶层 `skills`（简写，等价于 `facts.available`，两处同给必须一致）。`volunteers` 最多 24 条；数组顺序就是报名先后次序（下标越小越早），`joined_at` 仅作记录与对账。`at` 是开批时刻，省略取当前时间；每位志愿者条目的 `at` 都会被规范化为批次时刻。`capacity` 为每位志愿者每批最多承接的派单数（1 至 20，默认 1）。`policy` 当前只接受 `balanced`（别名 `fair`、`scarcity-fair`、`coverage`），未知值返回 `UNKNOWN_DISPATCH_POLICY`；空志愿者返回 `DISPATCH_NO_VOLUNTEERS`。

处理与裁决规则：

1. **同一版出单**：批次在单个只读事务内钉住 `versions.head` 的版号与指纹，信号视图按开批时刻严格折叠（`fold(at, at)`）。每位志愿者依次执行查询理解、多路召回、业务裁决与排位渲染，版本守卫与单人查询一致；响应 `edition`/`edition_stamp`/`signal_head` 与 `versions`（四项同号）标识整批所用版本。发布切版后再回滚，新批次读取回滚后的当前版，批内不会跨版混单。
2. **开批前排除**：开批时刻已存在活跃认领（reservation 满足 `opens <= at < closes`）或停校（block）的短片，由批次一次性计算进 `excluded`（原因 `ALREADY_CLAIMED_BEFORE_OPEN` / `STOPPED_BEFORE_OPEN`），对所有志愿者的片单与分配硬过滤，不在批内重复出现。
3. **资格片单**：每位志愿者的 `sheet` 是经既有语言链、技能、时长半开区间、署名、市场/受众/生效窗口与锁定裁决后的合格短片，行结构与 `find-cues` 的 `rows` 完全一致并带 1 基 `rank`；`metrics`/`filters` 保留其召回对账与拒绝原因（如 `REVIEW_SKILL_GAP`、`CUE_REVIEW_ALREADY_CLAIMED`）。
4. **排他分配**：在志愿者—短片资格二分图上求字典序最小代价的最大基数匹配（短片到汇点容量恒为 1；志愿者到源点容量为 `capacity`）。代价分量依次为片稀缺排位（合格志愿者数升序、key 兜底）、志愿者可选片数（技能稀缺度）、报名下标、该志愿者片单内排位。先最大化被服务志愿者数（存在可行匹配时不让早报名者空等），再保护稀缺片与窄技能志愿者，最后以报名次序和接口排位仲裁。
5. **响应**：`assignments` 为排他派单明细（`volunteer`/`film`/`revision`/`rank`/`score`/`basis`）；`volunteers[].assigned` 为其首张派单行、`assignments` 为其全部派单、`status` 为 `assigned`/`waiting`；`conflicts` 列出多合格志愿者的争议片及归属；`unassigned_films` 与 `waiting_volunteers` 给出容量受限的剩余项；`metrics` 汇总边数、片数、派单数、排除数与争议数。分配依据码包括 `ONLY_ELIGIBLE_VOLUNTEER`、`VOLUNTEER_ONLY_OPTION`、`MAX_COVERAGE_MATCH`。

派单是规划结果，不写入认领事件；志愿者实际认领仍走 `POST /api/signals` 的 `reservation`（携带 `request`、`opens`、`closes`、`skills`、`path` 与 `units=1`，并由既有单 claim 容量与技能/语言链校验把关）。
