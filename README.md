> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 公益字幕跨语校对

无障碍字幕协调员处理公益短片字幕复校请求，服务给出按语言链和校对资格筛出的可认领工作单。适用记录、词典及运营事件存放在本地 SQLite 文件中。查询响应包含对象修订号与处置原因。

## 运行与核对

```bash
PYTHONPATH=src python3 -m captionvol demo
python3 -m unittest
```

`demo` 使用临时台账，输出 `normal`、`degraded`、`updated` 与 `restored` 四个阶段，并在回滚后追加 `dispatch` 派单阶段。`initial_import.quarantine` 给出异常行号。`versions` 对应本次使用的词典、索引和业务裁决版号。`business_result` 是无障碍字幕协调员需要读取的结果。

## 批量派单

协调员用 `POST /api/dispatch`（或 `python3 -m captionvol dispatch --input 派单包.json`）把一批志愿者的复校查询送到同一版目录：每位志愿者一条 `find-cues` 式查询（技能在 `facts.available`），可带 `id` 与 `joined_at`（数组顺序即报名先后）。服务在开批时刻钉住一个发布版号与信号视图，先整批排除开批前已认领（活跃 reservation）或停校（block）的短片，再复用检索与业务裁决得到每人的可认领片单，最后做全局稀缺公平匹配：先最大化可服务志愿者数（同一短片一批只派一人、默认每人每批一张单），再按片稀缺度、志愿者选择面、报名次序与既有排位仲裁。响应的 `assignments` 是排他派单，`volunteers[].sheet` 是每人完整排位片单，`excluded`、`conflicts`、`waiting_volunteers` 给出对账依据；`versions` 四个阶段同号。发布后回滚再派单，整批召回与排位都按回滚后的同一版出单。请求结构见 [接口与数据说明](docs/SPEC.md)。

## 常用命令

```bash
PYTHONPATH=src python3 -m captionvol bootstrap
PYTHONPATH=src python3 -m captionvol status
```

`bootstrap` 把随附数据写入空台账。`find-cues --input 文件` 读取一条 JSON 查询，`import`、`publish`、`rollback`、`signal`、`dispatch` 接受同样的输入方式。`--input -` 从标准输入读取。请求结构见 [接口与数据说明](docs/SPEC.md)。

## 启动服务

```bash
docker compose up -d --build
docker compose exec -T app python3 -m captionvol bootstrap
curl -fsS http://127.0.0.1:18214/healthz
curl -fsS http://127.0.0.1:18214/routes
```

本机可执行 `PYTHONPATH=src python3 -m captionvol serve`。HTTP 维护端点使用环境变量 `SERVICE_OPERATOR_TOKEN`，其他已配置身份使用各自的令牌。示例查询存于 `sample_data/caption-drops.json` 的 `normal` 字段。测试可用 Python 3.11 自带的 `unittest`，已有 pytest 的环境也可直接执行 `pytest -q`。
