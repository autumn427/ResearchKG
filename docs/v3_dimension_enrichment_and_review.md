# ResearchKG V3：多维标签补全与消歧审核

本阶段在 20,654 篇生产论文上补充研究领域、研究方法、研究流派、产业归属和创新类型，并对剩余同名实体候选完成分层审核。所有自动标签和实体判断均保留证据边界；同名本身不构成合并理由。

## 1. 多维标签体系

| 维度 | 节点类型 | 关系 | 判定原则 |
|---|---|---|---|
| 研究领域 | `ResearchField` | `IN_FIELD` | 标题或摘要明确出现学科术语 |
| 研究方法 | `Method` | `USES_METHOD` | 明确出现 DID、问卷、访谈、案例、计量模型等方法术语 |
| 研究流派 | `ResearchSchool` | `BELONGS_TO_SCHOOL` | 只接受明确流派或理论传统名称，不从主题反推 |
| 产业归属 | `Industry` | `APPLIES_TO_INDUSTRY` | 论文明确讨论产业或应用部门 |
| 创新类型 | `InnovationType` | `HAS_INNOVATION_TYPE` | 依据论文自述的理论、方法、实证、政策应用或数据测度贡献 |

每一条关系都包含：`source_paper_id`、`evidence_path`、`evidence_text`、`matched_text`、`rule_id`、`extractor_version`、`content_sha256` 和置信度。规则只扫描标题与摘要；不会把语义相似或引用邻居当成标签依据。

创新类型采用五类受控词表：理论型创新、方法型创新、实证型贡献、政策应用型贡献、数据测度型创新。它表示论文自述的贡献形态，不等同于专家认定的原创性等级。

## 2. 增量执行

预览不会写数据库：

```bash
PYTHONPATH=src python -m cli enrich-dimensions \
  --db data/processed/zszwx/entity_graph_v02/graph.db
```

显式应用并保存报告：

```bash
PYTHONPATH=src python -m cli enrich-dimensions \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --output data/processed/zszwx/entity_graph_v02/dimension_enrichment_v1.json \
  --apply
```

逐篇增量更新时重复传入 `--paper-id`。任务会先比较论文内容哈希，再更新当前标签、将历史审计行标为 `stale`，并只删除本抽取器生成的旧关系；人工或其他模型生成的关系不受影响。

同步 Neo4j：

```bash
PYTHONPATH=src python -m cli sync-dimensions-neo4j \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --neo4j-env .secrets/neo4j.env \
  --apply
```

## 3. 当前生产结果（2026-08-09）

| 维度 | 论文数 | 自动证据关系数 |
|---|---:|---:|
| 研究领域 | 6,593 | 7,508 |
| 研究方法 | 1,710 | 2,028 |
| 研究流派 | 942 | 971 |
| 产业归属 | 2,870 | 3,141 |
| 创新类型 | 1,502 | 1,579 |
| 合计（论文去重） | 9,762 | 15,227 |

SQLite 中另有早期人工/画像标注，因此图谱界面的同类关系总数会比上表多 1～2 条。Neo4j 已严格同步上述 15,227 条本阶段关系。

可在网站选择“研究方法”后搜索“双重差分”，进入该节点即可看到 138 篇关联论文；展开关系后可检查摘要原文和 `method.did` 规则编号。

Neo4j 示例：

```cypher
MATCH path=(p:Paper)-[r:USES_METHOD]->(m:Method)
WHERE m.label = '双重差分法（DID）'
RETURN path
LIMIT 50;
```

```cypher
MATCH (p:Paper)-[r]->(d)
WHERE d:ResearchField OR d:Method OR d:ResearchSchool OR d:Industry OR d:InnovationType
RETURN p.label AS paper, type(r) AS relation, d.label AS label,
       r.confidence AS confidence, r.evidence_json AS evidence
LIMIT 100;
```

## 4. 实体消歧审核

辅助审核命令会评估全部待审候选，但不会建立规范映射：

```bash
PYTHONPATH=src python -m cli assess-entity-candidates \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --assessed-by reviewer-name \
  --apply
```

审核分层：

- `ready_for_confirmation`：同名且具有两个相互独立的强上下文信号，仍需人工确认。
- `manual_priority`：只有一个上下文信号，优先查看双方论文、机构和共同作者。
- `insufficient_evidence`：只有同名证据，明确保持未合并。

本轮人工核对并确认“唐斯斯”和“彭希哲”两组：双方名称完全一致，机构一致，存在共同作者，论文主题与时间线相容。连同前期“陈纳”一组，当前已确认 3 组规范映射；原始节点和关系全部保留，可通过 `reopen-entity-candidate` 撤销。

剩余 3,998 组中，232 组为 `manual_priority`，3,766 组为 `insufficient_evidence`。这些记录没有被强制合并，这是当前数据下更安全的审核结论。

## 5. 验证与恢复

- 全套测试：70 项通过。
- SQLite：`PRAGMA integrity_check = ok`。
- Neo4j：五类关系分别计数并与 SQLite 本抽取器关系数完全一致。
- 写入前备份：`data/backups/sqlite/graph_before_dimensions_20260809T003900Z.db`。
- 备份 SHA-256：`a2f3361b45f375e74d3198f6d6c91a62034624530dcdf72ee18f9a97c7462510`。

当前规则强调精确率，因此未命中不代表论文没有相应属性。下一阶段可在人工标注样本上训练或评估 LLM/分类器，再把模型输出作为独立来源写入，不能直接覆盖规则证据。
