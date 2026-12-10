# Edge 汇丰持仓检查扩展

## 支持与安全边界

- Microsoft Edge（Chromium MV3）；同一扩展包适用于 macOS 与 Windows。
- 仅在 `investments4.personal-banking.hsbc.com.hk/stb/zh-hk/*` 上运行，以识别投资平台的登录/持仓状态；持仓采集只针对 `/portfolio`。
- 默认每分钟检查，可改为 1、2、5、10、30 或 60 分钟。
- 检查仅读取当前页面 DOM。不会读取 Cookie、密码、网络请求正文，不自动登录、点击“保持登入”或执行任何交易操作。
- 检查到过期登录页时报告 `expired`；汇丰页面的“登入时段即将完结”是提前提醒，不等于已过期，因此状态是 `unknown` 并跳过本次采集。
- 发现变化后只在扩展弹窗展示差异；明确点击“确认同步”才向本机服务发仓位写入请求。
- 当前页面无法证明持仓表格包含全部/分页数据，因此同步采用 `replace_all:false`：仅更新识别到的仓位，不删除本地页面未显示的仓位。
- 状态数据只含枚举、短诊断和服务端接收时间；状态超过 3 分钟由后端、看盘 UI、MCP 统一显示 unknown。

> 仓位数据属于敏感财务数据。此扩展不把页面全文上报到状态接口；解析请求仅把当前汇丰持仓表格字段发给同机 `127.0.0.1:8000` 服务。不同电脑上的 Edge 必须在本机启动本地看盘服务。

## 安装（macOS / Windows）

1. 在本机克隆/下载项目，并安装运行看盘工具所需的 Python 3.12、Node.js 20/22 LTS。
2. 在项目根目录启动看盘服务：macOS 使用 `./start-macos.sh`；Windows 使用 `start.ps1`。
3. 启用开发人员模式后点击“加载解压缩的扩展”，选择此 `edge-extension` 文件夹。清单使用 MV3 经典 service worker（不要求模块 worker）和固定扩展 ID。
4. 打开提供的汇丰投资组合页面，用户本人手动登录。若页面请求任何验证码/二次验证，由用户自己完成；扩展不尝试处理。
5. 打开 Edge 扩展弹窗查看状态。首次有效读取自动建立比较基线，也可手动点击“同步当前持仓到本地”导入初始持仓；后续有差异时弹窗展示变化。
6. 点击“确认同步”才更新本机仓位。若取消/暂不同步，本机数据不变。

## 状态与操作

- `connected`：页面处于持仓路径，有股票表格并显示汇丰登录态标记。
- `expired`：页面路径明确为登录页。
- `unknown`：页面内容不完整、非持仓页、仅有即将超时提醒、解析有警告或本机服务不可用。
- UI/MCP 查询工具：`screener_get_hsbc_connection_status`，只读，不会触发检查、登录或同步。
- 默认 60 秒定时器在 Edge service worker 中运行；浏览器休眠/扩展暂停可能推迟触发，无法保证精确到秒。

## 旧 Tampermonkey 用户脚本

启用本扩展前，请在 Tampermonkey 中停用旧的 `scripts/hsbc_positions_sync.user.js`，避免重复按钮或同步。旧脚本保留在仓库中，仅提供手动点击流程。

## 开发验证

```bash
npm test
node --check service-worker.js
node --check content.js
node --check popup.js
node -e "JSON.parse(require('fs').readFileSync('manifest.json','utf8')); console.log('manifest ok')"
```

本地页面文件用于开发提取逻辑参考；真实 Edge 页面验收需用户本人登录并确认页面展示正确。Windows 的加载流程按同一 MV3 包设计，未在 Windows 实机上运行前不声称实测通过。
