# 学术观点溯源 Agent V1

该命令接受论文节点 ID 或核心观点文本，在 SQLite 图谱上执行 1–3 层受限游走，优先选择已由参考文献原文核验的直接引用边，并输出论文时间线、路径分数、引用方向与原文、共享作者/机构/期刊/主题或文本证据，以及已有的观点支持/冲突评分。

```bash
PYTHONPATH=src python -m cli trace-opinion \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --query "数字经济" \
  --depth 2 \
  --branching 4 \
  --max-nodes 25 \
  --format markdown \
  --output data/processed/zszwx/opinion_trace_demo.md
```

也可以从指定论文出发：

```bash
PYTHONPATH=src python -m cli trace-opinion \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:791477 \
  --depth 3 \
  --format json
```

## 游走策略

- 每层先调用可解释相关论文检索；
- 已核验 `CITES` 邻居优先于仅有元数据或文本相似度的候选，并按最高归一化边分数进入下一层；入向表示“候选论文引用当前论文”，出向表示“当前论文引用候选论文”；
- 每条已核验引用证据保留 `edge_id`、`raw_reference`、`resolution_method` 和 `confidence`，网页端以绿色证据卡展示；
- 使用同层最高相关度归一化，并施加 `0.82` 的深度衰减；
- 当输入是核心观点时，扩展节点还必须通过观点文本锚定过滤，避免仅因共同机构或期刊偏离主题；
- 每个节点最多扩展 `branching` 个新节点；
- 总节点数受 `max-nodes` 硬限制；
- 保存父节点、路径分数和每条入选边的原始证据；
- 已经进入时间线的节点不会反向再次入选，避免同一引用从两个端点重复游走形成二节点回环；
- 若数据库已有观点关系评分，则附加有符号分数、模型版本和校准状态。

## 解释边界

`verified_citation=true` 只表示原始参考文献已被保守解析并唯一匹配到库内论文，并不自动等同于观点支持、反驳或思想继承。共享作者、机构、期刊、主题或文本相似度只用于候选游走，不自动声称引用或思想继承。源数据没有参考文献时，系统不会生成 `CITES`。观点关系模型尚未经过项目领域标注集校准，因此结果用于调研辅助与人工复核，不用于自动科研判断。
