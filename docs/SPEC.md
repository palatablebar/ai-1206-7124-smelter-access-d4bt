# `smelter_furnace_rag` 接口与数据契约规范

## 1. 车间角色与工艺密级定义

| 角色标识 | 中文名称 | 默认允许最高密级 | 说明 |
|---|---|---|---|
| `external_contractor` | 外协检修 | `public_safety` | 仅可检索通用安全与停炉检修隔离通用条文 |
| `prep_patrol` | 备料巡检 | `prep_routine` | 可检索通用安全与精矿干燥/配料皮带巡检条文 |
| `smelter_control` | 熔炼主控 | `furnace_control` | 可检索反应塔风量、氧料比与常规冰铜品位控制规程 |
| `chief_metallurgist` | 保密配料组 | `secret_batching` | 具备保密配料参数、特种熔剂配比与高负荷调整条文权限 |

规则仲裁采用确定性排序 `(priority DESC, effect_rank DESC, rule_id ASC)`，同优先级下显式 `deny` 优先于 `allow`，与配置文件中规则条目排列顺序完全无关。

## 2. 修订时效与循环阻断规范

- 修订节点包含 `revision_id`、`doc_id`、`supersedes`（父修订边列表）、`status`（`active` / `revoked` / `superseded`）、`effective_start`（ISO-8601 UTC）、`effective_end`（ISO-8601 UTC 或 `null`）。
- 有效时段严格按半开区间 `[effective_start, effective_end)` 判定：`start <= query_ts < end`。当 `query_ts == effective_end` 时，该旧修订立即判定失效。
- 修订依赖图中如存在环路或自环，Tarjan / DFS 检测器将其标记为环路阻断，禁止进入检索池。

## 3. CLI 命令接口

入口：`python3 -m smelter_furnace_rag.cli [--db PATH] [--policy PATH] [--seed PATH] <command>`

- `demo`：执行标准多轮问答、合法检索、核对单生成与哈希链记录演示。
- `degraded`：执行脏字符偏移保真、越权前置拦截、修订环路阻断、半开边界作废、RRF 放缩不变、批不变检索与低证据拒答演练。
- `ask --role ROLE --zone ZONE [--question TEXT | --input FILE] [--query-utc ISO]`：执行单次多轮问答检索与核对单核验。
- `edition state`：查看当前生效规程版本、`config_hash` 与修订历史。
- `edition publish --input FILE --expected-version N`：乐观锁发布新策略/规程版本并广播缓存失效。
- `edition revoke --doc-id DOC --revision-id REV --expected-version N`：作废指定修订并触发下游缓存失效。
- `eval [--input FILE] [--k K]`：执行离线评测并输出 Recall@k、MRR、忠实度与空集分类明细。

## 4. HTTP JSON API 契约

默认端口映射：容器内 `8000`，宿主机 `19624`。非法 JSON、缺失必填字段、越界数值或版本冲突分别返回对应 `400` / `409` JSON 错误体 `{"error": {"code": "...", "message": "..."}}`。

- `GET /healthz`：健康检查，返回 `active_version`、`config_hash` 与 `wal_mode`。
- `GET /routes`：返回全部已注册 HTTP 路由清单。
- `POST /api/rag/ask`：执行完整多轮清洗 -> ACL 前置裁剪 -> 修订解析 -> RRF 检索 -> 逐句核验 -> 台账入链。
- `POST /api/rag/acl-prune`：独立执行车间密级前置裁剪并输出允许列表与拦截审计明细。
- `POST /api/rag/ground`：独立执行核对单逐句溯源核验与自由能拒答判定。
- `GET /api/editions/state`：查询当前版本状态、缓存失效计数与修订版本历史。
- `POST /api/editions/publish`：乐观锁发布新版配置/规程，校验 `expected_version`。
- `POST /api/editions/revoke`：乐观锁作废指定修订条目，更新 `config_hash` 并广播失效。
- `POST /api/eval/rag`：批量评测离线检索与引用忠实度数据集。
- `GET /api/ledger/chain`：校验并返回 SHA-256 哈希链审计台账。
