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

安装 **Python 3.12** 和 **Node.js 20/22 LTS**（含 npm），在项目根目录执行：

```bash
chmod +x ./start-macos.sh  # 首次需要执行一次
./start-macos.sh
```

脚本会创建 `backend/.venv`、安装 Python 依赖和前端锁定依赖，启动 Uvicorn (`127.0.0.1:8000`) 与 Vite (`127.0.0.1:5173`)，健康检查通过后打开浏览器。按 `Ctrl+C` 停止本次启动的服务。无图形界面时可使用 `./start-macos.sh --no-open`。服务只监听本机回环地址。

## Edge 汇丰持仓扩展（macOS / Windows）

1. 在本机启动看盘服务：macOS 运行 `./start-macos.sh`，Windows 运行 `start.ps1`。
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

提供 6 个只读工具：`screener_get_active_view`、`screener_get_full_analysis`、`screener_get_candles_and_indicators`、`screener_get_cross_prediction`、`screener_list_watchlist_overview`、`screener_get_hsbc_connection_status`。
