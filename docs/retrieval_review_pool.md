# 检索评测池与人工相关性审核

## 1. 目的

固定金标中的检索样例目前只有 5 个主题，适合回归测试，但不足以代表社科检索总体效果。`retrieval_review_pool_v2.json` 将 30 个跨学科主题分别从语义向量、全文短语和受控概念词三条独立通道取候选，并保留各通道名次。该文件只是人工审核队列，不是自动生成的金标。

当前生产快照包含 30 个主题、673 个唯一候选；每个主题有 20–29 个候选，没有任何自动相关性判定。使用的线上排序版本为 `researchkg.semantic_query.v2`。

## 2. 生成命令

```bash
PYTHONPATH=src python3 -m cli build-retrieval-review-pool \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --topics configs/retrieval_topics_v2.jsonl \
  --model /tos-mlp-zgci/.researchkg_models/Erlangshen-Roberta-110M-NLI \
  --per-channel-limit 10 \
  --minimum-candidates 20 \
  --max-channel-limit 40 \
  --output data/evaluations/retrieval_review_pool_v2.json
```

若三条通道结果重叠过多，生成器会逐步扩大该主题的通道深度，直到获得至少 20 个唯一候选或达到上限。使用同一输出路径重新生成时，已有的非空人工判定会按“主题 ID + 论文 ID”保留。

## 3. 候选证据

每个候选保存：

- 题名、摘要、年份和原始页面；
- 池内综合名次及 `query_score`；
- `semantic_vector`、`lexical_fulltext`、`lexical_concept_terms` 三路名次；
- 向量分数、概念词分数、命中的查询词；
- 待填写的 `judgment`、`reviewer`、`rationale` 和 `reviewed_at`。

通道名次和模型分数只帮助审核，不能替代人工相关性判断。

## 4. 三级相关性标准

| judgment | 含义 | 判定标准 |
|---:|---|---|
| 2 | 高度相关 | 查询主题是论文题名或摘要的核心研究问题 |
| 1 | 部分相关 | 只覆盖查询的一个方面，或查询主题仅作为机制、背景、对象出现 |
| 0 | 不相关 | 仅有词面重合，核心研究问题与查询不一致 |

每条判定必须填写审核人和简短理由。不能只根据题名判断的，应阅读摘要；摘要仍不足时保留未判定状态，不得猜测。

## 5. 四人审核表

- 使用以下命令按完整主题进行贪心均衡分配，不会把同一主题拆给两个人：

```bash
PYTHONPATH=src python3 -m cli export-retrieval-review-assignments \
  --pool data/evaluations/retrieval_review_pool_v2.json \
  --output-dir outputs/retrieval_review_assignments_v2
```

- 默认四名审核人为“组员1–组员4”，也可重复传入 `--reviewer 姓名` 指定真实姓名；
- 当前分配分别为 178、158、177、160 条，共 30 个主题、673 条候选；
- 输出 CSV 使用 UTF-8 BOM，可直接用 Excel 打开；只允许修改 `judgment`、`reviewer`、`rationale`、`reviewed_at`；
- 完成首轮后交叉复核相邻组，冲突项由第三人裁决；
- 每人使用独立 CSV，避免同时编辑同一个 JSON 文件。

只有完成命名审核、理由记录和冲突裁决的候选，才能进入下一版固定金标。未判定候选和模型自动分数不得写成 `relevant_paper_ids`。

## 6. 回收、校验与评测

四份 CSV 回收后执行：

```bash
PYTHONPATH=src python3 -m cli import-retrieval-judgments \
  --pool data/evaluations/retrieval_review_pool_v2.json \
  --review-csv outputs/retrieval_review_assignments_v2/reviewer_01.csv \
  --review-csv outputs/retrieval_review_assignments_v2/reviewer_02.csv \
  --review-csv outputs/retrieval_review_assignments_v2/reviewer_03.csv \
  --review-csv outputs/retrieval_review_assignments_v2/reviewer_04.csv \
  --output data/evaluations/retrieval_review_pool_v2_reviewed.json \
  --metrics-output data/evaluations/retrieval_review_metrics_v2.json \
  --k 10
```

导入器会拒绝非法标签、未知候选、被修改的主题/论文 ID、重复冲突判定以及覆盖已有不同判定。指标只汇总候选全部审核完成的主题；不完整主题会列入 `incomplete_topics`，不会混进宏平均。

## 7. 解释边界

- 池化深度保证候选多样性，不等于召回完整性；
- `pooled_recall_at_k` 的分母是审核池中的相关论文，不是全库所有相关论文；
- 当前 30 个主题仍是分层样本，不代表全部社科学科；
- 语义相似是检索证据，不是引用、思想继承或事实正确性证据；
- 金标扩展后应同时报告新旧版本结果，避免更换样本造成指标不可比。
