# 汇丰订单采集与分类统计实施计划

> **Goal:** 从当前 HSBC 交易状况页采集可见订单，经用户确认后幂等写入本机并按三类呈现统计。
>
> **Architecture:** Edge 扩展负责 order-status DOM 识别、预览和用户确认；FastAPI 后端负责严格解析、SQLite UPSERT、分类查询和聚合；React 前端提供订单分类列表及股票/方向统计。与既有持仓同步分开触发，定时持仓检查绝不自动导入订单。
>
> **Tech Stack:** Edge MV3 JavaScript、FastAPI/Pydantic v2、SQLite、React/TypeScript、pytest、Node test runner。

## 任务 1：实现订单模型、解析与持久化

**Files:**
- Modify: `backend/app/schemas.py`
- Modify: `backend/app/storage.py`
- Create: `backend/app/hsbc_orders.py`
- Test: `backend/tests/test_hsbc_orders.py`

- [ ] 建立状态映射：全部执行→filled；有待处理/有待执行/有待取消/部份执行→pending；全部取消/部份取消/未能执行→invalid；未知状态、缺交易编号、非法数量/价格必须拒绝本批。
- [ ] 数据模型保存 reference、symbol、order_date、raw_status、category、side、order_type、price、ordered/executed/remaining quantity、currency、first_seen/updated_at；按汇丰 reference 唯一约束。
- [ ] 使用脱敏 HTML/标准化行 JSON 作为 parser fixture，测试每类状态、字段提取、未知状态、数字格式和异常记录拒绝。
- [ ] SQLite 初始化 `orders` 表，并增加订单批量 UPSERT；重复同步按 reference 更新而非重复插入，缺失订单不删除。
- [ ] 验证：`cd backend; .\.venv\Scripts\python.exe -m pytest tests/test_hsbc_orders.py -q`。

## 任务 2：提供订单 API 与聚合查询

**Files:**
- Modify: `backend/app/main.py`
- Modify: `backend/app/storage.py`
- Modify: `backend/app/schemas.py`
- Test: `backend/tests/test_orders_api.py`

- [ ] 添加 POST `/api/orders/sync`，先全批验证，再事务 UPSERT；响应返回新增/更新/未变化数量。
- [ ] 添加 GET `/api/orders`，支持 category、symbol、side、日期范围筛选；默认按交易日期和最近更新时间倒序。
- [ ] 添加 GET `/api/orders/summary`，按 symbol 和 side 返回订单数、委托金额、成交金额、剩余数量；无正价格金额显示 null 而不是虚构数值。
- [ ] API 测试检查筛选、聚合、原子拒绝非法批次、重复同步幂等及部分成交状态更新。
- [ ] 验证：`cd backend; .\.venv\Scripts\python.exe -m pytest tests/test_orders_api.py tests/test_hsbc_orders.py -q`。

## 任务 3：扩展 Edge 订单页预览与确认

**Files:**
- Modify: `edge-extension/manifest.json`
- Modify: `edge-extension/content.js`
- Modify: `edge-extension/logic.js`
- Modify: `edge-extension/service-worker.js`
- Modify: `edge-extension/popup.html`
- Modify: `edge-extension/popup.js`
- Modify: `edge-extension/popup.css`
- Test: `edge-extension/tests/orders.test.js`
- Modify: `edge-extension/README.md`

- [ ] content script 识别 `/stb/zh-hk/order-status` 页面；只从可见 `role=table/row/cell/columnheader` 和稳定 `data-locale-key` 提取当前渲染订单，包含交易编号、代码、日期、原始状态、方向、订单类型、价格、委托量和可见的成交/剩余数量。
- [ ] 如成交/剩余数量仅在行展开 tooltip 中存在，提示用户在汇丰页面手动展开订单详情后再检查；扩展不得模拟点击或自动翻页。
- [ ] service worker 的定时任务仅对 portfolio 持仓页运行；订单采集只由用户在扩展弹窗按「检查订单」显式触发。
- [ ] popup 展示订单预览、日期范围/当前页计数、异常信息；只有通过校验且快照未变时才允许「确认同步」。确认后 POST 本机 orders sync API。
- [ ] Node 测试覆盖状态映射、order-status 路由限制、重复编号/坏字段拒绝、仅用户动作触发同步以及请求字段。
- [ ] 验证：`cd edge-extension; npm test; node --check content.js; node --check service-worker.js; node --check popup.js`。

## 任务 4：增加分类管理与汇总 UI

**Files:**
- Modify: `frontend/src/api.ts`
- Create: `frontend/src/components/OrdersPanel.tsx`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/styles.css`

- [ ] 定义订单及汇总 TypeScript 类型和 REST 调用。
- [ ] 构建已成交/待成交/已失效三个分类页签、股票与方向筛选、订单详情列及汇总卡片。
- [ ] 显示最近同步状态/空数据提示；明确解释只能采集当前页面可见订单，用户翻页后需再次手动检查确认。
- [ ] 验证：`cd frontend; npm run build`。

## 任务 5：全量回归与文档

**Files:**
- Modify: `README.md`
- Modify: `edge-extension/README.md`

- [ ] 文档补充安装/打开交易状况页、选择日期与页码、检查、预览和确认同步的操作步骤及隐私边界。
- [ ] 运行后端完整测试 `cd backend; .\.venv\Scripts\python.exe -m pytest -v`。
- [ ] 运行扩展测试 `cd edge-extension; npm test` 与 JavaScript 语法检查。
- [ ] 运行前端生产构建 `cd frontend; npm run build`。
- [ ] 检查 `git diff --check`，确认没有将用户提供的真实 HSBC HTML、账户号或订单资料写入仓库。
