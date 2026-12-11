# 共享产业事件库：未完成原型

**本项目尚未完成批准计划，不可用于覆盖结论或投资决策。** 原始观察是元数据（标题、摘要、链接），并非新闻全文；不存在自动生成的新评分。

> **兼容性警告：**安全修订后，事件库必须具有正确的 application_id、版本及完整结构。此前创建的 `tech_event_research.db` 和 `tech_event_trial.db` 没有该身份标记，因此会被拒绝打开；程序不会自动迁移或修改它们。请勿对这两份库执行下方命令，需另行制定并核验保全原数据的迁移方案。运行测试或试用时请通过 `--db` 指定全新的独立路径。报告和复核文件默认不覆盖任何已有路径，并拒绝已知符号链接和 Windows junction；路径预检查不能消除其他进程并发替换父目录的竞态，请仅使用可信目录。

## 已实现

- 独立 SQLite，记录文章、来源观测、共享事件、任意股票关联、逐股评分以及采集运行。相同 URL 或相同来源 ID 去重；相似标题不自动合并。个股关联必须有证据和理由。
- NVDA 旧面板库只读导入；保留旧事件 ID、评分槽位和原评分时间；实际模型身份未知时置空，首次观察时间未知。旧评分带时区才转换到 UTC；无时区时间只保留原值，UTC 时间为空，不能作为前瞻评分时点。导入对象保留旧库范围，非 90 天筛选。
- 发布时间有精确带时区时，`published_date` 使用 UTC 日期；仅日精度则保留来源原日期，并不声称是 UTC 日期。SEC 接收时间无时区时保留原始字符串，仅使用申报日精度。Finnhub 窗口筛选仍按美东日期，存储则按 UTC 日期，因此跨午夜时二者可能相差一天。
- 手动采集 SEC Submissions、Federal Register 的 BIS 元数据及 Finnhub 公司新闻。请求使用非浏览器模拟客户端；SEC 需提供 `SEC_USER_AGENT`，Finnhub 需 `FINNHUB_API_KEY`，两者可从本目录 `.env` 读取。遇限制、TLS 故障或验证停止并记录失败，不尝试绕过。
- Finnhub 先按 7 天窗口、回包至少 220 条再拆至 3 天、1 天；记录触顶或单日疑似截断。前述数量为观测记录或响应数量，不代表去重后的相关事件数。
- `import-manual --input <JSONL>` 可导入经人工核实且允许使用的公开元数据；每行至少提供 `source`、`upstream_id`、`title`、`url`，可提供 `published_date` 和 `time_precision`（`unknown`、`day`、`second`）；秒精度须提供带时区的 `published_at_utc`。默认首次观察时间未知，导入不验证来源许可或事实，需人工核实。
- `export-review` 导出每股最多 20 条现有关联，未分层且未自动补充明显不相关样本；`ingest-scores` 导入用户提供的 JSONL，校验逐股关联、模型、提示词版本、带时区评分时间和数值范围，不调用模型或生成评分。
- JSON/HTML 原型报告展示来源观测数量、已关联事件、日期及运行记录；因逐股逐日基线校验尚未完成，独有和重合统计为 `null`，不把缺失数据当作零。

## 实际运行及文件

- `data/tech_event_research.db`：旧 NVDA 数据；不含以下实采结果。
- `data/tech_event_trial.db`：2026-09-11 至 2026-12-09 实采。Federal Register BIS 20 条；SEC NVDA 26、SNDK 48、INTC 6 条。Finnhub NVDA 第一个窗口有 1,020 条来源观测，后续窗口 TLS EOF 失败并停止；其它股票及日期未采集。这些是元数据，不是已验证的相关事件。观察可能被供应商限制或截断，详情见运行记录。
- `outputs/event_coverage/trial.json`、`trial.html`：实采库原型报告；`legacy.json`：旧库导入原型报告；`nvda_review.jsonl`：旧事件—股票配对的未复核样本。

## 操作（仓库根目录）

```powershell
$python = '.\nvda_sentiment_lab\.venv\Scripts\python.exe'
$db = '.\nvda_sentiment_lab\data\tech_event_v1_new.db' # 必须是新的未使用路径
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db --help
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db init
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db import-legacy --source .\nvda_sentiment_lab\data\panel_research.db
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db collect --source sec --symbol NVDA --cik 1045810 --start 2026-09-11 --end 2026-12-09 --mode backfill
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db collect --source federal_register --start 2026-09-11 --end 2026-12-09 --mode backfill
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db collect --source finnhub --symbol NVDA --start 2026-09-11 --end 2026-12-09 --mode backfill
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db export-review --symbol NVDA --output .\nvda_sentiment_lab\outputs\event_coverage\review.jsonl
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db ingest-scores --input .\nvda_sentiment_lab\data\my_scores.jsonl
& $python -m nvda_sentiment_lab.src.run_event_coverage --db $db report --output .\nvda_sentiment_lab\outputs\event_coverage\report.html
```

原默认库 `data/tech_event_research.db` 为无标记的旧原型，不能使用；请像上例一样指定新的数据库路径。以上 Finnhub 命令为接口说明，不代表应在本次 TLS 阻断后重试。避免将旧库或其他现有数据库作为目标；程序会拒绝无关数据库。评分 JSONL 字段为 `event_id`、`symbol`、`model_id`、`prompt_version`、`scored_at_utc`、`sentiment`、`novelty`、`category`、`impact_horizon`、`rationale`；前五项和理由必须非空，数值允许 null。

## 仍未完成

没有公司 IR、TrendForce、Micron、TSMC、云厂商采集器和覆盖试验；没有验证其接口授权及可用性。没有自动事件抽取、跨源事件人工核对、主题词表校验、复核样本分层、人工复核结果导入、完整逐股来源对比、首发领先、保留阈值评估、前瞻试采、三股专题分析或两库合并。CLI 的全部功能不等于完整计划交付。实际评分和其身份必须由使用者真实提供；历史模型槽位不证明实际模型。
