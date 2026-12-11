"""通过 SQLite 数据快照复现研究与诊断报告。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd
from statsmodels.stats.multitest import multipletests

from .modeling import (event_study, granger, lead_lag, local_projections, market_features,
                       volatility_tests, walk_forward)
from .report import write_outputs
from .timeline import HALF_LIVES, aggregate_scores, build_timelines, calibration_agreement, calibration_ids

LAB = Path(__file__).resolve().parents[1]


def load_snapshot(path: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, int]:
    if not path.is_file():
        raise FileNotFoundError(path)
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as con:
        con.execute("BEGIN")
        prices = pd.read_sql_query("SELECT * FROM prices", con)
        events = pd.read_sql_query("SELECT * FROM event_clusters", con)
        scores = pd.read_sql_query("SELECT * FROM llm_scores", con)
        has_raw = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'raw_news' AND type = 'table'").fetchone()
        raw_timestamps = dict(con.execute("SELECT id, published_ts_utc FROM raw_news")) if has_raw else {}

    def completion(text: str) -> int | None:
        members = json.loads(text)
        if not members or any(raw_timestamps.get(member) is None for member in members):
            return None
        return max(int(raw_timestamps[member]) for member in members)

    events["members_latest_ts_utc"] = events["member_ids_json"].map(completion)
    incomplete = int(events["members_latest_ts_utc"].isna().sum())
    return prices, events, scores, incomplete


def _holm(variants: dict[str, dict[str, object]]) -> None:
    tests: list[tuple[dict[str, object], str]] = []
    for variant in variants.values():
        for section, keys in (("local_projections", ["p_value"]), ("volatility", ["joint_p", "buzz_p", "dispersion_p"]),
                              ("granger", ["p_value"])):
            for row in variant[section]:
                for key in keys:
                    row[f"{key}_holm"] = None
                    if row[key] is not None and np.isfinite(row[key]):
                        tests.append((row, key))
    if tests:
        corrected = multipletests([row[key] for row, key in tests], method="holm")[1]
        for (row, key), value in zip(tests, corrected, strict=True):
            row[f"{key}_holm"] = float(value)


def _diagnosis(variants: dict[str, dict[str, object]], availability: str, event_count: int) -> list[str]:
    if not event_count:
        return ["暂无可用评分事件，不能判断情绪对收益或波动率的预测价值。"]
    clean, full = variants["filtered_weighted"], variants["all"]

    def significant(rows: list[dict[str, object]], field: str) -> list[dict[str, object]]:
        return [row for row in rows if row[field] is not None and row[field] < 0.05]

    lp = significant(clean["local_projections"], "p_value_holm")
    vol = significant(clean["volatility"], "joint_p_holm")
    candidates = []
    if lp:
        candidates.append("局部投影 h=" + "/".join(str(row["horizon"]) for row in lp))
    if vol:
        candidates.append("波动率增量 " + "/".join(f"{row['target']}({row['horizon']}日)" for row in vol))
    result = ["统计显著突破口（探索性）：" + ("、".join(candidates) + "在 Holm 校正后仍显著，需独立样本复验。"
                if candidates else "过滤加权后，尚无通过 Holm 校正的局部投影或波动率增量证据。")]
    reverse = [row for row in significant(clean["granger"], "p_value_holm") if row["direction"] == "target_to_signal"]
    raw_only = bool(significant(full["local_projections"], "p_value_holm")) and not lp
    flags = []
    if reverse:
        flags.append("Granger 反向检验显著，舆论可能在追随价格")
    if raw_only:
        flags.append("原口径响应显著但过滤加权后消失，不宜解读为稳健信号")
    if not any(row["n"] and row["long_only_net"] is not None and row["long_only_net"] > 0
               for row in clean["walk_forward"]):
        flags.append("没有观察到正的净多头模拟收益，或样本外样本不足")
    result.append("伪相关／事后复盘陷阱：" + ("；".join(flags) + "。" if flags else "未触发预设警示，但不能排除反向因果或共同驱动因素。"))
    if availability == "event":
        result.append("时点限制：当前使用历史文本回放，评分与样本筛选可能基于事后处理；即使样本外表现为正，也不是实时交易证据。")
    else:
        result.append("时点限制：评分已按入库时间延迟；全期精选事件和历史评分生成过程仍不构成实时可交易性证明。")
    return result


def analyze(
    prices: pd.DataFrame, events: pd.DataFrame, scores: pd.DataFrame, ids: set[str],
    *, availability: str = "event", incomplete_members: int = 0,
) -> dict[str, object]:
    market, reference = market_features(prices)
    aggregated = aggregate_scores(events, scores, ids, market.index, availability=availability)
    aggregated = aggregated.loc[pd.to_datetime(aggregated["trade_session_date"]).isin(market.index)]
    timelines = build_timelines(aggregated, market.index)
    variants: dict[str, dict[str, object]] = {}
    for universe in ("all", "filtered_weighted"):
        pre = timelines[f"pre_market_{universe}"]
        day = timelines[f"eod_all_{universe}"]
        frame = market.join(day)
        eligible = aggregated if universe == "all" else aggregated.loc[aggregated["is_retrospective"].eq(0)]
        variants[universe] = {
            "event_count": len(eligible),
            "ccf": {f"hl{h}": {"eod_ar": lead_lag(day[f"sentiment_shock_hl{h}"], market["ar"]),
                                  "pre_gap": lead_lag(pre[f"sentiment_shock_hl{h}"], market["gap"]),
                                  "pre_ar": lead_lag(pre[f"sentiment_shock_hl{h}"], market["ar"])} for h in HALF_LIVES},
            "granger": granger(day["sentiment_shock"], market["ar"]),
            "event_study": event_study(market["ar"], eligible, day["sentiment_shock"]),
            "local_projections": local_projections(frame), "volatility": volatility_tests(frame),
            "walk_forward": walk_forward(frame) if len(eligible) else [],
        }
    _holm(variants)
    key_events = aggregated.assign(_magnitude=aggregated["sentiment"].astype(float).abs() *
                                  np.log1p(aggregated["buzz_count"].astype(float)))
    key_events = key_events.nlargest(12, "_magnitude").sort_values("trade_session_date")
    columns = ["cluster_id", "trade_session_date", "session_bucket", "category", "representative_headline", "is_retrospective"]
    return {
        "meta": {"symbol": "NVDA", "start": market.index[0], "end": market.index[-1], "sessions": len(market),
                 "events_available": len(aggregated), "events_in_db": len(events), "score_rows": len(scores),
                 "availability": availability, "clusters_with_unverified_member_times": incomplete_members,
                 "calibration_ids": len(ids), "default_half_life": 3, "commission_usd": 18, "notional_usd": 10_000},
        "full_sample_reference_only": reference,
        "calibration": calibration_agreement(scores, ids), "analysis": variants,
        "series": {"market": market[["close", "cum_ar", "ar", "gap"]].rename_axis("date").reset_index().to_dict("records"),
                   "timelines": {name: frame.rename_axis("date").reset_index().to_dict("records") for name, frame in timelines.items()}},
        "events": key_events[columns].to_dict("records"),
        "diagnosis": _diagnosis(variants, availability, len(aggregated)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=LAB / "data" / "nvda_research.db")
    parser.add_argument("--calibration", type=Path)
    parser.add_argument("--outputs", type=Path, default=LAB / "outputs")
    parser.add_argument("--availability", choices=("event", "scored"), default="event")
    args = parser.parse_args()
    candidates = [args.db.parent / "shards" / "calibration_50.jsonl", args.db.parent / "calibration_50.jsonl"]
    path = args.calibration or next((candidate for candidate in candidates if candidate.is_file()), None)
    ids = calibration_ids(path) if path is not None else set()
    prices, events, scores, incomplete = load_snapshot(args.db)
    json_path, html_path = write_outputs(analyze(prices, events, scores, ids, availability=args.availability,
                                               incomplete_members=incomplete), args.outputs)
    print(json_path)
    print(html_path)


if __name__ == "__main__":
    main()
