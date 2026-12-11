"""合成数据回归测试：不依赖网络、数据库快照或真实评分。"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3

import numpy as np
import pandas as pd
import pytest

from nvda_sentiment_lab.src.modeling import lead_lag, market_features, walk_forward
from nvda_sentiment_lab.src.report import json_safe, write_outputs
from nvda_sentiment_lab.src.run_analysis import analyze, load_snapshot
from nvda_sentiment_lab.src.timeline import aggregate_scores, build_timelines, calibration_agreement


def _event(key: str, day: pd.Timestamp, bucket: str = "PRE_MARKET", headline: str = "合成事件") -> dict[str, object]:
    hour = 11 if bucket == "INTRADAY" else 8
    stamp = (day + pd.Timedelta(hours=hour)).tz_localize("America/New_York").tz_convert("UTC")
    return {"cluster_id": key, "trade_session_date": day.strftime("%Y-%m-%d"), "session_bucket": bucket,
            "published_ts_utc": int(stamp.timestamp()), "source_tier": "L2_FINNHUB", "buzz_count": 2,
            "representative_headline": headline, "member_ids_json": json.dumps([key])}


def _score(key: str, model: str, value: float, *, retrospective: int = 0,
           scored_at: str = "2026-12-07T18:00:00Z") -> dict[str, object]:
    return {"cluster_id": key, "model_name": model, "sentiment": value, "novelty": 0.85,
            "category": "PRODUCT_TECH", "is_retrospective": retrospective, "scored_at": scored_at}


@pytest.fixture(scope="module")
def synthetic() -> tuple[pd.DatetimeIndex, pd.DataFrame, pd.DataFrame, pd.DataFrame, set[str]]:
    rng = np.random.default_rng(126)
    days = pd.bdate_range("2025-01-02", periods=245)
    mood = np.clip(rng.normal(0, 0.29, len(days)), -0.7, 0.7)
    smh, qqq = rng.normal(0.0001, 0.012, (2, len(days)))
    returns = [0.65 * smh + 0.45 * qqq + 0.012 * np.r_[0, mood[:-1]] + rng.normal(0, 0.009, len(days)), smh, qqq]
    prices = []
    for symbol, log_returns in zip(("NVDA", "SMH", "QQQ"), returns, strict=True):
        close = 100 * np.exp(log_returns.cumsum())
        opened = np.r_[100., close[:-1]] * np.exp(rng.normal(0, 0.006, len(days)))
        prices.append(pd.DataFrame({"symbol": symbol, "trade_date": days.strftime("%Y-%m-%d"), "open": opened,
                                    "high": np.maximum(opened, close) * np.exp(rng.uniform(0.001, 0.012, len(days))),
                                    "low": np.minimum(opened, close) * np.exp(-rng.uniform(0.001, 0.012, len(days))),
                                    "close": close, "adj_close": close, "volume": 1000}))
    events, scores = [], []
    for i, (day, value) in enumerate(zip(days, mood, strict=True)):
        for j in range(1 + i % 2):
            key = f"event-{i}-{j}"
            event = _event(key, day, "PRE_MARKET" if j else "INTRADAY",
                           headline="</script><script>alert(1)</script>")
            event["buzz_count"] = 1 + i % 9
            events.append(event)
            for model, bias in (("terra", 0.1), ("neon", -0.1), ("sonnet", 0.0)):
                scores.append(_score(key, model, float(value + bias - 0.08 * j), retrospective=int(i % 12 == 0)))
    return days, pd.concat(prices, ignore_index=True), pd.DataFrame(events), pd.DataFrame(scores), {f"event-{i}-0" for i in range(50)}


def test_intraday_and_after_hours_availability() -> None:
    days = pd.bdate_range("2025-01-02", periods=10)
    base = pd.DataFrame([_event("pre", days[3]), _event("prev_after", days[3], "AFTER_HOURS")])
    base.loc[1, "published_ts_utc"] = int((days[2] + pd.Timedelta(hours=18)).tz_localize("America/New_York").timestamp())
    all_events = pd.concat([base, pd.DataFrame([_event("intra", days[3], "INTRADAY")])], ignore_index=True)
    scores = pd.DataFrame([_score("pre", "terra", 0.2), _score("prev_after", "terra", 0.2), _score("intra", "terra", -0.8)])
    baseline = build_timelines(aggregate_scores(base, scores, set(), days), days)
    changed = build_timelines(aggregate_scores(all_events, scores, set(), days), days)
    pd.testing.assert_frame_equal(baseline["pre_market_all"].iloc[:4], changed["pre_market_all"].iloc[:4])
    assert changed["pre_market_all"].loc[days[3], "event_count"] == 2
    assert changed["pre_market_all"].loc[days[4], "event_count"] == 1
    assert changed["eod_all_all"].loc[days[3], "sentiment_pulse"] == pytest.approx(-0.4)


def test_final_member_and_scoring_times_delay_intraday_signal() -> None:
    days = pd.bdate_range("2025-01-02", periods=7)
    event = _event("cluster", days[1])
    stamp = (days[1] + pd.Timedelta(hours=12)).tz_localize("America/New_York")
    event["members_latest_ts_utc"] = int(stamp.timestamp())
    events = pd.DataFrame([event])
    after = (days[2] + pd.Timedelta(hours=17)).tz_localize("America/New_York").isoformat()
    scores = pd.DataFrame([_score("cluster", "terra", 0.4, scored_at=after)])
    replay = aggregate_scores(events, scores, set(), days)
    strict = aggregate_scores(events, scores, set(), days, availability="scored")
    assert replay.loc[0, "session_bucket"] == "INTRADAY"
    assert strict.loc[0, "session_bucket"] == "AFTER_HOURS"
    assert strict.loc[0, "trade_session_date"] == days[3]
    assert build_timelines(strict, days)["pre_market_all"].loc[days[3], "event_count"] == 1


def test_calibration_removes_model_bias_without_future() -> None:
    days = pd.bdate_range("2025-01-02", periods=12)
    events = pd.DataFrame([_event(str(i), day) for i, day in enumerate(days)])
    scores = pd.DataFrame([_score(str(i), m, value * scale + location)
                           for i, value in enumerate(np.r_[np.linspace(-0.3, 0.3, 6), 0., 0.2, np.zeros(4)])
                           for m, scale, location in (("a", 0.7, 0.3), ("b", 1.1, -0.2), ("c", 1.2, -0.1))
                           if i != 6 or m == "a"])
    ids = {str(i) for i in range(6)} | {"7"}
    output = aggregate_scores(events, scores, ids, days).set_index("cluster_id")
    agreements = calibration_agreement(scores, ids)
    assert len(agreements) == 3 and all(row["spearman"] == pytest.approx(1.0) for row in agreements)
    assert output.loc["6", "raw_sentiment"] == pytest.approx(0.3)
    assert output.loc["6", "sentiment"] == pytest.approx(0.0, abs=1e-12)
    altered = scores.copy()
    altered.loc[altered["cluster_id"].eq("7"), "sentiment"] += 0.7
    revised = aggregate_scores(events, altered, ids, days).set_index("cluster_id")
    pd.testing.assert_series_equal(output.loc[:"6", "sentiment"], revised.loc[:"6", "sentiment"])


def test_rolling_beta_does_not_use_same_day_or_future(synthetic: tuple) -> None:
    days, prices, _, _, _ = synthetic
    baseline, _ = market_features(prices)
    shifted = prices.copy()
    mask = shifted["trade_date"].ge(days[120].strftime("%Y-%m-%d")) & shifted["symbol"].eq("SMH")
    shifted.loc[mask, "adj_close"] *= 1.25
    after, _ = market_features(shifted)
    pd.testing.assert_series_equal(baseline["beta_smh"].iloc[:121], after["beta_smh"].iloc[:121])
    assert baseline["beta_smh"].iloc[121] != pytest.approx(after["beta_smh"].iloc[121])
    assert baseline["ar"].first_valid_index() == days[61]


def test_ccf_lead_direction() -> None:
    series = pd.Series(np.random.default_rng(1).normal(size=160))
    ccf = lead_lag(series, series.shift(3))
    assert len(ccf) == 16
    assert max(ccf, key=lambda row: row["correlation"])["lag"] == 3


def test_run_statistics_and_render_report(synthetic: tuple, tmp_path: Path) -> None:
    _, prices, events, scores, ids = synthetic
    metrics = analyze(prices, events, scores, ids)
    variant = metrics["analysis"]["filtered_weighted"]
    assert len(metrics["calibration"]) == 3
    assert variant["event_count"] < len(events)
    assert len(variant["granger"]) == 10
    assert all(np.isfinite(row["correlation"]) for row in variant["ccf"]["hl3"]["eod_ar"])
    assert len(variant["local_projections"]) == 10
    assert all(np.isfinite(row["coefficient"]) and row["ci_low"] <= row["ci_high"] for row in variant["local_projections"])
    assert len(variant["volatility"]) == 4 and all(0 <= row["delta_r2"] <= 1 for row in variant["volatility"])
    assert len(variant["walk_forward"]) == 8
    for result in variant["walk_forward"]:
        assert result["n"] > 45
        assert all(np.isfinite(result[k]) for k in ("ic", "rank_ic", "direction_accuracy", "long_short_net", "long_only_net"))
        assert all(row["last_training_label_position"] <= row["position"] for row in result["predictions"])
    json_path, html_path = write_outputs(metrics, tmp_path)
    decoded = json.loads(json_path.read_text(encoding="utf-8"), parse_constant=lambda token: pytest.fail(token))
    assert decoded["series"]["market"][0]["ar"] is None
    html = html_path.read_text(encoding="utf-8")
    assert all(token in html for token in ("plotly", "未加载 Plotly CDN", "局部投影", "Granger", "三模型校准"))
    assert "</script><script>alert(1)" not in html
    embedded = re.search(r'<script id="dataset" type="application/json">(.*?)</script>', html)
    assert embedded is not None and json.loads(embedded.group(1)) == decoded
    assert json_safe([np.float64("nan"), float("inf"), np.int64(3)]) == [None, None, 3]


def test_walk_forward_past_predictions_invariant_to_future(synthetic: tuple) -> None:
    days, prices, events, scores, ids = synthetic
    market, _ = market_features(prices)
    frame = market.join(build_timelines(aggregate_scores(events, scores, ids, days), days)["eod_all_filtered_weighted"])
    baseline = walk_forward(frame)
    revised = frame.copy()
    revised.loc[days[190]:, "ar"] *= -10
    revised.loc[days[190]:, "sentiment_shock"] *= 10
    updated = walk_forward(revised)
    for a, b in zip(baseline, updated, strict=True):
        old = [r["forecast"] for r in a["predictions"] if r["position"] < 190]
        new = [r["forecast"] for r in b["predictions"] if r["position"] < 190]
        assert old and old == pytest.approx(new)


def test_sqlite_snapshot_and_empty_scores(synthetic: tuple, tmp_path: Path) -> None:
    _, prices, events, scores, _ = synthetic
    db = tmp_path / "study sqlite.db"
    with sqlite3.connect(db) as con:
        prices.to_sql("prices", con, index=False)
        events.to_sql("event_clusters", con, index=False)
        scores.iloc[:0].to_sql("llm_scores", con, index=False)
        events[["cluster_id", "published_ts_utc"]].rename(columns={"cluster_id": "id"}).to_sql("raw_news", con, index=False)
    p, e, s, incomplete = load_snapshot(db)
    assert incomplete == 0
    metrics = analyze(p, e, s, set())
    assert metrics["meta"]["events_available"] == 0
    assert metrics["analysis"]["all"]["walk_forward"] == []
    assert write_outputs(metrics, tmp_path)[1].is_file()
