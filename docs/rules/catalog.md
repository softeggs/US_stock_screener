# 看盘规则全景归档与吸收清单（Catalog）

> **维护状态**：v1.1.0 更新（2026-12-23）  
> **关联注册表**：[registry.py](file:///Users/shuangjiaolasi/Code/US_stock_screener/backend/app/watch_rules/registry.py)  
> **协议基类**：[base.py](file:///Users/shuangjiaolasi/Code/US_stock_screener/backend/app/watch_rules/base.py)

---

## 1. 文档定位与安全边界

1. **只作规则全景索引与研究决策档案**：供后续开发与新开 Agent 快速对齐口径，避免重复盘点、重复回测或踩入已验证的无效/前视陷阱。
2. **原有止损方案本轮零变动**：
   - `boll_rsi_resonance` 既有退出模式保持不变：`trailing_3p`（默认：`3%` 硬止损、`6%` 激活、`70%` 利润保留）、`fixed`（`3%` 止损 / `6%` 止盈）、`trailing_1p`（`1.5%` 回撤）。
   - `platform_breakout` 既有止损参考 `box_low * 0.995` 保持不变。
   - [defense_lines.py](file:///Users/shuangjiaolasi/Code/US_stock_screener/backend/app/defense_lines.py)（知行双线白线/黄线算法及配置）本轮未作修改。
3. **三类“仓位”硬隔离与执行红线**：
   - 规则引擎内的 `_TrackedPosition` 与回放交易均为**虚拟/模拟评估状态**；真实汇丰持仓（`positions`）、交易计划（`trade_plans`）与订单解析（`hsbc_orders`）为独立存储。
   - **所有规则仅限本地观察告警、K 线 overlay 与经授权配置的 Ras 提醒，绝不自动向汇丰实盘下单。**
   - 全部新增规则与增强开关均保持 **默认关闭**，确保既有线上行为 100% 向后兼容。
   - 注意：`docs/MODULE_DEVELOPMENT_GUIDE.md` 仍保留“禁止未授权 Ras”的旧表述；实时规则转发以 `WatchRuleConfig.notify_ras` 及 `relay_route` 显式授权配置为准。

---

## 2. 现网规则全景清单（11 条既有 + 1 条本轮新增）

> 说明：下表“默认启停”指代码 `WatchRuleDefinition.default_enabled` 默认值，不代表本地 SQLite `watch_rule_configs` 的当前实时持久状态；`defense_lines` 为例外，配置共用 `notification_settings.defense_lines` 且实时规则循环跳过以防重复通知。

| # | 规则 ID | 名称 | 版本 | 类别 | 默认周期 | 默认启停 / Ras | 关键默认参数 | 输出形式 | 状态标签 |
|---:|---|---|---|---|---|---|---|---|---|
| 1 | `boll_rsi_resonance` | 布林+RSI震荡共振 | `1.1.0` | 多周期入场（仅多） | `1h`（+`1d` 门控） | 关 / `notify_ras=True` | `BOLL(20,2)`、`RSI14` 低 `40` 高 `60`、同步 `1` 柱；前日知行与 `QQQ>MA50` 门控；默认 `trailing_3p`（3%/6%/70%），追踪 `30` 柱、有效 `4` 柱 | 虚拟入场/退出提示、参考线、Ras 告警 | **主选启用**（历史快照启用） |
| 2 | `three_elements` | 入场三要素 | `1.0.0` | 多周期入场（仅多） | `1d` + `1h` | 关 / 关 | 前日日线趋势 + `1h` 支撑回踩、`pivot_span=3`、`min_touches=2`、`rr_target=3`、`preview=False`、有效 `2` 柱 | 观察提示、参考线 | **主选启用**（历史快照启用） |
| 3 | `defense_lines` | 知行双线 | `1.0.0` | 趋势防线 | `1d` | 关（共享配置） | 白线双层 `EMA10`、黄线 `SMA(14,28,57,114)` 组合、最少 `114` 柱；预警阈值 `1.5%`、冷却 `60m`、四类告警全开 | 接近/跌破告警、附图 | **辅助工具**（防线核心） |
| 4 | `platform_breakout` | 平台整理突破 | `1.0.0` | 日线突破（仅多） | `1d` | 关 / 关 | `10` 日箱体 `≤8%`、量比 `≥1.5`、涨幅 `≥1%`；止损参考 `box_low*0.995` | 观察提示、箱体线 | **观察待启**（近 2 年 PF `0.75~0.94`，待趋势门控） |
| 5 | `ma_squeeze_breakout` | 均线粘合突破 | `1.0.0` | 日线突破 | `1d` | 关 / 关 | `MA5/10/20`、连续 `5` 日离散度 `≤2.5%`、量比 `≥1.3`、涨幅 `≥2%` | 观察提示 | **观察待启**（尚无指定回放） |
| 6 | `rsi_midline_pullback` | RSI 中轴回踩 | `1.0.0` | 日线回调 | `1d` | 关 / 关 | `MA60` 上方、`RSI14` 回落 `45–60`、`5` 日内强势阈值 `65` | 观察提示 | **观察待启**（尚无指定回放） |
| 7 | `low_vol_leader` | 低波动趋势龙头 | `1.0.0` | 日线趋势 | `1d` | 关 / 关 | `20` 日动量、`20` 日年化波动率 `≤0.30`、`MA20` 上方 | 观察提示 | **观察待启**（尚无指定回放） |
| 8 | `ma_cross` | 均线交叉预判 | `1.0.0` | 辅助信号 | `1h` | 关 / 关 | `GOLDEN_ONLY`、最低置信 `65`（已闭合 K 线） | 交叉提示 | **辅助工具** |
| 9 | `volume_surge` | 放量异动观察 | `1.0.0` | 辅助异动 | `1h`（可 `15m/1d`） | 关 / 关 | `20` 柱均量、量比 `2`、上行且变动 `≥1%`、有效 `2` 柱 | overlay 箭头、价格线 | **辅助工具** |
| 10 | `custom_condition` | 自定义条件组合 | `1.0.0` | 通用组合 | `1d` | 关 / 关 | `AND`、`1–6` 个白名单条件、有效 `3` 柱（禁 `eval`） | 观察提示 | **辅助工具** |
| 11 | `event_calendar` | 关键日历提醒 | `1.0.0` | 事件提醒 | 无周期依赖 | 关 / 关 | 手工事件列表（默认空）、提前 `3` 自然日（`0–30`） | 日历提醒 | **辅助工具**（非自动同步 FOMC） |
| 12 | `connors_rsi2_guarded` *(本轮升级)* | Connors RSI-2 均值回归 | `1.1.0` | 日线均值回归（仅多） | `1d` | 关 / **`notify_ras=True`** | `close > SMA(200)` + Wilder `RSI(2) < 10.0`（可选 `5.0`）、`parallel_exit_monitor=True`（并行追踪 🟡 `prev_high` / 🟠 `rsi70` / 🟢 `trail5`）、`exit_ras_notify=True`、`require_zhixing_bull=False`、`qqq_gate=False`、不挂紧止损 | `stage='confirmed'`(`entry_long`) / `stage='preview'`(`exit_monitor`)、独立提醒窗口 `ConnorsExitAlertPanel`（默认折叠、有消息展开）、三色 `overlay`、Ras 推送 | **观察待启**（已接 GUI 独立窗口与三档追踪） |

> 另：手动价格预警（`storage.py:alerts`）独立于 `WatchRuleEngine`，支持 `above ≥ / below ≤` 一次触发与手动重置。

---

## 3. 本轮正向吸收明细（全部默认关闭，保持向后兼容）

> 统一基准说明：除特别注明外，以下实验均在只读 DuckDB（`market_warehouse.duckdb`）上完成，双边手续费主口径 **`20bp`**（买卖各 `10bp`），严格无前视、次柱开盘成交。

### 3.1 新增规则：`connors_rsi2_guarded`（日线短线均值回归）
- **来源报告**：
  - 基础修复回测：[connors_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/video_rules_eval/connors_report.md)（[connors_results.json](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/video_rules_eval/connors_results.json)）
  - 吸收与融合实验：[connors_absorb_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/connors_absorb_report.md)（[connors_absorb_results.json](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/connors_absorb_results.json)）
- **核心默认参数**：
  - `sma_trend_period = 200`（范围 `50–250`）
  - `rsi_threshold = 10.0`（范围 `1.0–30.0`，严格抗熊可选 `5.0`，必须用 Wilder RMA `alpha=1/2`）
  - **`exit_mode = "prev_high"`**（主展示参考，可选 `"sma5"` / `"rsi70"` / `"trail5"`）
  - **`parallel_exit_monitor = True`**（v1.1.0：单一规则载体并行追踪三档离场参考——🟡 震荡档 `prev_high` / 🟠 轮动档 `rsi70`（含闭式反推临界价）/ 🟢 趋势档 `trail5`（峰值只升不降）；GUI 独立窗口 `ConnorsExitAlertPanel` 默认折叠、有消息自动展开）
  - **`default_notify_ras = True` & `exit_ras_notify = True`**（Ras 提醒作为开关，本阶段默认开启；仅在买点日或任意退出腿当日首次变为 `triggered` 时允许外发，避免重复轰炸）
  - `require_zhixing_bull = False`（开启时复用 `defense_lines.py` 纯函数）
  - `qqq_gate = False`（默认关；若手动开启则必须 Fail-Closed）
  - **推荐组合层风控（非单票规则内紧止损）**：`max_new_per_day = 1` + 同日按 `RSI(2)` 升序（超卖最极端优先）+ 与 `BOLL+RSI` 固定 **`2+2` 分槽**。
- **关键实证依据（`20bp` 逐日盯市）**：
  - 单票基线验证：`SPY` 全样本 `55` 笔 / 胜率 `72.73%` / PF `1.43` / 净 `+11.07%` / MDD `-8.37%`（近 2 年 `24` 笔胜率 **`75.00%`**，但净收益仅 `+0.51%`）；`QQQ` 近 1 年失灵（`12` 笔胜率 `33.33%` / `-4.07%`）。
  - 并发止血效果（全样本 `2020-07 ~ 2026-12`）：`all25` 裸跑 MDD `-30.58%` / `+130.61%`（Calmar `0.46`）→ 加 `max_new_per_day=1` + `RSI(2)` 升序后 **`-24.46%` / `+144.74%`（Calmar `0.62`，2022 熊市 `-6.7% → -1.6%`）**；叠加知行双线多头 **`-21.80%` / `+134.69%`（PF `1.83`）**；严格 `RSI(2)<5` 在 **2022 熊市逆势收正 `+3.8%`**（`core13 +2.2%`）。`core13` 加日限 1 槽后 MDD 从 `-25.49%` **腰斩至 `-12.27%`**（PF `2.54` / `+221.59%` / Calmar `1.64`）。
  - 与 `BOLL+RSI` 低相关正交融合（近 2 年 `2024-12-16 ~ 2026-12-16`）：信号重合率仅 **`2.4%~3.5%`**、日收益相关性仅 **`0.13~0.20`**。`core13` 上纯 `BOLL+RSI` `+23.23%` / `-7.55%`（Calmar `1.46`）→ 拼盘 `base_cap1_rsi10` 后 **`Shared 4s`: `+76.97%` / `-12.48%`（Calmar `2.66`）**、**`Split 2+2`: `+60.18%` / `-12.06%`（Calmar `2.21`）**；`all25` `Split 2+2` 达 **`+80.16%` / `-15.20%`（Calmar `2.26`）**（对比纯 `BOLL+RSI` `+25.48%` / `-10.84%` / Calmar `1.11`）。
- **明确禁忌（写死防误用）**：
  - **严禁默认开启 `QQQ > MA50`**：显著伤害均值回归期望（`all25` 全样本 `+130.61% → +57.76%`，`core13` 近 2 年 `+67.51% → +6.32%`）。
  - **严禁挂 `-5%` 硬止损**：在 `all25` 全样本上将 `+130.61%`（PF `1.53`）打落至 `+57.37%`（PF `1.20`，近 1 年 `-8.12%`）。
  - **严禁把 `RSI(2) < 10` 当作 `BOLL+RSI` 的买点加权/过滤器**：前日日线 `RSI(2)<10` 时，`BOLL+RSI`（挂 `-3%` 紧止损）严重失灵——`core13` `6` 笔 PF **`0.60`**（`-0.97%`）、`all25` `12` 笔 PF **`0.78`**（`-0.47%`），远差于 `RSI(2)≥30`（`core13` `42` 笔 PF **`2.20`** / `+1.99%`）。

### 3.2 `boll_rsi_resonance` 三个正向可选增强开关（默认全关）
> 基线精确复现（`2024-12-16 ~ 2026-12-16`, `20bp`, 4 槽闭合复利）：`core13` **`67` 笔 / WR `46.27%` / PF `1.94` / 均 `+1.69%` / `+22.94%` / MDD `-5.39%`**；`all25` **`137` 笔 / WR `45.26%` / PF `1.57` / 均 `+1.08%` / `+28.33%` / MDD `-11.84%`**。

| 参数名 | 默认值 | 来源报告 | 实证效果与启用建议 |
|---|---|---|---|
| `exclude_new_low_bar` + `new_low_lookback` | `False` / `20` | [ict_parts_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/ict_parts_report.md) | 剔除信号柱本身创前 `N` 柱新低（接飞刀未止跌）。`all25 N=20` 剔除 `accum_smt` 后 PF **`1.57 → 1.75`**、MDD **`-11.84% → -10.19%`**（`core13`: PF **`1.94 → 2.35`**、4 槽 `+22.94% → +28.69%`），双年同向。 |
| `confirm_break_prev_high` | `False` | [ict_parts_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/ict_parts_report.md) | 次 `1h` 已闭合柱 `close > signal_bar.high` 才确认触发（无前视）。`all25` 保留 `66` 笔（`48.2%`），PF **`1.93`**（无过滤延迟对照 `1.60`）、均 `+1.70%`、MDD **`-7.96%`**（对照 `-9.23%`）；被滤掉 `71` 笔仅 PF **`1.00`** / `+0.01%`，2025/2026 双池一致。代价是频次减半，适合保守模式。 |
| `macd_pos_bear_cross_cooldown_days` | `0`（推荐观察值 `5`，范围 `0–20`） | [macd_absorb_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/macd_absorb_report.md) | 严格基于**早于信号日**的已闭合日线，近 `N` 个交易日出现 `MACD(12,26,9)` 且 **`DIF > 0` 死叉**时禁开多（去掉冗余的 252 日分位阈值）。`cd=5`：`core13` **`+31.39%` / PF `2.23` / MDD `-4.63%`**，`all25` **`+33.87%` / PF `1.72` / MDD `-8.97%`**。`24` 组参数高原中 `core13` 收益升 `21/24`、MDD 窄 `24/24`；剔除 Top 受益股 `AVGO+GOOGL` 仍正增益。因增益偏重 2026 震荡期，先保持 `0` 仅作 shadow 观察。 |

### 3.3 待排期工程零件备忘（非本轮规则代码改动）
- **`nofill` 未成交自动作废状态机**（借鉴 `cantolab/forever-model` `foreverModel.pine:L798-820`）：当回踩挂单尚未成交前价格已先到达目标位，自动标记 `NOFILL` 并撤销/过期提醒，降低 `RuleAlertsPanel` 与 `PendingOrdersCard` 过时噪音。
- **`f_grayOutOB` 失效灰显复盘生命周期**（借鉴 `foreverByHDJ.pine:L583-609, L1076-1086`）：止损或失效的历史标记不硬删，而是降饱和灰显保留复盘，适配 `StockChart.tsx` / `IndicatorCardsPanel.tsx`。
- **`BROKEN_WHITE`（破白线）联动 `platform_breakout` 退出（待单独验证）**：[macd_absorb_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/macd_absorb_report.md) 顺带发现，次日开盘按现有 `defense_lines.py` 破白线强平可明显改善 `platform_breakout`（`core13`: `-4.52% → -0.90%` / MDD `-6.26% → -4.29%`；`all25`: `-4.17% → +0.03%` / MDD `-7.60% → -6.00%`），但对 `all25 BOLL+RSI` 有害（`+28.33% → +24.37%`），需独立专项回测后再决定是否接入。
- **轻量评分标签候选（暂不作硬门槛）**：`rs_smt`（QQQ 破低个股未破，样本仅 `4.4%` 但 `all25 N=10` PF `3.90`）、`1d Bull FVG` 下方 `≤3%` 支撑（覆盖率 `81–85%`）、`1h Bear FVG` 上方空间 `≥3%`（仅 `8.8%` 触发）。

---

## 4. 已验证否决 / 归档清单（严禁重复踩坑）

| 否决项 | 否决原因与实证/源码证据 | 来源 |
|---|---|---|
| **`ICT Forever Model` 整套高频策略** | `20bp` 全样本（`2021-12-20 ~ 2026-12-16`）全面亏损：`A` 代理版 `36` 笔 PF `0.99` / `-0.16%`；`B1` 对齐版（次柱开盘）`5334` 笔 PF `0.89` / **`-77.76%`** / MDD `-79.32%`；`B2` 对齐版（限价 `ob.open`）`4912` 笔 PF `0.80` / **`-86.89%`** / MDD `-87.68%`（原仓 README 作者亦声明不推荐原样实盘）。 | [ict_runner_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/video_rules_eval/ict_runner_report.md) |
| **`cantolab/forever-model` 原仓前视与死代码 Bug** | ① `foreverModel.pine:L1021-1023` 用 `lookahead=barmerge.lookahead_on` 读取配对 HTF `high/low`（直接翻译 Python 会严重偷未来）；② `foreverByHDJ.pine:L1431-1432` 用未闭合现柱 `low > high[2]` 检测 LTF FVG；③ **`foreverByHDJ.pine:L1439` 复制粘贴 Bug**：`fvgManage(g_bearFVGArray, g_bullInvArray)` 误传 `g_bullInvArray`，导致 `g_bearInvArray` 永久为空（`iFVG-` 为死代码）；④ `foreverModel.pine` 的 `TIME FILTER` 仅展示在看板未真阻断逻辑（增强版 `L975` 才真生效）。 | `https://github.com/cantolab/forever-model`（`#19` / `#51` 源码审计） |
| **`accum_smt` 吸筹 SMT 当买点** | 在 `BOLL+RSI` 回调抄底上是接飞刀重灾区：`all25 N=10` PF **`0.47`** / WR `16.67%` / `-1.47%`（2026 年 `5` 笔全亏）；`both_new_low` `7/7` 全亏（`-3.39%`）。改为 2 柱扫低后现象消失，说明本质是“信号柱自身未止跌”而非机构吸筹。 | [ict_parts_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/ict_parts_report.md) |
| **`MACD A`（零轴下穿）** | 相对现有 `defense_lines.py` **99.8%~100% 滞后冗余**：25 股全样本 `548` 次 `A` 当日 `99.8%` 已跌破白线（近 2 年 `192` 次 **`100.0%`**）、`87.6%` 已破黄线；白线领先 `517` 次、`A` 领先仅 `1` 次（近 2 年 `0` 次），中位滞后 `4~5` 日；在 `BOLL+RSI` 上强平触发 `0` 次，`platform_breakout` 上反亏。**既不作入场门控，也不挂 `defense_lines` 并列告警。** | [macd_absorb_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/macd_absorb_report.md) |
| **`MACD C`（顶背离 `p+3`）** | 无条件样本 `5d` 反偏涨（Δ`+0.53%`，`MAE≤-5%` 低 `6.1pp`），叠加进 `core13` 双核后收益降、回撤恶化（`+16.50% / -7.21% → +13.08% / -10.04%`）。彻底放弃进入自动规则，最多保留静态看盘标注。 | [macd_ablation_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/video_rules_eval/macd_ablation_report.md) |
| **`smartmoneyconcepts` 直接接入实盘/回测** | `smc.py` `L74/L78/L89/L100`（`fvg`）使用 `shift(-1)`、`L155/L159`（`swing_highs_lows`）使用 `shift(-(swing_length // 2))`，自带前视偏移；只可参考其装饰器与输出列设计，严禁直接调用其指标值。 | `https://github.com/joshyattridge/smart-money-concepts`（`v0.0.27`, `#51`） |
| **`BOLL+RSI` 上的“阳线实体 ≥50%”与 `1d Bear FVG` 阻力** | ① `bull_body_ge_50` 在 `all25` 上 PF `1.53` 逊于未达 50% 组的 `1.70`；次柱 `> open`（PF `1.42`）亦逊于对照 `1.60`；② 头顶 `3%/6%` 内有 `1d Bear FVG` 反而表现更好（`all25` PF `2.80` vs `1.35` —— 回调场景下是磁吸回补目标而非阻力墙）。*(注：动能突破策略 `platform_breakout` 上阳线实体 ≥50% 反为正向，零件不可跨策略原型照搬。)* | [ict_parts_report.md](file:///Users/shuangjiaolasi/Library/Application%20Support/AGY%20Lab/gemini/agy-lab/brain/5f4bc978-bf88-4bf3-b7c8-210ab455c961/scratch/absorption_study/ict_parts_report.md) |

---

## 5. 数据限制与规则生命周期约定

### 5.1 已知数据与回测局限
- **标的池幸存者偏差**：当前 25 只科技股池（含 `core13`）为当前精选半导体/存储/AI 龙头，存在事后筛选偏差；历史收益不代表未来样本外表现。
- **短历史 / 截断 / 缺柱标的**：`SNDK` 自 `2025-02-13` 起、`ARM` 自 `2023-09-14` 起、`PSTG` 三周期均截断于 `2026-04-16`；`^VIX`/`^TNX` 的 `15m` 仅自 `2026-10-20` 起；`KLAC/ASML/LRCX/NTAP/AVGO` 盘中 `15m` 存在不同程度缺柱。
- **交易日历与 `1h` 脏柱口径**：离线数仓尚未接入 `exchange_calendars` 官方节假日/半日市日历（`15m` 回测人工剔除了 `11` 个 `<26` 柱交易日）；原 `1h` 表含整点锚定与 `09:00` 半小时脏柱，实时规则与跨周期研究需继续严格依赖 `filter_completed_candles` 与 NY RTH 边界检查。
- **复权与成本**：数仓历史价为 split adjusted（不含股息，未逐一核验公司行为连续性）；`20bp` 为近似双边成本，不涵盖大跳空滑点与融券/税费；`rule_replay.py` 现有报告未强制模拟汇丰最低佣金 `$18`。

### 5.2 规则生命周期约定
每条规则与参数变体必须按以下 5 阶段流转，版本语义不可原地覆盖历史事件：

1. **草稿（Draft）**：完成无前视定义、输入周期、缺失值与预热规则、Fail-Closed 门控说明。
2. **回放验证（Backtested）**：在固定标的池、统一 RTH 收盘口径、双成本（`0bp` / `20bp`）与逐日盯市组合模拟下留存报告、JSON 与零前视截断测试证据（如 `#43/#44/#52/#53/#54`）。
3. **观察待启 / Shadow（Observation）**：注册进 `watch_rules` 但保持 `default_enabled=False`，或新增增强开关默认关闭，积累样本外告警与纸面跟踪记录。
4. **主选启用（Active）**：经人工审阅与样本外表现确认后启用；涉及 Ras 外发必须显式配置授权。**任何阶段均不自动连接汇丰实盘下单。**
5. **退役归档（Archived）**：如第 4 节清单所示，保留否决原因与证据链接，避免后续重复研发或误启。
