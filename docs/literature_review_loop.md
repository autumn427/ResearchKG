# 证据约束式综述生成—审稿闭环

`review-opinion-loop` 在一次冻结的知识图谱证据集上执行“生成—机器校验—独立审稿—反馈修订”循环。默认最多运行 5 轮；任一轮达到内部发表质量阈值即提前停止，否则返回 5 轮有效候选中得分最高的一轮。

## 运行逻辑

1. 根据查询词或种子论文执行一次图谱游走，冻结论文、观点、摘要、直接引用路径和检索线索。
2. 生成 Agent 只能使用冻结证据，所有事实性内容必须标注 `[P数字]`。
3. 机器校验检查 JSON 结构、证据编号白名单、逐段引文和证据覆盖率；失败稿不得进入正式评分。
4. 审稿人 Agent 按 100 分量表独立评分并输出硬性问题、主要/次要问题和修订指令。
5. 未过线时，下一轮生成 Agent 接收上一轮完整稿和审稿意见，但不得采纳与证据目录冲突的建议。
6. 总分达到阈值、审稿决定为 `publish` 且无硬性问题时提前停止。若 5 轮均未过线，按总分、证据覆盖率、轮次顺序选择最佳有效稿。

内部评分不等同于真实期刊审稿或录用结论，最终 Markdown 会保留这一边界说明。

## 评分量表

| 维度 | 满分 |
|---|---:|
| 证据忠实度 | 30 |
| 综合完整性 | 25 |
| 学术严谨性 | 20 |
| 结构与可读性 | 15 |
| 引文可追溯性 | 10 |

证据外事实、错误引文、把检索相关性写成引用或思想传承、伪造因果、关键章节缺失均属于硬性问题。存在硬性问题时总分最高被限制为 59，不能过线。

## API 配置

密钥只通过环境变量注入，不写入源码、命令历史、配置文件或审计产物。模型与接口地址必须来自同一个服务商和同一套餐；不同服务的密钥不能混用。

PowerShell 示例：

```powershell
$env:RESEARCHKG_LLM_API_KEY = Read-Host "请输入 API Key"
$env:RESEARCHKG_LLM_BASE_URL = "<套餐页面提供的兼容接口根地址>"
$env:RESEARCHKG_LLM_MODEL = "<模型 ID>"

$env:PYTHONPATH = (Resolve-Path .\src).Path
python -m cli review-opinion-loop `
  --db data\processed\zszwx\entity_graph_v02\graph.db `
  --query "数字经济" --depth 2 --branching 4 --max-nodes 25 --claim-limit 3 `
  --semantic-model C:\models\Erlangshen-Roberta-110M-NLI `
  --rounds 5 --publication-threshold 85 `
  --llm-base-url $env:RESEARCHKG_LLM_BASE_URL `
  --llm-model $env:RESEARCHKG_LLM_MODEL `
  --llm-api-mode chat_completions --llm-reasoning-effort max `
  --llm-json-mode response_format `
  --llm-api-key-env RESEARCHKG_LLM_API_KEY `
  --llm-timeout-seconds 600 --llm-max-tokens 16000 `
  --format markdown `
  --output outputs\opinion_review_digital_economy_loop.md
```

若兼容网关不支持 `response_format`，改用 `--llm-json-mode prompt_only`。最终正文写入 `.md`；同目录自动生成 `.audit.json`，其中包含每轮候选、机器审计、分项评分、审稿意见、选择原因和实际模型名。

## 当前常见接口族

- 天翼云星辰 TokenHub 编程 Token Plan：控制台提供专属 APP Key 与兼容接口；公开文档示例根地址为 `https://ai.ctaigw.cn/coding/v1`，应以套餐页实际显示为准。
- Kimi Code：OpenAI 兼容根地址为 `https://api.kimi.com/coding/v1`；官方当前将 `k3` 定义为最强旗舰模型并支持 `max` 思考强度。Kimi Code 与 Moonshot 开放平台属于不同凭证体系。

首次运行前应调用服务商的模型列表或最小测试请求确认凭证、接口与模型 ID 匹配。若网络在 TLS 或路由阶段失败，只能判定“凭证未验证”，不能判定密钥无效。
