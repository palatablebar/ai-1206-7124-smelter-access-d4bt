# `smelter_furnace_rag` 架构设计文档

## 1. 设计目标

本系统服务于铜冶炼闪速炉（Flash Smelting Furnace）生产运行与检修场景，解决以下四类高风险工程问题：
1. **越权信息泄露风险**：外协检修或备料巡检人员提问时，保密配料参数或熔炼主控参数必须在检索打分前被物理裁剪，不能进入候选排序池或参考上下文。
2. **作废规程误引用风险**：工艺规程存在多轮修订、替代与紧急作废，必须阻断修订环路并严格依据 UTC 半开时效窗屏蔽已替代或到期章节。
3. **多轮追问字符偏移错位**：值班炉长录入的追问文本常夹带 BOM、零宽控制符与全半角混写，需保证词法规范化后仍能精确回溯原文字符与 UTF-8 字节区间。
4. **低证据编造风险**：检索证据不足或数值冲突时，采用平稳对数指数和（LogSumExp）与自由能门槛显式拒答，并通过 SHA-256 哈希链留存可核验台账。

## 2. 模块分层与单向依赖拓扑（DAG）

```
                   smelter_workflow / cli / server
        ┌──────────────────┬──────────────────┬──────────────────┐
        ▼                  ▼                  ▼                  ▼
matte_dialog_lexer   smelter_edition_vault  slag_clause_fuser  smelter_rag_eval
                           │     │     │          │                  │
            ┌──────────────┘     │     └──────────┼──────────┐       │
            ▼                    ▼                ▼          ▼       ▼
   workshop_acl_pruner   flash_rev_resolver   charge_cite_ledger   furnace_ground_check
```

- **底层存储基础设施** (`smelter_wal_db.py`)：封装 SQLite WAL 模式、`BEGIN IMMEDIATE` 写锁控制、规范化 JSON 哈希与 `fsync + os.replace` 原子写盘。
- **M1 `matte_dialog_lexer`**：多轮对话清洗、字符/字节偏移映射表与闪速炉工艺槽位提取（冰铜品位、氧料比、硅铁比、反应塔温度、炉号）。
- **M2 `workshop_acl_pruner`**：基于显式优先级和确定性规则排序的前置权限过滤器，绑定 `config_hash` 缓存。
- **M3 `flash_rev_resolver`**：基于 3 色 DFS 与 Tarjan 强连通分量的修订 DAG 校验器与 UTC `[effective_start, effective_end)` 时效裁决器，绑定 `config_hash` 缓存。
- **M4 `slag_clause_fuser`**：合法有效文档池上的 BM25 + 工艺参数余弦双路 RRF 秩融合检索器，支持批不变掩码批处理。
- **M5 `furnace_ground_check`**：逐句事实与引用溯源核查器，叠加极值平移 Softmax 校准与 Helmholtz 自由能拒答判断。
- **M6 `smelter_edition_vault`**：规程与策略版本仓库，在 `BEGIN IMMEDIATE` 事务中验证 `expected_version == active_version`，发布或作废后更新 `config_hash` 并同步向 `workshop_acl_pruner`、`flash_rev_resolver`、`charge_cite_ledger` 广播缓存失效。
- **M7 `charge_cite_ledger`**：SHA-256 哈希链审计台账，关联 `config_hash` 缓存状态并支持原子导出。
- **M8 `smelter_rag_eval`**：离线评测引擎，按场景分类统计 Recall@k、MRR、引用忠实度、空相关集拒答率与无权限拦截准确率。

## 3. 并发与缓存一致性机制

- **乐观锁发布/作废**：所有版本变更均通过 `SmelterWalDatabase.immediate_transaction()` 执行，先读取 `edition_head.active_version`，若不等于调用方传入的 `expected_version` 则立即抛出冲突异常并回滚。
- **单向缓存失效广播**：`SmelterEditionVaultService` 维护下游失效回调列表并持有对 M2、M3、M7 缓存清理接口的直接引用。每次版本发布或作废成功后，生成新 `config_hash`，立即触发三处下游失效并记录失效序列号。
