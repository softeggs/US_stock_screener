# NVDA 舆情研究实验室

从 SQLite 快照研究 NVDA 舆情、超额收益和波动率的关系。独立于主应用，不接入交易系统、不自动下单，不把历史文本回放当作实盘预测。

## 运行分析

在仓库根目录以 PowerShell 执行，要求 Python 3.12：

```powershell
py -3.12 -m venv nvda_sentiment_lab/.venv
.\nvda_sentiment_lab\.venv\Scripts\python.exe -m pip install -r nvda_sentiment_lab/requirements.txt
.\nvda_sentiment_lab\.venv\Scripts\python.exe -m nvda_sentiment_lab.src.run_analysis
New-Item -ItemType Directory -Force .pytest_cache | Out-Null
.\nvda_sentiment_lab\.venv\Scripts\python.exe -m pytest -v nvda_sentiment_lab/tests/test_pipeline.py --basetemp=.pytest_cache/tmp
```

分析读取 `data/nvda_research.db` 的 `prices`、`event_clusters`、`llm_scores`；存在 `raw_news` 时还核验全部簇成员时间。默认从 `data/shards/calibration_50.jsonl` 找校准 ID（也兼容 `data/calibration_50.jsonl`），通过 `--db`、`--calibration`、`--outputs` 可指定其他位置。没有评分时，报告明确标记证据不足，不用模拟数据替代真实数据。输出为 `outputs/metrics_summary.json` 和 `outputs/nvda_sentiment_report.html`。浏览器直接打开 HTML 即可；离线时仍可看表格与诊断，交互图需加载 Plotly CDN。

默认 `--availability event` 在历史新闻簇可用时间回放当前评分。要严格按评分何时存在再生成信号，请使用 `--availability scored`，建议用 `--outputs nvda_sentiment_lab/outputs/strict` 保留两份结果。严格模式要求簇中现有评分具备可解析时间，取最晚评分和最后成员发布时点。若所有评分在价格窗口后才写入，报告无评分信号是正确结果，而非运行失败。

## 时间对齐与校准

- 日线按 NVDA 实际交易日期排序；盘前与上一交易日后顺延的事件可预测当日跳空，盘中事件最早在次交易日的盘前口径出现。收盘口径包含当日盘中事件，但仅预测下一日及以后；据契约，美东时段按 09:30—16:00 常规边界处理，历史提前收盘日若要作实时仿真，应增补实际交易所收盘时刻。
- 全量等权与过滤加权并行；任一模型标为复盘即从后者排除。权重为 `novelty × log1p(buzz_count) × tier_weight`（SEC 1.25，其他来源 1.0）；交易日半衰期 1/3/5，冲击扣除截至当日的 EMA20；声量用截至当日的 20 日滚动标准化，分歧用有效事件情绪的横截面标准差。
- 一致性表使用全校准集的两两重叠评分，**仅供诊断**。聚合时，校准只用当前簇之前可用的重叠样本，至少五条且标准差可靠才做尺度校准；差异很小时保留原均值，低方差样本仅平移均值。模型映射到共同参考尺度后再平均，而非对全样本做标准化。

## 统计与回测口径

| 环节 | 口径 |
| --- | --- |
| 超额收益 | NVDA、SMH、QQQ 复权对数收益；Beta 含截距，连续 60 个交易日、只用截至 T−1。全样本 OLS 不参与信号。跳空使用原始 Open／前收盘；Parkinson 为日内高低价估计的日标准差。 |
| 领先滞后 | CCF 比较 `corr(信号_t, 目标_{t+k})`，收盘信号的 k=0 仅是描述。双向 Granger 用最长连续有效区段；p 值不能推论经济因果。 |
| 事件研究 | 类别或相对过往分布的正／负十分位极端冲击，类别内同日只计一次。仅完整窗计算逐期平均 CAR，区块 Bootstrap 给逐期 95% 区间；相邻区块可能仍相关，区间是探索性结果。 |
| 局部投影 | 未来 1—10 日累计 AR，控制当日／滞后 AR 和声量；Newey–West HAC 覆盖标签重叠周期。 |
| 样本外 | Ridge 和浅层 LightGBM，按交易日扩展、每 5 个交易日重拟合，只使用拟合时已到期的收益标签。目标为未来 1/3/5/10 日累计 AR，而交易收益用实际 NVDA：T+1 开盘入场、T+h 收盘退出，按固定 $10,000 本金对不重叠交易累加损益，每笔双边扣 $36（36 bps），不计滑点、融资、借券、印花税或冲击成本。 |
| 波动率 | 未来 1/5 日的平均 Parkinson 和平均绝对收益，先控制当日同类指标，再检验声量和分歧；HAC 联合 p 值与样本内增量 R²，不是 GARCH 拟合。 |

主要分析默认使用 3 日半衰期。对两种事件口径的双向 Granger、局部投影与波动率检验进行 Holm 校正；事件研究与 CCF 作探索性描述。缺数据、常量列、不可识别回归、少量区块等情况保留为 JSON `null`，不是零相关或零效果。

> [!IMPORTANT]
> 单标的短样本、全窗口优选簇、模型事后知识、新闻复盘、重叠收益和无真实成交记录都限制归因与可交易性结论。两种口径差异同时改变样本和权重，不能单独归因于过滤。正的样本外分数或费用后模拟收益需要按独立期间、同时间技术面基线和真实点时评分复验。
