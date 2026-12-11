"""以独立合成 SQLite 核验交易日、时点、风控及报告契约。"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from nvda_sentiment_lab.src.panel_modeling import (block_draws, event_study, forward_panel,
                                                   local_projections, veto_backtest)
from nvda_sentiment_lab.src.panel_report import finite_data, write_report
from nvda_sentiment_lab.src.panel_timeline import (BENCHMARKS, SYMBOLS, aggregate_signals,
                                                   build_price_panel, build_timeline, load_data, merge_scores)
from nvda_sentiment_lab.src.run_panel_analysis import analyze


@pytest.fixture(scope="module")
def database(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, pd.DatetimeIndex]:
    days = pd.bdate_range("2025-01-02", periods=158)
    db = tmp_path_factory.mktemp("synthetic_panel") / "panel_research.db"
    rng = np.random.default_rng(43)
    smh, qqq = rng.normal(0.0004, 0.009, size=(2, len(days)))
    prices: list[tuple[Any, ...]] = []
    events: list[tuple[Any, ...]] = []
    scores: list[tuple[Any, ...]] = []
    for j, symbol in enumerate((*SYMBOLS, *BENCHMARKS)):
        returns = (0.8 * smh + 0.3 * qqq + rng.normal(0.001, 0.006, size=len(days)) if symbol in SYMBOLS
                   else smh if symbol == "SMH" else qqq)
        close = 100 * np.cumprod(1 + returns)
        for i, day in enumerate(days):
            prices.append((symbol, day.date().isoformat(), close[i] * 0.995, close[i] * 1.005,
                           close[i] * 0.99, close[i], close[i], 100_000))
            if symbol not in SYMBOLS or i % 3 != 0:
                continue
            cid = f"{symbol}:{i}"
            hour = 11 if i % 2 == 0 else 8
            pub = (day + pd.Timedelta(hours=hour)).tz_localize("America/New_York")
            headline = "试验 </script> 过滤" if i == 0 else f"事件 {cid}"
            events.append((cid, symbol, day.date().isoformat(), "INTRADAY" if hour == 11 else "PRE_MARKET",
                           "L1_SEC", int(pub.timestamp()), pub.isoformat(), 2 + i % 4,
                           headline, "", "[]", "[]"))
            sentiment = float(np.sin((i + j) / 6) / 2)
            names = ("neon", "sonnet", "terra") if i < 15 else ("neon",)
            for model in names:
                score_date = pub + pd.Timedelta(minutes=10 if model == "terra" else 2)
                if i == 12:
                    score_date += pd.Timedelta(days=400)
                scores.append((cid, symbol, model, sentiment + (0.15 if model == "neon" else 0), 0.8, "DAYS",
                               "EXPORT_REGULATION" if i % 4 != 0 else "PRODUCT_TECH", int(i == 6),
                               "synthetic", score_date.isoformat()))
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE prices(symbol TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
            adj_close REAL, volume INTEGER, PRIMARY KEY(symbol, trade_date));
        CREATE TABLE event_clusters(cluster_id TEXT PRIMARY KEY, symbol TEXT, trade_session_date TEXT,
            session_bucket TEXT, source_tier TEXT, published_ts_utc INTEGER, published_et TEXT, buzz_count INTEGER,
            representative_headline TEXT, representative_summary TEXT, source_list TEXT, member_ids_json TEXT);
        CREATE TABLE llm_scores(cluster_id TEXT, symbol TEXT, model_name TEXT, sentiment REAL, novelty REAL,
            impact_horizon TEXT, category TEXT, is_retrospective INTEGER, rationale TEXT, scored_at TEXT,
            PRIMARY KEY(cluster_id, model_name));
        """)
        conn.executemany("INSERT INTO prices VALUES(?,?,?,?,?,?,?,?)", prices)
        conn.executemany("INSERT INTO event_clusters VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", events)
        conn.executemany("INSERT INTO llm_scores VALUES(?,?,?,?,?,?,?,?,?,?)", scores)
    return db, days


