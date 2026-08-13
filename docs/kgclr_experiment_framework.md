# KGCLR 多主题对比与消融实验框架 v1

## 1. 研究问题

本框架回答三个可检验问题：

1. 冻结证据与引文白名单是否减少越界引文并提高机器有效率；
2. 知识图谱关系语义相较平面 RAG 是否改善证据边界与跨文献综合；
3. 审稿 Agent 闭环是否在可接受调用成本内提高“无硬失败达标率”。

自动评测只提供工程代理指标。句子是否真正得到证据支持、跨文献综合是否完整、模型评分是否接近专家，必须由盲评数据回答。

## 2. 四组主实验

| 组别 | 生成输入 | 生成阶段是否使用审稿反馈 | 公平评价 |
|---|---|---|---|
| A 直接提示 | 查询与研究范围，不提供检索证据，禁止虚构P编号 | 否 | 统一评审 Agent；缺少引文将触发硬失败 |
| B 平面 RAG | 混合向量/词项检索的前25篇，提供摘要与观点，不提供图关系 | 否 | 统一评审 Agent |
| C 图谱证据 | ResearchKG图游走冻结的25篇证据，区分直接引用与检索相关 | 否 | 统一评审 Agent |
| D 完整KGCLR | 与C相同的冻结证据 | 是，最多5轮；85分且无硬失败时早停 | 选中稿再接受一次统一评审 |

C与D对同一主题复用完全相同的图谱证据指纹，隔离审稿闭环的增量贡献。B保留自己的平面检索证据指纹。A故意不接受检索证据，用作参数知识基线。

## 3. 主题与重复

正式配置选择5个不同领域主题：

- 数字经济与制造业转型；
- 乡村振兴与农村金融；
- 平台经济与劳动权益保障；
- 人工智能伦理与社会治理；
- 灵活就业与劳动保障。

每组每主题独立运行3次，共60个候选结果。D组每次最多5轮，因此60个候选不等于60次API调用。当前上界为255次，实际会因早停而减少。运行器在创建模型客户端前检查硬预算，超过预算直接退出。

## 4. 指标口径

### 4.1 主指标

1. machine_valid_rate：通过结构、白名单、就近引文、citations数组一致性和最低覆盖率的运行比例。
2. evaluation_score_total：统一评审 Agent 的规范化总分；仅作内部代理指标。
3. publishable_without_hard_failure_rate：统一评审总分不低于85、decision为publish且硬失败为空的运行比例。

### 4.2 诊断指标

- evidence_coverage_ratio：实际使用的唯一证据ID / 当前组可用证据ID。
- verified_citation_usage_share：已使用证据中，经图谱标记为直接引用路径的比例。该指标不适用于B的关系判断。
- 五项审稿分项：证据忠实度、综合完整性、学术严谨性、结构与可读性、引文可追溯性。

### 4.3 护栏

- unsupported_evidence_id_rate：越界唯一ID / 文中唯一ID。它只验证ID白名单，不验证句子语义支持。
- hard_failure_rate：至少存在一项硬失败的运行比例。
- api_calls、duration_seconds和estimated_tokens。Token为字符近似值，不是账单。

### 4.4 人工盲评指标

人工表结构见 configs/kgclr_human_review_schema_v1.json。核心指标为claim support precision、引用关系边界违反率、跨文献综合完整度、重大错误率，以及专家之间、专家与Agent之间的加权Kappa或ICC。

## 5. 使用方法

### 5.1 查看完整矩阵和成本上界

    PYTHONPATH=src python scripts/run_kgclr_experiments.py \
      --config configs/kgclr_experiment_v1.json \
      --output-dir outputs/kgclr_experiment_v1 \
      --plan

### 5.2 不调用LLM，冻结并核验5个主题证据集

    PYTHONPATH=src python scripts/run_kgclr_experiments.py \
      --config configs/kgclr_experiment_v1.json \
      --output-dir outputs/kgclr_experiment_v1 \
      --evidence-only

### 5.3 先运行单主题试点

密钥和接口地址只通过环境变量提供。v1 配置已登记此前从平台候选中选出的高能力模型 `deepseek-v4-pro@ctyun`；环境变量可覆盖它。可让生成、审稿和统一评价使用不同模型；若角色变量缺失，则依次回退到统一模型变量和配置中的登记模型。

    export RESEARCHKG_LLM_API_KEY='由安全环境注入'
    export RESEARCHKG_LLM_BASE_URL='由Token平台提供'
    # 可选：覆盖配置中已登记的模型
    export RESEARCHKG_LLM_MODEL='统一模型ID'
    # 可选：分别设置RESEARCHKG_GENERATOR_MODEL、RESEARCHKG_REVIEWER_MODEL、RESEARCHKG_EVALUATOR_MODEL

    PYTHONPATH=src python scripts/run_kgclr_experiments.py \
      --config configs/kgclr_experiment_pilot_v1.json \
      --output-dir outputs/kgclr_experiment_pilot_v1

命令行不接受密钥值，输出与审计文件也不保存密钥。

若不希望设置持久环境变量，可在服务器交互终端直接运行安全启动器：

    cd /path/to/ResearchKG
    python3 scripts/run_kgclr_pilot_secure.py

启动器会隐藏读取密钥，并询问兼容 API 地址；密钥只传给本次子进程，不写入配置、命令行参数或输出文件。

### 5.4 正式60候选实验

只有单主题试点的结构、评分和成本审计通过后，才运行正式配置。正式运行会写出：

- evidence/：每个主题的证据指纹；
- runs/：每个主题、组别和重复的独立审计JSON；
- experiment_results.json：完整结果；
- experiment_results.csv：统计分析用宽表；
- experiment_report.md：组别汇总；
- call_audit：任务、模型、时长、输入/输出字符数和估算Token，不含密钥。

## 6. 解释边界与停止条件

- 白名单通过不代表语义支持正确。
- 模型评分不得写成专家审稿或期刊录用结果。
- 5个主题不足以证明跨学科普适性，正式论文应报告主题选择依据。
- 同一模型承担生成和评价时必须标记自增强偏差；优先采用异构模型。
- 若试点出现任何越界ID、审计缺失、预算失控或数据证据指纹不稳定，停止正式实验并先修复。

## 7. 2026-08-11 验证记录

- 新增实验测试与既有审稿循环回归测试共 10 项，全部通过。
- 正式矩阵为 5 个主题 × 4 个组 × 3 次重复，共 60 个候选结果；最坏调用上限为 255 次。
- 真实数据库零 API 冻结成功：5 个主题均获得 25 条图谱证据与 25 条平面检索证据，清单记录 `api_calls=0`。
- “数字经济与制造业转型”完成第二次独立冻结；图谱证据指纹和平面检索证据指纹均与第一次一致。
- 输出清单未发现密钥或平台内网地址。
- 真实模型试点尚未启动：服务器非交互会话缺少 API 密钥和接口地址环境变量。正式 60 候选实验必须等单主题、最多 17 次调用的试点通过后再运行。
