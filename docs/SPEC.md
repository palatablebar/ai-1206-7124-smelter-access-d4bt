# `smelter_furnace_rag` 接口与数据契约规范

## 1. 车间角色与工艺密级定义

| 角色标识 | 中文名称 | 默认允许最高密级 | 说明 |
|---|---|---|---|
| `external_contractor` | 外协检修 | `public_safety` | 仅可检索通用安全与停炉检修隔离通用条文 |
| `prep_patrol` | 备料巡检 | `prep_routine` | 可检索通用安全与精矿干燥/配料皮带巡检条文 |
| `smelter_control` | 熔炼主控 | `furnace_control` | 可检索反应塔风量、氧料比与常规冰铜品位控制规程 |
| `chief_metallurgist` | 保密配料组 | `secret_batching` | 具备保密配料参数、特种熔剂配比与高负荷调整条文权限 |

规则仲裁采用确定性排序 `(priority DESC, effect_rank DESC, rule_id ASC)`，同优先级下显式 `deny` 优先于 `allow`，与配置文件中规则条目排列顺序完全无关。

### 1.1 步骤级密级与外协检修核对单

- 规程文档可携带 `maintenance_steps` 检修步骤数组，每个步骤独立声明 `classification`（缺省回落到文档密级）、`depends_on_secret`、`safety_limits` 与 `instruction`。
- 外协问答时先在**检索打分前**执行文档级 + 步骤级双重硬裁剪：依赖保密配料条件的步骤从文档副本中物理删除，不进入 BM25/向量候选池，也不会出现在核对单、台账或任何响应载荷中。
- `maintenance_checklist` 仅由裁剪后幸存的公开步骤拼装，判定口径：
  - `ISSUE`：仅签发公开步骤且追问未触及越权内容；
  - `PARTIAL_ISSUE`：公开步骤可签发，但追问词法命中被裁剪的保密步骤/文档；
  - `REFUSE`：无任何公开步骤可签发。
- 越权拦截记录只保留元数据（`doc_id`/`step_id`/密级/命中规则/命中主题词），绝不包含保密步骤正文或参数。

### 1.2 特批（限时授权）三元组约束

- 特批由 `clearance_grant_vault` 持久化在 SQLite WAL 中，严格限定为 `(operator_id, workshop_zone, classification)` 三元组：仅限本人、仅限指定作业区、仅限单一密级，不向其他人员、其他作业区或更高密级传导。
- 请求载荷中的 `clearance_overrides` 一律拒绝（`AclPolicyError`）；只有特批仓库经工作流注入的 `trusted_clearance_overrides` 生效，且其优先级高于显式 `deny` 规则，命中规则标记为 `SPECIAL_CLEARANCE_GRANT`。
- 同一三元组只允许一条活跃特批，重复授予报错；撤销后保留历史行并允许重新授予。
- 每次问答先做 O(1) 的特批 head 版本检查：任意实例提交授予/撤销后，其他实例的**下一次问答**即按新权限处理；head 变更同步使 ACL 与检修核对单缓存失效。

## 2. 修订时效与循环阻断规范

- 修订节点包含 `revision_id`、`doc_id`、`supersedes`（父修订边列表）、`status`（`active` / `revoked` / `superseded`）、`effective_start`（ISO-8601 UTC）、`effective_end`（ISO-8601 UTC 或 `null`）。
- 有效时段严格按半开区间 `[effective_start, effective_end)` 判定：`start <= query_ts < end`。当 `query_ts == effective_end` 时，该旧修订立即判定失效。
- 修订依赖图中如存在环路或自环，Tarjan / DFS 检测器将其标记为环路阻断，禁止进入检索池。

## 3. CLI 命令接口

入口：`python3 -m smelter_furnace_rag.cli [--db PATH] [--policy PATH] [--seed PATH] <command>`

- `demo`：执行标准多轮问答、合法检索、核对单生成与哈希链记录演示。
- `degraded`：执行脏字符偏移保真、越权前置拦截、修订环路阻断、半开边界作废、RRF 放缩不变、批不变检索与低证据拒答演练。
- `ask --role ROLE --zone ZONE [--question TEXT | --input FILE] [--query-utc ISO]`：执行单次多轮问答检索与核对单核验。
- `maintenance --role ROLE --zone ZONE [--question TEXT | --input FILE]`：面向外协的检修核对单，输出公开可执行步骤、步骤级隔离明细与越权拦截台账编号。
- `clearance state`：查看特批 head 版本、`clearance_hash` 与活跃/历史授权。
- `clearance grant --operator-id ID --role ROLE --zone ZONE --classification CLS --reason TEXT`：授予限本人、限作业区、限密级的特批并写入审计台账。
- `clearance revoke --operator-id ID --zone ZONE --classification CLS --reason TEXT`：撤销特批，各实例下次问答立即按新权限执行。
- `edition state`：查看当前生效规程版本、`config_hash` 与修订历史。
- `edition publish --input FILE --expected-version N`：乐观锁发布新策略/规程版本并广播缓存失效。
- `edition revoke --doc-id DOC --revision-id REV --expected-version N`：作废指定修订并触发下游缓存失效。
- `eval [--input FILE] [--k K]`：执行离线评测并输出 Recall@k、MRR、忠实度与空集分类明细。

## 4. HTTP JSON API 契约

默认端口映射：容器内 `8000`，宿主机 `19624`。非法 JSON、缺失必填字段、越界数值或版本冲突分别返回对应 `400` / `409` JSON 错误体 `{"error": {"code": "...", "message": "..."}}`。

- `GET /healthz`：健康检查，返回 `active_version`、`config_hash` 与 `wal_mode`。
- `GET /routes`：返回全部已注册 HTTP 路由清单。
- `POST /api/rag/ask`：执行完整多轮清洗 -> ACL 前置裁剪 -> 修订解析 -> RRF 检索 -> 逐句核验 -> 台账入链。
- `POST /api/rag/maintenance-checklist`：外协检修核对单，仅返回公开步骤、步骤级隔离/越权拦截元数据与台账编号，不返回任何保密正文。
- `POST /api/rag/acl-prune`：独立执行车间密级前置裁剪（含步骤级裁剪）并输出允许列表与拦截审计明细。
- `POST /api/rag/ground`：独立执行核对单逐句溯源核验与自由能拒答判定。
- `GET /api/clearance/state`：查询特批 head 版本、活跃授权、全部历史与缓存诊断。
- `POST /api/clearance/grant`：授予 `(operator_id, workshop_zone, classification)` 三元组特批，缺字段返回 `400`。
- `POST /api/clearance/revoke`：撤销三元组特批，触发各实例 ACL/核对单缓存失效。
- `GET /api/editions/state`：查询当前版本状态、缓存失效计数与修订版本历史。
- `POST /api/editions/publish`：乐观锁发布新版配置/规程，校验 `expected_version`。
- `POST /api/editions/revoke`：乐观锁作废指定修订条目，更新 `config_hash` 并广播失效。
- `POST /api/eval/rag`：批量评测离线检索与引用忠实度数据集。
- `GET /api/ledger/chain`：校验并返回 SHA-256 哈希链审计台账。
