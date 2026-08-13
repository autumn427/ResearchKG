# ResearchKG V2：消歧、语义检索与证据化综述

本阶段补齐三条可独立审计、又能组成闭环的生产链路：实体消歧、增量语义索引、观点溯源综述。所有写操作默认是 dry-run；必须显式增加 `--apply` 才写入 SQLite。

## 1. 实体消歧

候选生成同时利用规范化姓名、来源编码、共同机构、共同作者和共同论文。系统只建立审核队列，不会根据同名直接合并节点。

```bash
PYTHONPATH=src python3 -m cli resolve-entity-candidates \
  --db data/processed/zszwx/entity_graph_v02/graph.db

PYTHONPATH=src python3 -m cli resolve-entity-candidates \
  --db data/processed/zszwx/entity_graph_v02/graph.db --apply

PYTHONPATH=src python3 -m cli entity-resolution-status \
  --db data/processed/zszwx/entity_graph_v02/graph.db

PYTHONPATH=src python3 -m cli entity-resolution-candidate \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --candidate-id resolution-candidate:...
```

审核通过时写入 `entity_canonical_map`，原节点与原边仍然保留，因此决定可审计、可逆，不会破坏来源证据。

```bash
PYTHONPATH=src python3 -m cli review-entity-candidate \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --candidate-id resolution-candidate:... \
  --decision merge --canonical-id author:... \
  --reviewer "reviewer-name" --reason "机构与合作者证据一致" --apply

# 撤销规范映射并重新进入待审队列（保留完整决策历史）
PYTHONPATH=src python3 -m cli reopen-entity-candidate \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --candidate-id resolution-candidate:... \
  --reviewer "reviewer-name" --reason "补充证据后重新审核" --apply
```

## 2. 增量语义索引

索引文本由论文标题和摘要组成。每篇论文保存内容 SHA-256、模型工件指纹、向量维度和更新时间；只有内容或模型版本变化的论文才重新编码。当前向量以归一化 float16 存储在 `paper_embeddings`，适合两万至数十万篇的渐进式原型。

```bash
PYTHONPATH=src python3 -m cli build-semantic-index \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --model /tos-mlp-zgci/.researchkg_models/Erlangshen-Roberta-110M-NLI

PYTHONPATH=src python3 -m cli build-semantic-index \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --model /tos-mlp-zgci/.researchkg_models/Erlangshen-Roberta-110M-NLI \
  --batch-size 64 --max-length 192 --apply
```

混合检索使用 reciprocal-rank fusion 融合图关系/关键词和语义结果。查询排序 v2 固定使用 200 条候选池，使请求前 10 与前 20 时共享同一排序前缀；向量、全文和可审计概念词的 RRF 权重分别为 `0.75`、`2.5` 和 `4.0`。每条结果返回 `query_retrieval_version=researchkg.semantic_query.v2`，便于评测回溯。明确的 `CITES` 边始终优先；语义相似只标记为检索证据，不会被解释为引用或思想传承。

## 3. 证据化综述 Agent

```bash
PYTHONPATH=src python3 -m cli review-opinion \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --query "数字经济" --depth 2 --branching 4 --max-nodes 25 \
  --semantic-model /tos-mlp-zgci/.researchkg_models/Erlangshen-Roberta-110M-NLI \
  --format markdown --output data/processed/zszwx/digital_economy_review.md
```

无大模型密钥时，系统也能生成确定性综述，包括时间阶段、代表论文、观点关系、局限和 `[P编号]` 证据目录。配置兼容 API 后可用 `--mode llm` 做受证据约束的改写；输出中的论文编号会经过白名单验证，模型不能引用检索集合之外的论文。

查看器新增：

- `GET /api/semantic-search?q=...&limit=20`
- `GET /api/opinion-review?q=...&depth=2&branching=4&max_nodes=25`
- `GET /api/entity-resolution/status?limit=20`
- `GET /api/entity-resolution/candidate?candidate_id=...`
- `/api/stats` 中的 `semantic_index` 覆盖率与模型信息

## 4. 证据边界

- 同名是候选证据，不等于同一实体。
- 语义相似是召回证据，不等于引用、继承或因果。
- 只有显式且保留参考文献原文的 `CITES` 边能作为直接引用证据。
- 尚未校准的观点关系分数不能作为确定事实。
- 生产写入前应执行 `scripts/backup_sqlite_graph.sh`，写入后运行全量测试与 `PRAGMA integrity_check`。
