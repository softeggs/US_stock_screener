# 美股看盘 · 汇丰香港双工作区（形态 A）

左侧使用本地终端查看自选、盘口、指标和预警；右侧在独立浏览器窗口打开汇丰香港官网，由用户手动核对并提交交易。终端不会访问网银页面内容，不保存网银凭证，也不会自动保活或下单。

## Windows 桌面 GUI

首次使用先按下方“Windows 一键启动”准备 Python 3.12、Node.js、后端虚拟环境及前端依赖，然后在项目根目录执行：

```powershell
cd desktop
npm install
node node_modules/electron/install.js
```

之后双击项目根目录的 `启动看盘GUI.cmd`。看盘内容显示在独立桌面窗口；点击汇丰入口会在系统默认浏览器打开，汇丰扩展仍在外部浏览器中使用。GUI 会复用已运行的本机服务，缺少服务时自动启动。关闭窗口会隐藏到系统托盘；双击托盘图标重新打开，右键选择“退出”结束 GUI，并停止它自行启动的服务。已有独立服务由原启动方式管理。

此版本依赖本机项目目录、Python 虚拟环境和前端依赖，尚不是独立安装包；既有网页入口继续可用。

## 在手机上接收价格预警

美股看盘支持将真实价格预警发送到 [Ras 通知平台开发入口](https://42.194.144.122)。配置完成后，后端运行期间可独立监测已配置的预警。通知包含触发条件、触发价、偏离阈值、北京时间及行情来源，行情可用时也包括日涨跌、日内区间和成交量。通知把截至触发时已收盘的 5 分钟、15 分钟和 1 小时 K 线合成一张 PNG，标出预警线、触发价、MA5 和 MA20。15 分钟和 1 小时图还包含布林带 BOLL(20,2) 与 RSI(14)。部分周期缺失时仍发送其余图表，全部缺失时发送文字。模拟行情只在本机演示，不会外发。

1. 在 [Ras 管理台](https://42.194.144.122/admin) 配对接收设备，建立通知组，然后为美股看盘单独注册发件应用并授予该组权限。
2. 在项目根目录的 Windows PowerShell 安装依赖并运行配置向导。将占位的组编号换成管理台显示的实际值。默认发给整组，可追加一个或多个 --device <设备编号> 只发送到指定设备。

   ```powershell
   & ./backend/.venv/Scripts/python.exe -m pip install -r backend/requirements.txt
   & ./backend/.venv/Scripts/python.exe backend/configure_ras_relay.py --group '<通知组编号>'
   ```

3. 配置向导默认使用固定 IP 的 HTTPS 开发入口。需要切回域名时，可在配置命令中加 --origin https://notify.lasi.club。按提示隐藏输入该发件 App 的凭据。它保存在当前设备的系统凭据库。本地 backend/data/ras-relay.json 仅保存通知组及可选的设备编号。重启看盘后端，打开「设置」查看转发状态和本地队列计数。
4. 测试时在真实行情模式创建一条容易达到的价格预警，检查设置中的「中转已接收」，并在已配对设备上打开相应通知。测试完成后可删除这条预警。组内至少要有一个有效设备。

相同的一次预警触发使用固定请求编号。网络中断时，后端自动使用原始正文和图表重试；重置预警后再次触发会生成新编号。队列保存在本机数据库，应用关闭时暂停处理，恢复运行后继续。要关闭远程发送，可移走本地目标配置文件并重启后端。自动运维环境也可以通过 RAS_NOTIFY_APP_TOKEN 环境变量提供发件凭据。

## Windows 一键启动

安装 **Python 3.12**（建议含 `py` 启动器）、**Node.js 20/22 LTS**（含 npm）及现代浏览器。在项目根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

脚本创建 `backend/.venv`、安装依赖、启动两个本地服务（Uvicorn `127.0.0.1:8000`、Vite `127.0.0.1:5173`），探活后打开 `http://localhost:5173`。关闭两个服务窗口即可停止。若启动失败，先检查端口是否被占用；不要把服务端口暴露到局域网或公网。

## macOS 本机启动

安装 **Python 3.12** 和 **Node.js 20/22 LTS**（含 npm），在项目根目录启动 Electron。脚本准备本机依赖，桌面端启动或复用所需的回环服务。使用 `--prepare` 可以只准备依赖。

```sh
./start-macos.sh
```

首次配置通知时，从项目根目录运行 `backend/.venv/bin/python backend/configure_ras_relay.py --group <通知组编号>`，按提示将发件凭据保存到系统钥匙串。重启本地后端以加载配置。使用「通知确认」选择接收设备、填写问题并发送。选中一条确认记录后，GUI 会主动查询回复。收到回复后可以从这条记录发起下一轮。

如果首次发送没有得到结果，在确认记录里选择「重试原通知」会复用原始请求。需要支持反馈协议的 Ras Notify 服务才能发起确认。

### 价格预警回复

创建价格预警时勾选「触发后询问是否查看持仓或挂单」。真实价格触发后，Ras 网页通知详情会提供「查看持仓信息」和「查看挂单信息」。第一份有效回复结束本轮，发件端定期查询回复，随后只向作答设备回传触发标的的本机记录。

持仓回传显示总股数、可用股数、平均成本和记录更新时间。挂单回传显示本机最近同步的待成交记录及同步时间，最多列出最近 12 笔。这些明细放在图片附件里，可打开通知详情查看。锁屏显示通用摘要。回复窗口为触发后的 24 小时，设置页可查看反馈等待、回传和失败计数。

## Edge 汇丰持仓扩展（macOS / Windows）

1. 在本机启动看盘服务。macOS 按上节启动桌面 GUI，Windows 运行 `start.ps1`。
2. Edge 打开 `edge://extensions`，启用开发人员模式，选择“加载解压缩的扩展”并加载 `edge-extension` 文件夹。
3. 用户本人手动登录汇丰投资平台，在扩展弹窗启用后台检查。扩展使用专用后台页面检查持仓和订单；核对预览后分别确认同步。
4. 当前扩展无法证明页面完整包含所有分页仓位，故同步只更新识别到的仓位，不删除本地未显示的仓位。MCP 只读工具 `screener_get_hsbc_connection_status` 查询连接状态；3 分钟无更新后为未知。

扩展只读取页面 DOM，不读取 Cookie/密码，不自动登录、不处理验证码、不执行交易。详细权限与状态定义见 [edge-extension/README.md](edge-extension/README.md)。启用扩展前请停用旧 Tampermonkey 用户脚本，避免重复同步。

## 汇丰交易状况订单统计

1. 更新/重新加载 Edge 扩展后，在 Edge 打开汇丰「交易状况」页面，选择所需日期范围与市场/筛选条件。
2. 打开扩展弹窗，点击「检查当前页订单」，核对预览与当前页数量，再点击「确认同步本页订单」。重复检查会按汇丰交易编号更新，不会重复计数。
3. 若页面存在分页，由用户手动切换到下一页并再次检查、确认；订单面板按「已成交 / 待成交 / 已失效」分类，可按股票/方向查看，并展示按股票及买卖方向汇总的委托金额、成交金额和剩余股数。
4. 汇丰部分成交/取消等订单的成交与余下数量若未显示，需要在汇丰页面手动展开该行数量详情后再检查。未知状态或字段不完整时整批拒绝同步。
5. 此同步仅读取已登录页面当前可见 DOM，经用户确认后写入本机；不自动翻页、登录、点击订单或操作交易。汇总只覆盖已经手动同步过的当前可见页，不代表自动全历史/全分页。
6. 汇总金额按采集到的委托价格乘以对应数量计算，并非实际成交价或含费用的结算金额；市价订单缺少价格时无法计算金额。止蚀限价订单的详情匹配方式见扩展说明。

## 行情和代理

1. 在「设置」中按 Clash 的实际 HTTP / Mixed 端口选择 `Clash 7890`、`Clash Verge 7897`，或输入实际 `http://127.0.0.1:端口`。本机使用 Clash 无需开启允许局域网连接。不需要代理时选「直连」。
2. 点击「测试连通性」查看到 Yahoo Finance 的延迟或错误；测试使用当前输入，点击保存才改变行情配置。
3. `自动`默认用 Yahoo；可在 [Finnhub](https://finnhub.io/) 免费注册并从 Dashboard 获取 API Key，填入设置后，「自动」和「Finnhub」优先取 Finnhub 现价，Yahoo 补充盘口和历史 K 线。配额、权限和行情延迟以上游为准。
4. 上游不可用时显示 `Mock 模拟`；显式选择「模拟演示」可离线体验所有功能。实时源未提供的字段会显示 `—`，不会用模拟值填充实时盘口。报价与 K 线分开标注来源；行情可能延迟或停留在上一交易时段，关注时间戳并以券商为准。

自选、预警、交易计划保存在 `backend/data/screener.db`；配置和 Finnhub Key 明文存于本机 `backend/data/settings.json`，不要分享这些文件。页面连接后才监测预警：自动回退时模拟报价不触发真实预警，显式 Mock 模式可以触发演示预警。点击「启用提示音」授权浏览器播放声音。

## 左右分屏操作

- 左边选择股票、切换 K 线周期并勾选指标；十字光标显示对应 OHLCV 和指标值。预警触发后可重置或删除；重置后若条件仍满足，下一轮可再次触发。
- 点击「右半屏打开汇丰网银」打开官方页面。浏览器若拦截窗口或忽略定位，允许本站弹窗，或用官网链接及 `Win + ←` / `Win + →` 将两窗口贴靠。核对官网域名后自行登录。
- 可开启 10 分钟循环提醒，归零后回网银手动确认会话。提醒不代表网银会话仍有效，浏览器后台限速或休眠可能延后提示。
- 计算器按预算向下取整股数，预算不足一股不生成计划；佣金单列，止损和盈亏比仅是参考估算。复制代码、限价、股数或备忘，在网银核对报价、股数、费用和风险后**手动**提交。保存交易计划不会提交委托。

## 验证与手动运行

```powershell
# 项目根目录
cd backend
.\.venv\Scripts\python.exe -m pytest -v
# 若系统临时目录不可写，加 --basetemp=.pytest_cache/work
# 单独启动后端：.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
cd ..\frontend
npm install
npm run build
# 单独启动前端：npm run dev
```

后端测试使用隔离 SQLite/设置文件、冻结模拟时钟及模拟上游响应，不需要代理或真实 Key。Vite 构建包含 `tsc --noEmit`。

## MCP AI 看盘协同

看盘工具运行时内置了 MCP 服务，支持 AI 同步读取用户当前页面正在查看的股票、周期、已选指标，以及未选择的其他周期 K 线与金叉/死叉预测，方便新手实时问答讲解：

- **Streamable HTTP 端点**：`http://127.0.0.1:8000/mcp`（随 `start.ps1` 自动启动）
- **Stdio 本地桥接**（推荐用于 Antigravity / Claude Desktop / Cursor）：

```json
{
  "mcpServers": {
    "us-stock-screener": {
      "command": "E:\\code\\US_stock_screener\\backend\\.venv\\Scripts\\python.exe",
      "args": ["-m", "app.mcp_stdio"],
      "env": {
        "PYTHONPATH": "E:\\code\\US_stock_screener\\backend",
        "SCREENER_API_BASE": "http://127.0.0.1:8000"
      }
    }
  }
}
```

HTTP 与 Stdio 提供同一组 20 个只读工具：

| 用途 | 工具 |
| --- | --- |
| 视口与行情 | `screener_get_active_view`、`screener_get_full_analysis`、`screener_get_candles_and_indicators`、`screener_get_cross_prediction`、`screener_list_watchlist_overview` |
| 汇丰本机记录 | `screener_get_hsbc_connection_status`、`screener_get_positions`、`screener_get_orders`、`screener_get_realized_profit` |
| 防线与看盘规则 | `screener_get_defense_lines`、`screener_scan_defense_lines`、`screener_list_watch_rules`、`screener_scan_watch_rules` |
| 通知历史 | `screener_get_notifications_history` |
| 量化研究与模拟 | `screener_get_market_regime`、`screener_list_models`、`screener_get_backtest_runs`、`screener_get_backtest_detail`、`screener_get_sim_portfolio`、`screener_get_sim_signals` |

## 整体架构与模块地图

| 位置 | 职责 |
| --- | --- |
| `US_stock_screener`（`main`） | 看盘产品主线：行情、规则、通知、模拟结果展示及汇丰本机记录。 |
| `US_stock_screener-model`（`feature/trading-model`） | 模型研究工作树：数仓同步、因果特征、训练、回测、模拟账本和版本清单。 |
| `~/.us_stock_screener/registry/` | 两树共享的本地量化运行态：数仓、权重、清单镜像、模拟账本；不同于产品的 `backend/data/`。 |

| 主线目录 | 职责 |
| --- | --- |
| [backend/app/](backend/app/) | FastAPI、行情、SQLite、WebSocket、通知与 MCP；`watch_rules/` 存放规则实现。 |
| [frontend/src/](frontend/src/) | React 看盘界面；`rules/` 存放各规则的配置和命中组件。 |
| [desktop/](desktop/) | Electron 桌面外壳，使用同一套界面和本机服务。 |
| [edge-extension/](edge-extension/) | 汇丰独立浏览器扩展；经人工确认后同步本机记录，不执行交易。 |

新增模块或规则前，先阅读[模块开发规范](docs/MODULE_DEVELOPMENT_GUIDE.md)。

## 看盘规则扩展（按规则独立文件夹管理）

在 GUI「规则」页选择规则、设置标的范围和参数、保存或试扫。显式试扫不写入触发历史，规则关闭时也能试扫。启用后的扩展规则在看盘连接期间扫描，新的命中可显示页内横幅并写入本机事件历史。「全部」是自选与持仓的并集，不是扫全市场。

| 规则 | 初始状态与用途 | 后端 | GUI |
| --- | --- | --- | --- |
| `three_elements` 入场三要素 | 默认关闭。用上一交易日及更早的已完成日线判断上涨趋势，在已完成的 1 小时线上找支撑和一次收盘确认。默认 A2（至少两个已确认的支撑结构点，**不是**二次确认）、3R 参考、预提醒关闭。 | [three_elements/](backend/app/watch_rules/three_elements/) | [three_elements/](frontend/src/rules/three_elements/) |
| `defense_lines` 知行双线 | 沿用通知页既有配置，修改启停会影响原有监控。旧 Ras 自动告警独立运行，不由扩展扫描循环重复发送。 | [defense_lines/](backend/app/watch_rules/defense_lines/) | [defense_lines/](frontend/src/rules/defense_lines/) |
| `ma_cross` 均线交叉预判 | 默认关闭。用已收盘 K 线生成可选交叉提示，不改变看盘指标卡。 | [ma_cross/](backend/app/watch_rules/ma_cross/) | [ma_cross/](frontend/src/rules/ma_cross/) |
| `custom_condition` 自定义条件组合 | 默认关闭。白名单字段 + 固定运算符（AND/OR，1～6 条），零 `eval`。 | [custom_condition/](backend/app/watch_rules/custom_condition/) | [custom_condition/](frontend/src/rules/custom_condition/) |
| `volume_surge` 放量异动观察 | 默认关闭。检测已闭合柱成交量较前 N 根均量放大并支持涨跌方向过滤。 | [volume_surge/](backend/app/watch_rules/volume_surge/) | [volume_surge/](frontend/src/rules/volume_surge/) |
| `event_calendar` 关键日历提醒 | 默认关闭。内置财报 / FOMC / CPI / 除息 / 自定义标签，离线可用。 | [event_calendar/](backend/app/watch_rules/event_calendar/) | [event_calendar/](frontend/src/rules/event_calendar/) |
| `platform_breakout` 平台整理突破 | 默认关闭（实验观察）。日线窄幅横盘箱体放量突破上沿。 | [platform_breakout/](backend/app/watch_rules/platform_breakout/) | [platform_breakout/](frontend/src/rules/platform_breakout/) |
| `ma_squeeze_breakout` 均线粘合突破 | 默认关闭（实验观察）。MA5/10/20 连续粘合收敛后放量阳线突破。 | [ma_squeeze_breakout/](backend/app/watch_rules/ma_squeeze_breakout/) | [ma_squeeze_breakout/](frontend/src/rules/ma_squeeze_breakout/) |
| `rsi_midline_pullback` RSI 中轴回踩 | 默认关闭（实验观察）。MA60 上方强趋势中 RSI 回落至中轴企稳。 | [rsi_midline_pullback/](backend/app/watch_rules/rsi_midline_pullback/) | [rsi_midline_pullback/](frontend/src/rules/rsi_midline_pullback/) |
| `low_vol_leader` 低波动趋势龙头 | 默认关闭（实验观察）。正动量 + 低年化波动 + 站上 MA20。 | [low_vol_leader/](backend/app/watch_rules/low_vol_leader/) | [low_vol_leader/](frontend/src/rules/low_vol_leader/) |
| `boll_rsi_resonance` 布林+RSI震荡共振 | 默认关闭（实验观察，默认方案 B v1.1.0，默认勾选 Ras 推送但需启用规则后才发送）。前一日日线知行多头 + 大盘 `QQQ>MA50` 双门控，在 `1h` BOLL 下轨与 RSI(14) 上穿 40 共振抄底，配三参数 `3%/6%/70%` 追踪出场；GUI 内置一键预设切换双向/日线逃顶及三种出场模式。 | [boll_rsi_resonance/](backend/app/watch_rules/boll_rsi_resonance/) | [boll_rsi_resonance/](frontend/src/rules/boll_rsi_resonance/) |

除 `规则` 页外，顶栏新增 `扫描` 副页（[ScannerPage.tsx](frontend/src/components/ScannerPage.tsx)）支持多规则批量试扫与共振排序，支持一键跳回看盘页在 K 线图叠加支撑带、突破位与参考止损/目标线（仅参考，非成交价）。实时规则命中支持 **全局报警横幅（含一键「图上查看」叠加）、提示音、导航栏「规则」未读角标**，并支持逐规则勾选 **同步推送 Ras 手机通知**（仅在启用规则、使用真实行情且已配置 Ras 通道时发送；试扫与模拟行情绝不推送）。按下 `⌘K` / `Ctrl+K` 可唤出全局快捷指令面板。

入场三要素是本地**实验观察**提示。确认收盘价、止损和目标仅作读图参考，不代表实际成交或预期收益。新扩展不接入 Ras、不下单，也不改变既有模型。

## 常用测试与构建命令

先按本机启动章节准备依赖。主线后端、前端命令从主线根目录执行；模型命令从同级模型工作树根目录执行。

**macOS / Linux**

```sh
(cd backend && ./.venv/bin/python -m pytest -v)
(cd frontend && npm run build)

# 在项目根目录运行（单仓整合后无需切换模型工作树）
./backend/.venv/bin/python -m pytest -v trading_model_lab/tests
```

**Windows PowerShell**

```powershell
Push-Location backend
& .\.venv\Scripts\python.exe -m pytest -v
Pop-Location
npm --prefix frontend run build

# 在项目根目录运行（单仓整合后无需切换模型工作树）
& .\backend\.venv\Scripts\python.exe -m pytest -v trading_model_lab/tests
```

前端构建先运行 `tsc --noEmit`，再执行 Vite 打包；构建通过不替代 GUI 交互验收。

## 量化模型实验室（`trading_model_lab`）

历史行情数仓、特征训练、回测、仿真账本与模型清单规范已并入本仓库，详见 [docs/TRADING_MODEL_LAB.md](docs/TRADING_MODEL_LAB.md)。日常 GUI 运行默认使用仓库内 `trading_model_lab` 与 `~/.us_stock_screener/registry/` 中的冻结模型产物；如需在实验阶段临时切换外部模型目录，可设置环境变量 `QUANT_MODEL_WORKTREE`。