def test_timeline_causality(database: tuple[Path, pd.DatetimeIndex]) -> None:
    db, days = database
    prices, events, scores = load_data(db)
    base = build_price_panel(prices)
    joined = merge_scores(events, scores)
    replay = aggregate_signals(joined, days, clock="replay")
    strict = aggregate_signals(joined, days, clock="scored")
    first = replay.set_index("cluster_id").loc["AMD:0"]
    assert first["signal_date"] == days[1]
    assert first["study_date"] == days[0]
    assert "AMD:6" not in set(replay["cluster_id"])
    assert "AMD:12" in set(replay["cluster_id"]) - set(strict["cluster_id"])
    assert strict.set_index("cluster_id").loc["AMD:15", "calibration_pairs_used"] > 0
    # 盘中评分可提前准备下一日特征，但追加的迟到评级（即便极端反向）不应改写首个冻结快照。
    delayed = scores.copy()
    mask_amd0_terra = delayed["cluster_id"].eq("AMD:0") & delayed["model_name"].eq("terra")
    delayed.loc[mask_amd0_terra, ["scored_at", "sentiment"]] = ["2030-01-01T00:00:00Z", -0.9]
    dropped = scores.loc[~mask_amd0_terra].copy()
    first_scored = aggregate_signals(merge_scores(events, delayed), days, clock="scored").set_index("cluster_id").loc["AMD:0"]
    first_dropped = aggregate_signals(merge_scores(events, dropped), days, clock="scored").set_index("cluster_id").loc["AMD:0"]
    assert first_scored["signal_date"] == days[1]
    assert first_scored["sentiment"] == pytest.approx(first_dropped["sentiment"])
    # 篡改未来多个模型的重叠校准分，以及未来收盘，不得改写较早的时间线。
    cutoff = days[95]
    after = days[96]
    other_scores = scores.copy()
    future_ids = set(events.loc[events["trade_session_date"].ge(after.date().isoformat()), "cluster_id"])
    other_scores.loc[other_scores["cluster_id"].isin(future_ids), ["sentiment", "novelty"]] = [-0.9, 1.0]
    other_prices = prices.copy()
    other_prices.loc[other_prices["trade_date"].ge(after.date().isoformat()), ["open", "close", "adj_close"]] *= 2
    other_events = events.copy()
    extra_id = "MRVL:105"
    extra = other_scores.loc[other_scores["cluster_id"].eq(extra_id)].assign(model_name="terra", sentiment=1.0)
    other_scores = pd.concat([other_scores, extra], ignore_index=True)
    other_base = build_price_panel(other_prices)
    other_signals = aggregate_signals(merge_scores(other_events, other_scores), days, clock="replay")
    panel, _ = build_timeline(base, replay)
    other_panel, _ = build_timeline(other_base, other_signals)
    pd.testing.assert_frame_equal(panel.loc[panel["date"].le(cutoff)], other_panel.loc[other_panel["date"].le(cutoff)])
    sample = panel.loc[panel["symbol"].eq("AMD")].reset_index(drop=True)
    assert sample.loc[59, "ar"] != sample.loc[59, "ar"]
    assert np.isfinite(sample.loc[61, "ar"])
    assert sample.loc[19, "ma20"] == pytest.approx(sample.loc[:19, "close"].mean())
    assert sample.loc[14, "rsi14"] == pytest.approx(100 * sample["close"].diff().iloc[1:15].clip(lower=0).sum() /
                                                       sample["close"].diff().iloc[1:15].abs().sum())
    first_events = sample.loc[sample["event_count"].gt(0)].iloc[:16]
    assert first_events["extreme_q10"].iloc[:15].isna().all()
    assert first_events["extreme_q10"].iloc[15] == pytest.approx(first_events["sentiment_pulse"].iloc[:15].quantile(.1))
    earlier = sample.index[sample["date"].eq(days[90])][0]
    changed = prices.copy()
    changed.loc[(changed["trade_date"].eq(days[90].date().isoformat())) & changed["symbol"].eq("AMD"), "adj_close"] *= 1.1
    altered = build_price_panel(changed).loc[lambda x: x["symbol"].eq("AMD")].reset_index(drop=True)
    assert altered.loc[earlier, "beta_smh"] == pytest.approx(sample.loc[earlier, "beta_smh"])
    assert altered.loc[earlier, "ar"] != pytest.approx(sample.loc[earlier, "ar"])


