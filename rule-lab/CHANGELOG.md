# Rule Lab Changelog

## 2026-12-31

- 初始化 rule-lab 交接目录与规则索引（15 条规则）。
- 新增 engulfing_boundary v3（retest 回踩确认）规则包：规格、验证报告、应用说明与实现契约。判定 insufficient_data（all25 验证段 17 笔 PF 2.86/+11.86%，样本不足），状态 candidate，未固化。
- 记录既有规则验收结论：BOLL+RSI 数值门槛通过（验证 PF 1.88/+19.98%，敏感性待确认）；platform_breakout 样本外失败（验证 PF 0.79/-3.75%）；2+2 基线 228 笔 PF 1.62/+69.20%。
- macd_divergence_boundary 原型未通过独立入场/离场验证，保留为警报/减仓护栏候选，未接入回放。
