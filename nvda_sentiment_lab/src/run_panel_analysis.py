"""执行六股 AI 半导体横向面板分析，写出严格 JSON 与离线交互报告。"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pandas as pd

from .panel_modeling import event_study, local_projections, veto_backtest, walk_forward
from .panel_report import write_report
from .panel_timeline import (SYMBOLS, Clock, aggregate_signals, build_price_panel, build_timeline,
                             calendar_calibration, load_data, merge_scores)

ROOT = Path(__file__).resolve().parents[1]


def go_no_go(results: dict[str, Any]) -> dict[str, Any]:
    events = {(r["scope"], r["category"], r["window"]): r for r in results["event_study"]}
    scopes = ("All-6", "Leave-NVDA-Out")
    post_windows = ("post_1_5", "post_1_10")
    thresholds = {
        "H1": "出口监管及其负面子类在同一主窗均负向；负面子类在两个面板均满足 Holm p≤0.05、|CAR|≥0.5%、≥20 个事件日、≥3 股。",
        "H2": "极端正向消息在任一主窗负向，且极端负向消息在任一主窗或 +6…+10 反弹；每条均要求两个面板 Holm p≤0.05、方向预设、|CAR|≥0.5%、≥20 个事件日、≥3 股。",
        "H3": "同一否决策略在 5 日、10 日均比技术基准多赚至少 $1,000、最大回撤不升、至少 4 股净损益改善；至少 10 个被否决候选，反事实均值≤−0.36%、胜率≤45%。",
        "H4": "至少一个 LP 持有期 Holm p≤0.05 且单位冲击 |效应|≥0.2%；至少一个共同预测期内两种模型均有≥40 个可计算横截面 IC 的 OOS 日期，增量 IC 与 Rank IC 均≥0.02，方向胜率提升≥2 个百分点。",
    }

    def effect(category: str, window: str, direction: int) -> bool:
        for scope in scopes:
            row = events[scope, category, window]
            if not (row["p_holm"] is not None and row["p_holm"] <= 0.05 and
                    direction * row["mean_car"] >= 0.005 and row["n_dates"] >= 20 and row["n_symbols"] >= 3):
                return False
        return True

    export = [window for window in post_windows if effect("NEGATIVE_EXPORT_REGULATION", window, -1) and all(
        (r := events[scope, "EXPORT_REGULATION", window])["mean_car"] is not None and r["mean_car"] < 0
        for scope in scopes)]
    extreme_pos = [w for w in post_windows if effect("EXTREME_POS", w, -1)]
    extreme_neg = [w for w in (*post_windows, "post_6_10") if effect("EXTREME_NEG", w, 1)]
    trade = {(r["strategy"], r["horizon"]): r for r in results["veto_backtest"]}

    def veto_pass(r: dict[str, Any], b: dict[str, Any]) -> bool:
        gains = {item["symbol"]: item["net_pnl_usd"] for item in b["by_symbol"]}
        better = sum(item["net_pnl_usd"] > gains[item["symbol"]] for item in r["by_symbol"])
        return (r["net_pnl_usd"] - b["net_pnl_usd"] >= 1_000 and r["max_drawdown"] <= b["max_drawdown"] and
                better >= 4 and r["rejected_count"] >= 10 and r["rejected_mean_net_return"] <= -0.0036 and
                r["rejected_win_rate"] <= 0.45)

    vetoes = [name for name in ("Veto A", "Veto B", "Combined A+B")
              if all(veto_pass(trade[name, h], trade["Baseline Tech", h]) for h in (5, 10))]
    lp = [r["horizon"] for r in results["local_projections"] if r["p_holm"] is not None and
          r["p_holm"] <= 0.05 and abs(r["coef"]) >= 0.002]
    wf = {(r["model"], r["horizon"], r["features"]): r for r in results["walk_forward"]}

    def oos_pass(r: dict[str, Any], b: dict[str, Any]) -> bool:
        return min(r["ic_dates"], b["ic_dates"]) >= 40 and all(
            r[k] is not None and b[k] is not None and r[k] - b[k] >= 0.02
            for k in ("ic", "rank_ic", "direction_accuracy"))

    forecast = [h for h in (1, 5, 10) if all(oos_pass(wf[m, h, "Tech+Sentiment"], wf[m, h, "Tech-Only"])
                                              for m in ("Ridge", "LightGBM"))]
    criteria = {"H1": bool(export), "H2": bool(extreme_pos and extreme_neg), "H3": bool(vetoes),
                "H4": bool(lp and forecast)}
    evidence = {"H1": {"passing_windows": export}, "H2": {"extreme_pos_windows": extreme_pos,
                "extreme_neg_windows": extreme_neg}, "H3": {"passing_strategies": vetoes},
                "H4": {"passing_lp_horizons": lp, "passing_forecast_horizons": forecast}}
    return {key: {"passes": passed, "decision": "Go" if passed else "No-Go",
                  "criterion": thresholds[key], "evidence": evidence[key]} for key, passed in criteria.items()}


def analyze(db: Path, *, draws: int = 2000, block: int = 10, min_train_days: int = 60) -> dict[str, Any]:
    prices, events, scores = load_data(db)
    base = build_price_panel(prices)
    sessions = pd.DatetimeIndex(sorted(base["date"].unique()))
    if not len(sessions):
        raise ValueError("共同 SMH/QQQ 交易日为空")
    joined = merge_scores(events, scores)

    def estimates(clock: Clock) -> dict[str, Any]:
        signals = aggregate_signals(joined, sessions, clock=clock)
        timeline, event_dates = build_timeline(base, signals)
        results: dict[str, Any] = {"available_clusters": len(signals),
                                   "weighted_clusters": int(signals["weight"].gt(0).sum()),
                                   "eligible_cluster_symbols": int(signals.loc[signals["weight"].gt(0), "symbol"].nunique()),
                                   "event_study": event_study(timeline, event_dates, draws=draws, block=block),
                                   "veto_backtest": veto_backtest(timeline),
                                   "local_projections": local_projections(timeline),
                                   "walk_forward": walk_forward(timeline, min_train_days=min_train_days)}
        results["checks"] = go_no_go(results)
        return results

    calibration = calendar_calibration(joined)
    replay, scored = estimates("replay"), estimates("scored")
    # 离线回放不能授权上线；真实时点的风控获益或预测增量才构成下一阶段的理由。
    promotes = (scored["eligible_cluster_symbols"] >= 5 and
                (scored["checks"]["H3"]["passes"] or scored["checks"]["H4"]["passes"]))
    return {"schema_version": 1, "symbols": list(SYMBOLS), "first_date": sessions[0].date().isoformat(),
            "last_date": sessions[-1].date().isoformat(), "trading_days": len(sessions),
            "clusters": len(events), "scores": len(joined), "calibration_count": len(calibration),
            "calibration": calibration, "bootstrap": {"draws": draws, "block_trading_days": block},
            "replay": replay, "scored": scored, "route_2": "Go" if promotes else "No-Go",
            "route_2_criterion": "仅实际评分时点覆盖至少 5 股，且 H3 或 H4 通过，才推进终端接入验证。"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "panel_research.db")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs")
    parser.add_argument("--draws", type=int, default=2000)
    parser.add_argument("--block", type=int, default=10)
    args = parser.parse_args()
    results = analyze(args.db, draws=args.draws, block=args.block)
    paths = write_report(results, args.output_dir)
    print(f"路线 2：{results['route_2']}")
    for path in paths:
        print(path.resolve())


if __name__ == "__main__":
    main()