def test_date_clustered_event_study_and_leaveout() -> None:
    days = pd.bdate_range("2025-01-01", periods=90)
    at = days[[10, 24, 38, 52, 66, 75]]
    same = np.sin(np.arange(len(days))) * .01
    panel = pd.DataFrame([{"symbol": s, "date": d, "ar": same[i]} for s in SYMBOLS for i, d in enumerate(days)])
    events = pd.DataFrame([{"symbol": s, "study_date": d, "category": "EXPORT_REGULATION"}
                           for s in SYMBOLS for d in at])
    draws = block_draws(len(days), 6, 40, 9)
    np.testing.assert_array_equal((draws[:, 1:6] - draws[:, :5]) % len(days), np.ones((40, 5)))
    result = {(r["scope"], r["window"]): r for r in event_study(panel, events, draws=400, block=10)
              if r["category"] == "EXPORT_REGULATION"}
    all_stocks = result["All-6", "post_1_5"]
    new_stocks = result["Leave-NVDA-Out", "post_1_5"]
    one_stock = result["AMD", "post_1_5"]
    assert [r["n_events"] for r in [all_stocks, new_stocks, one_stock]] == [36, 30, 6]
    assert all_stocks["n_dates"] == new_stocks["n_dates"] == 6
    for k in ("mean_car", "ci_low", "ci_high", "p"):
        assert all_stocks[k] == pytest.approx(one_stock[k])
        assert all_stocks[k] == pytest.approx(new_stocks[k])
    starts = days.get_indexer(at)
    assert all_stocks["mean_car"] == pytest.approx(np.mean([same[i+1:i+6].sum() for i in starts]))
    assert result["All-6", "pre_5_0"]["mean_car"] == pytest.approx(np.mean([same[i-5:i+1].sum() for i in starts]))
    assert all_stocks["p_holm"] >= all_stocks["p"]
    boosted = panel.assign(ar=lambda x: x["ar"] + .03 * x["symbol"].eq("NVDA"))
    one = event_study(boosted, events, draws=100)
    assert next(x["mean_car"] for x in one if x["scope"] == "All-6" and x["window"] == "post_1_5" and
                x["category"] == "EXPORT_REGULATION") == pytest.approx(all_stocks["mean_car"] + .025)


def test_veto_counterfactual_and_mark_to_market() -> None:
    days = pd.bdate_range("2025-02-03", periods=16)
    closes = np.array([100, 100, 100, 92, 84, 90, 90, 102, 102, 103, 107, 108, 110, 108, 108, 107])
    panel = pd.DataFrame({"date": days, "symbol": "AMD", "ma5_above_ma20": True, "adj_open": 100,
                          "adj_close": closes, "negative_export": days == days[0], "extreme_neg": False,
                          "extreme_pos": days == days[3], "rsi14": 65, "dist_ma20": 0.02})
    rows = {r["strategy"]: r for r in veto_backtest(panel, (5,))}
    base, combined = rows["Baseline Tech"], rows["Combined A+B"]
    denied = combined["rejected_trades"]
    assert [item["reason"] for item in denied] == ["A", "A", "A", "B"]
    assert denied[0]["net_return"] == pytest.approx(-.1036)
    assert combined["rejected_mean_net_return"] == pytest.approx(np.mean(closes[5:9] / 100 - 1 - .0036))
    assert combined["rejected_win_rate"] == .5
    assert combined["executed_trades"][0]["entry_date"] == days[5].date().isoformat()
    # 第一笔亏 $1,036 后，下一笔首日再亏 $1,018；回撤应包括未平仓亏损。
    assert base["max_drawdown"] == pytest.approx(.2054)
    for r in rows.values():
        seq = r["executed_trades"]
        assert all(left["exit_date"] < right["entry_date"] for left, right in zip(seq, seq[1:]))
        assert r["net_pnl_usd"] == pytest.approx(sum(t["net_return"] * 10_000 for t in seq))


