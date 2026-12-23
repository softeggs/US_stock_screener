# Connors RSI-2 三档退出并行提醒窗口 — 执行计划

> **状态**：已完成（待 Win 端拉取验收） · **规则版本**：`connors_rsi2_guarded v1.1.0`
> **最终确认项**：① 独立窗口默认折叠、有消息自动展开；② 已补齐 `boll_rsi_resonance/ConfigPanel.tsx` 3 组可选增强开关控件；③ Ras 提醒作为独立开关（`default_notify_ras=True`、`exit_ras_notify=True`，本阶段开启，`default_enabled=False`）；④ 已同步 `docs/rules/catalog.md` 至 `1.1.0`。
> **所在分支**：`main`（基线提交 `0114dd4`）
> **关联文档**：[docs/rules/catalog.md](../../rules/catalog.md)｜[backend/app/watch_rules/connors_rsi2_guarded/rule.py](../../../backend/app/watch_rules/connors_rsi2_guarded/rule.py)｜[frontend/src/rules/registry.tsx](../../../frontend/src/rules/registry.tsx)

---

## 一、背景、决策与实证依据

### 1.1 为什么做「1 个买点 + 3 档退出并行提醒」？
- **不要拆成 3 条并行规则**：三种退出模式的买点完全相同（`close > SMA(200)` 且 `Wilder RSI(2) < 10`，可选 `< 5`），拆成 3 条规则会导致同一根日线重复弹 3 次买入提醒、管理冗余。
- **不要默认把真实持仓硬拆成 `1/3 + 1/3 + 1/3`**：本地 DuckDB 纯 25 只科技股（`2020-07 ~ 2026-12`，双边 `20bp`，4 槽 + 日限 1 槽）实证表明，前 `2/3` 仓位第 `3~5` 天卖出后，剩余 `1/3` `trail5` 尾仓会死锁整个槽位 `13.4` 天，导致成交笔数从 `452` 骤降至 `269`、总回报仅 `+108.83%`（Calmar `0.54`），跑输任意单一退出模式。
- **推荐形态**：以 `connors_rsi2_guarded` 为**单一规则载体**，买点只发 `1` 次；GUI 端开辟**单独的提醒窗口**，对每笔处于观察窗口内的信号并行追踪并展示 **3 档不同场景的离场参考线**，由用户结合市场状态三选一（若人工分批止盈，需主动释放已平仓现金）。

### 1.2 三档退出参考的 6 年实证对照（纯 25 科技股，`20bp`）

| 档位 | 规则 | 适用场景 | 胜率 | PF | 均持仓 | 总回报 | 最大回撤 | 2021(震荡) | 2022(熊市) | 2026(轮动) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 🟡 **震荡档** `prev_high` | `close > 前一日高点` → 次日开盘 | 小幅震荡 / 弱市 | `65.5%` | `1.59` | `3.7d` | `+131.89%` | `-24.46%` | `+12.0%` | **`-9.1%`** | `+16.7%` |
| 🟠 **轮动档** `rsi70` | `Wilder RSI(2) > 70` → 次日开盘 | 常规轮动市（折中） | **`67.7%`** | `1.67` | `5.4d` | `+161.64%` | **`-22.20%`** | `+11.4%` | `-10.4%` | `+28.6%` |
| 🟢 **趋势档** `trail5` | `prev_high` 激活后收盘 `< 峰值高点×0.95` → 次日开盘 | 单边强趋势主升浪 | `49.4%` | **`1.84`** | `14.6d` | **`+268.02%`** | `-23.81%` | `+4.4%` | `-20.1%` | **`+47.8%`** |

---

## 二、范围边界与安全红线

