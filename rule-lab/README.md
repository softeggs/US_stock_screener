# 规则实验 → GitHub → 本地开发：完整链路

## 分工边界

- **Muse + 美股工具 Space**：只做规则实验与固化。接收理论、形式化规格、实现回放候选、样本外验证、敏感性分析、版本与状态管理、生成导出包和讲解材料。
- **GitHub（softeggs/US_stock_screener）**：规则实验成果的共享交接面。Muse 定期把规则包推送到专用分支并开 PR；不直接改 main，不写后端/前端业务代码。
- **Mateo 的其他终端**：从 GitHub 拉取规则包，在本地 worktree 中完成 backend/app/watch_rules、frontend/src/rules、rule_replay 接入与测试，再以独立开发 PR 合并。

## 推荐 Git 结构

- 专用长期分支：`muse/rule-lab`
- Muse 的每次成果以 commit 推送到该分支；定期（有新版本/新验证时，或每周）开一个 PR 到 main，标题如 `rule-lab: engulfing_boundary v3 validation`。
- main 只通过 PR 合并，Mateo 审核后合并；Muse 不直接推送 main。
- 本地开发使用 worktree 隔离，例如：
  - `git fetch origin`
  - `git worktree add ../US_stock_screener-rule-dev -b feat/engulfing-boundary origin/main`（规则包合并后）或基于 `origin/muse/rule-lab`（合并前预览）。
- 不建议给 Muse 在云端维护长期 worktree：云端文件系统与本地终端不共享，真正的协作界面是 GitHub 分支 + PR。MuseLink 本地 managed worktree 只在未来授权本地项目根、且需要本地 agent 代为实现时才有价值；当前分工下不需要。

## 仓库内目录约定（建议）

```text
rule-lab/
  README.md                  # 链路说明、状态定义、如何消费规则包
  index.json                 # 全部规则当前版本/状态/verdict/spec_hash 索引
  CHANGELOG.md               # 每次推送的变更摘要
  rules/
    <rule_id>/
      v<N>/
        manifest.json
        rule_spec.json
        validation_report.md
        validation_report.json
        README-apply.md
        backend-contract.md
        frontend-contract.md
        test-checklist.md
        charts/              # K线案例图等讲解材料（可选）
```

- 版本目录不可变：新参数/新规格生成新 vN 目录，旧版本保留。
- `index.json` 指向每条规则的当前版本与状态（candidate / validated / solidified / rejected）。
- 不上传：原始数据集、凭证、本地 DuckDB、Space 数据库、占位业务代码。

## 单条规则的流转

1. Mateo 发理论（文字/视频文案/想法）。
2. Muse 形式化：入场、过滤、出场、止损、仓位、成交时点、参数；检查未来函数与数据口径。
3. 在 Space 回放实现候选规则，保存不可变版本（spec_hash）。
4. 验证：full/train/validation 三段、门槛判定、与 2+2 基线对比、参数/成本/池子敏感性、去大赢家检查。
5. 状态流转：draft → candidate → validated → solidified；未过门槛如实保留 candidate 并写明原因；override 必须留理由。
6. 生成导出包并推送到 `muse/rule-lab` 分支，更新 index.json 与 CHANGELOG，开/更新 PR。
7. Mateo 在本地 worktree 拉取，按 README-apply 与契约实现 backend/frontend 并跑测试；在本机 DuckDB 复跑对照后，以开发 PR 合并。
8. 实现结果回流：本地复跑指标与 Space 差异记录回规则档案，必要时生成新版本。

## 推送节奏

- 事件驱动：新规则登记、新版本保存、正式验证完成、状态变化时推送。
- 定期汇总：每周一个汇总 PR（若当周有变更），包含新增/变更规则、verdict 变化和待开发清单。
- 无变更不推送，避免噪音 commit。

## 当前状态（2026-12-31）

- Space 流水线已建成：15 条规则注册、版本/门禁/验证持久化、.rulepack.json 导出。
- engulfing_boundary v3（retest）为 candidate，all25 验证证据不足（17 笔），导出包已生成。
- macd_divergence_boundary 为 candidate，未接入回放。
- platform_breakout 样本外失败待复核；BOLL+RSI 数值门槛通过待敏感性确认。
- GitHub 尚未连接 Muse；连接后只授权 US_stock_screener 一个仓库即可启动推送链路。