def test_local_projection_and_forward_labels() -> None:
    days = pd.bdate_range("2025-01-02", periods=80)
    rng = np.random.default_rng(11)
    rows: list[dict[str, Any]] = []
    shared = rng.normal(0, .003, len(days))
    for idx, s in enumerate(SYMBOLS):
        shock = rng.normal(0, 1, len(days))
        ar = np.r_[0.0, .02 * shock[:-1] + shared[1:]] + idx * .002
        for i, d in enumerate(days):
            x = rng.normal(0, 1, 5)
            rows.append(dict(date=d, symbol=s, ar=ar[i], sentiment_shock_hl3=shock[i], ma_ratio=x[0],
                             rsi14=x[1], dist_ma20=x[2], ret=x[3], volatility20=x[4]))
    panel = pd.DataFrame(rows)
    lp = local_projections(panel)
    assert len(lp) == 10
    assert lp[0]["coef"] == pytest.approx(.02, abs=.001)
    assert lp[0]["p_holm"] < .05
    first_row = forward_panel(panel, 5).loc[lambda x: x["symbol"].eq("NVDA")].iloc[0]
    assert first_row["target_end"] == days[5]
    assert first_row["target"] == pytest.approx(panel.loc[1:5, "ar"].sum())


def test_end_to_end_finite_reports(database: tuple[Path, pd.DatetimeIndex], tmp_path: Path) -> None:
    db, _ = database
    results = analyze(db, draws=120, min_train_days=25)
    assert results["calibration_count"] == 30
    assert len(results["symbols"]) == 6 and results["trading_days"] == 158
    assert results["scored"]["available_clusters"] < results["replay"]["available_clusters"]
    wf = results["replay"]["walk_forward"]
    assert {row["model"] for row in wf} == {"Ridge", "LightGBM"}
    assert all(row["n"] > 100 and row["ic_dates"] > 0 for row in wf)
    assert all(f["last_train_label_end"] < f["first_test_date"] for row in wf for f in row["folds"])
    assert set(results["scored"]["checks"]) == {"H1", "H2", "H3", "H4"}
    assert finite_data([float("nan"), np.float64("inf"), np.float64("-inf")]) == [None, None, None]
    out, report = write_report(results, tmp_path)

    def fail(value: str) -> None:
        pytest.fail(f"非有限 JSON 常量: {value}")

    strict = json.loads(out.read_text(encoding="utf-8"), parse_constant=fail)
    html = report.read_text(encoding="utf-8")
    embedded = re.search(r'<script type="application/json" id="panel-data">(.*?)</script>', html, re.DOTALL)
    assert embedded is not None
    assert json.loads(embedded.group(1), parse_constant=fail) == strict
    assert "Leave-NVDA-Out" in html and "被否决交易明细" in html and "\u005cu003c/script>" in html


def test_empty_actual_score_clock(database: tuple[Path, pd.DatetimeIndex]) -> None:
    db, days = database
    prices, events, scores = load_data(db)
    scores["scored_at"] = "2030-01-01T00:00:00Z"
    signals = aggregate_signals(merge_scores(events, scores), days, clock="scored")
    panel, eligible = build_timeline(build_price_panel(prices), signals)
    assert signals.empty and eligible.empty
    assert panel["sentiment_shock_hl3"].eq(0).all()
    assert all(r["p"] is None for r in event_study(panel, eligible, draws=60))