1. **既有止损方案零改动**：严禁修改 `boll_rsi_resonance` 的 `trailing_3p` / `fixed` / `trailing_1p`、`platform_breakout` 的 `box_low * 0.995` 以及 `backend/app/defense_lines.py`。
2. **三类仓位硬隔离**：新提醒窗口追踪的是 **虚拟信号观察状态（不读取汇丰真实持仓，不绑定真实均价，不向汇丰下单）**，必须在窗口标题/角标明确标注「仅观察参考 · 虚拟追踪 · 不自动下单」。
3. **默认保持兼容**：`connors_rsi2_guarded` 继续维持 `default_enabled = False`、`default_notify_ras = False`，不改变既有 `watch_rule_events` 历史数据反序列化。
4. **无关文件隔离**：严禁触碰 `backend/data/settings.json` 与无关前端页面。

---

## 三、后端改造设计（`connors_rsi2_guarded` `1.0.0` → `1.1.0`）

### 3.1 参数 Schema（向后兼容扩展）
文件：`backend/app/watch_rules/connors_rsi2_guarded/rule.py`
- `exit_mode`: 扩展为 `Literal['prev_high', 'sma5', 'rsi70', 'trail5']`，默认仍为 `'prev_high'`（用于兼容单值主参考线与既有配置）。
- 新增 `parallel_exit_monitor: bool = True`：开启后，规则在生成买点或回看追踪时并行计算 `prev_high` / `rsi70` / `trail5` 三档状态。
- 新增 `trail_drawdown_pct: float = Field(default=5.0, ge=1.0, le=15.0)`：控制趋势档 `trail5` 的回撤阈值（默认 `5.0%`）。
- 新增 `rsi_exit_threshold: float = Field(default=70.0, ge=50.0, le=95.0)`：控制轮动档 `rsi70` 阈值（默认 `70.0`）。
- 新增 `track_lookback_days: int = Field(default=30, ge=5, le=60)`：虚拟追踪最大回看交易日数（避免无限回溯）。

### 3.2 虚拟追踪状态机（纯函数、严格无前视）
在 `connors_rsi2_guarded/rule.py` 新增轻量只读纯函数 `_trace_virtual_exits(...)`（仅用 `<= last` 已闭合日线）：
1. 在最近 `track_lookback_days` 根日线内定位最近一次满足入场条件（`close > SMA(trend)`、`RSI(2) < rsi_threshold` 及所选门控）的信号日 `sig_i`；虚拟入场参考取 `sig_i + 1` 开盘价 `entry_price`（若 `sig_i == last`，标记状态为 `pending_next_open`）。
2. 从 `sig_i + 1` 逐根推进至 `last`（仅用已闭合柱），**独立更新 3 条腿**：
   - **`prev_high`（震荡档）**：`close > prev_high` 首次发生即记 `triggered`（保留 `trigger_date`、`trigger_close`、`est_pnl_pct`）；未触发则 `ref_price = last.high`（下一交易日需突破价）。
   - **`rsi70`（轮动档）**：`Wilder RSI(2) > rsi_exit_threshold` 首次发生即记 `triggered`；未触发时**闭式反推下一交易日收涨多少才会触及 `rsi_exit_threshold`**（作为 `ref_price` 供前端画线，若不可达则置 `null`）。
   - **`trail5`（趋势档）**：未激活前等待首次 `close > prev_high` → `state = 'activated'`；激活后维护 `peak_high = max(peak_high, bar.high)` 与只升不降的 `trail_stop = peak_high * (1 - trail_drawdown_pct / 100)`；一旦 `close < trail_stop` 记 `triggered`。
3. 超过 `track_lookback_days` 仍未全部结束时标记 `expired`，停止刷屏。

