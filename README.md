> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 铜冶炼闪速炉工艺规程对话检索与车间密级权限失效系统 (`smelter_furnace_rag`)

面向铜冶炼闪速炉车间（熔炼主控、备料巡检、外协检修、保密配料参数）的纯 Python 3.11 标准库工程级对话检索与炉控核对单生成系统。

## 核心能力

- **多轮追问词法对齐 (`matte_dialog_lexer`)**：清洗 BOM 与零宽控制符（`Cf`），规范化全半角与工艺符号，精确维护每个分词在原始多轮文本中的字符 `[char_start, char_end)` 与 UTF-8 字节 `[byte_start, byte_end)` 偏移。
- **车间密级前置裁剪 (`workshop_acl_pruner`)**：在检索前依据岗位角色、工艺密级、作业区与显式优先级规则裁掉越权文档，顺序无关且绑定 `config_hash` 缓存。
- **规程修订 DAG 与半开时效解析 (`flash_rev_resolver`)**：通过 DFS / Tarjan 强连通分量检测并阻断循环修订链，结合 UTC 严格半开区间 `[effective_start, effective_end)` 自动失效作废旧版配料参数章节。
- **BM25 + 工艺参数余弦双路融合 (`slag_clause_fuser`)**：采用 Reciprocal Rank Fusion (RRF) 融合词法检索与工况参数向量检索（单路放缩常数倍排序不变），并支持混长短拼批零填充污染的批不变检索。
- **逐句溯源与自由能拒答 (`furnace_ground_check`)**：逐句核验炉控核对单的指标数值与引用章节出处，基于极值平移 Softmax 与 Helmholtz 自由能阈值对低证据或越权问题显式拒答。
- **SQLite WAL 乐观锁发布与缓存广播 (`smelter_edition_vault`)**：基于 `BEGIN IMMEDIATE` 事务乐观锁发布或作废规程版本，更新规范化 `config_hash` 并向三处下游缓存广播失效。
- **SHA-256 哈希链审计台账 (`charge_cite_ledger`)**：记录核对单签发、低证据拒答与越权拦截事件，支持 `fsync + os.replace` 原子 JSON 导出。
- **离线检索与忠实度评测 (`smelter_rag_eval`)**：计算 Recall@k、MRR 与引用忠实度，显式区分空相关集与无权限空检索池。

## 目录结构

- `configs/`：`smelter_rag_policy.json`（检索融合、校准门限、ACL 优先级规则与密级矩阵）与 `flash_sop_seed.json`（闪速炉工艺规程章节与修订链种子）。
- `docs/`：`SPEC.md`（数据契约与接口规范）与 `DESIGN.md`（模块分层与事务架构）。
- `sample_data/`：脏字符多轮追问样例、循环/过期修订样例与离线评测用例。
- `src/smelter_furnace_rag/`：8 个物理独立业务子包与顶层 SQLite WAL、编排、CLI、HTTP 服务入口。
- `tests/`：8 个独立模块单元测试与端到端测试。

## 快速运行

```bash
export PYTHONPATH=src

# 运行全套单元测试
python3 -m unittest discover -s tests -v

# 运行标准演示与退化场景演练
python3 -m smelter_furnace_rag.cli demo
python3 -m smelter_furnace_rag.cli degraded

# 启动 HTTP API 服务（默认监听 8000，Docker Compose 映射 19624:8000）
python3 -m smelter_furnace_rag.server --host 0.0.0.0 --port 8000
```

## Docker Compose 部署

```bash
docker compose up -d --build
curl -s http://127.0.0.1:19624/healthz
```