### 3.3 统一输出契约（`details.exit_profiles` + `overlay`）
```json
{
  "signal_type": "entry_long",
  "virtual_entry_date": "2026-05-04",
  "virtual_entry_price": 199.38,
  "bars_held": 3,
  "exit_profiles": {
    "prev_high": {
      "label": "震荡档 · 突破前高",
      "scene": "小幅震荡 / 弱市",
      "status": "watching",
      "ref_price": 200.21,
      "trigger_date": null,
      "est_pnl_pct": null,
      "color": "#facc15"
    },
    "rsi70": {
      "label": "轮动档 · RSI(2)>70",
      "scene": "常规轮动市",
      "status": "watching",
      "ref_price": 204.60,
      "current_rsi2": 45.2,
      "trigger_date": null,
      "est_pnl_pct": null,
      "color": "#f59e0b"
    },
    "trail5": {
      "label": "趋势档 · 回撤5%追踪",
      "scene": "单边强趋势",
      "status": "activated",
      "activated": true,
      "peak_high": 208.25,
      "ref_price": 197.84,
      "trigger_date": null,
      "est_pnl_pct": null,
      "color": "#30d158"
    }
  }
}
```
- **K 线叠加兼容**：`details.overlay.price_lines` 并行写入 3 条不同颜色的虚线（`#facc15` 震荡档、`#f59e0b` 轮动档、`#30d158` 趋势档），直接复用现有 [frontend/src/rules/overlay.ts](../../../frontend/src/rules/overlay.ts#L38-L89) 的 `buildGenericOverlay`，**无需修改 `overlay.ts`**。
- **事件去重与通知控制**：买点仍只发 `1` 条 `stage='confirmed'` 通知；三档离场状态更新作为 `stage='preview'` + `signal_type='exit_monitor'` 或在单独接口/前端面板中拉取展示，**避免每一根收盘 K 线重复向 Ras 推送 3 条消息**。
- **建议新增轻量只读 API（可选，视实时性能决定）**：
  - `GET /api/watch-rules/connors-exit-monitor`：返回自选 + 持仓标的中当前处于 `watching/activated`（或近 5 日 `triggered`）的 `connors_rsi2_guarded` 观察卡列表（复用已缓存日线，不落库、不发通知）；若复用现有 `ruleEvents` 已足够展示，可先免建新端点以保持 KISS。

---

## 四、GUI 独立提醒窗口设计

### 4.1 窗口定位与布局
- **独立组件**：新建 `frontend/src/components/ConnorsExitAlertPanel.tsx`（参照 [RuleAlertsPanel.tsx](../../../frontend/src/components/RuleAlertsPanel.tsx) 的 `.panel` 视觉规范，独立于通用规则触发横幅，避免混杂在 12 条规则事件流里）。
- **挂接位置**：主终端 [frontend/src/App.tsx](../../../frontend/src/App.tsx#L574-L587) `.market` 列内、紧邻 `RuleAlertsPanel` 下方（支持折叠收起，折叠状态存 `localStorage`）。
- **独立子模块卡片**：新建 `frontend/src/rules/connors_rsi2_guarded/{index.ts,HitCard.tsx}` 并注册到 [frontend/src/rules/registry.tsx](../../../frontend/src/rules/registry.tsx#L44-L56)，替换当前的原始 JSON `GenericHit`。

### 4.2 窗口核心交互元素
1. **标题栏**：图标 + `Connors RSI-2 三档离场提醒` + 活跃观察数角标 + `全部 / 仅当前标的` 筛选切换 + 刷新 + 折叠按钮 + 醒目小角标 `虚拟观察 · 不自动下单`。
2. **场景提示条（只读参考）**：可按当前 `market_regime` 给出轻量化高亮建议（如 `RISK_OFF`/震荡优先高亮 🟡 `震荡档`、常态高亮 🟠 `轮动档`、强多头高亮 🟢 `趋势档`），**仅视觉高亮推荐，不自动执行**。
3. **单条观察卡（一票一卡，横排 3 列场景胶囊）**：
   - 顶行：股票代码（点击切股）、虚拟入场日/参考价、已持有交易日数、当前价与浮盈亏、`图上查看` 按钮（一键在 `StockChart` 画出 3 条不同颜色离场参考线）。
   - 三列并列子卡：
     - 🟡 **震荡档 (`prev_high`)**：状态徽章（观察中 / 已触发）+ 参考价/触发价 + 距现价偏离% + 虚拟盈亏%
     - 🟠 **轮动档 (`rsi70`)**：状态徽章 + 当前 `RSI(2)` + 预计触发价（闭式反推）+ 距现价偏离%
     - 🟢 **趋势档 (`trail5`)**：状态徽章（未激活 / 已激活追踪 / 已触发）+ 峰值高点 + 动态追踪线 + 虚拟盈亏%
4. **主题与防窥适配**：
   - 完整适配深色与桌面浅色主题，以及美股/A股 `--rise` / `--fall` 配色；
   - 开启防窥模式（`Alt+P`）时自动将所有绝对价格脱敏为 `•••`（保留状态与百分比或同步模糊）。

---

## 五、分步执行清单（待规则收束后统一启动）

- [x] **步骤 1（后端规则核心）**：升级 `backend/app/watch_rules/connors_rsi2_guarded/rule.py` 至 `1.1.0`，新增 `rsi70` / `trail5` 退出枚举、`rsi70` 闭式反推临界价纯函数与 `trace_virtual_exits` 三腿虚拟追踪状态机；保持旧参数默认向后兼容与 `default_enabled=False`（`default_notify_ras=True`、`exit_ras_notify=True`）。
- [x] **步骤 2（后端测试）**：扩展 `backend/tests/test_watch_rules.py`，覆盖 `rsi70` 闭式反推回代验算、三腿独立触发与峰值只升不降、严格无前视截断、`exit_ras_notify` 开关、`format_watch_rule_event` 三档摘要及 `connors_exit_monitor` 只读接口方法。
- [x] **步骤 3（数据读取通道）**：新增只读 `GET /api/watch-rules/connors-exit-monitor`（不落库、不发通知），并在 `frontend/src/api.ts` 补齐 TypeScript 类型。
- [x] **步骤 4（前端规则卡片 & 缺失控件）**：新增 `frontend/src/rules/connors_rsi2_guarded/{index.ts,HitCard.tsx}` 并注册至 `registry.tsx`；在 `boll_rsi_resonance/ConfigPanel.tsx` 新增「2.5 正向增强过滤开关」区（零触碰第 3 节止损区）。
- [x] **步骤 5（GUI 独立提醒窗口）**：新建 `frontend/src/components/ConnorsExitAlertPanel.tsx` 并接入 `frontend/src/App.tsx`（默认折叠、有消息自动展开、手动折叠防轮询弹开、防窥 `Alt+P` 脱敏、一键 `图上查看` 叠加三色线）。
- [x] **步骤 6（审查与验证）**：pytest `19 passed`、`npm run build` 校验及白名单推送 Gitea（排除 `backend/data/settings.json`）。

---

## 六、待确认 / 收束前开放问题

1. **窗口默认位置与展开状态**：默认挂在主终端 `RuleAlertsPanel` 下方且**默认折叠**（有活跃观察单时显示数量角标）还是**默认展开**？
2. **是否顺带补齐 `boll_rsi_resonance/ConfigPanel.tsx`**：前轮新增的 3 个 `BOLL+RSI` 可选增强开关（`exclude_new_low_bar`、`confirm_break_prev_high`、`macd_pos_bear_cross_cooldown_days`）目前在定制表单中未显式渲染，建议在本轮开发时一并放到“可选增强”区块（零触碰止损区）。
3. **Ras 外发策略**：三档离场状态更新是否**仅在 GUI 独立提醒窗口展示（不外发 Ras）**，只保留买点命中时按用户授权外发？默认建议：**是**（防通知轰炸）。
4. **文档同步**：开发完成后同步更新 [docs/rules/catalog.md](../../rules/catalog.md) 中 `connors_rsi2_guarded` 的版本号（`1.0.0 → 1.1.0`）与三档退出说明。
