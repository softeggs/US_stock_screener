"""以交易日和信号可用时点为准构造独立舆论时间线。"""

from __future__ import annotations

from itertools import combinations
import json
from pathlib import Path

import numpy as np
import pandas as pd

HALF_LIVES = (1, 3, 5)
TIER_WEIGHTS = {"L1_SEC": 1.25, "L2_FINNHUB": 1.0}
BEFORE_OPEN = {"PRE_MARKET", "AFTER_HOURS"}


def calibration_ids(path: Path) -> set[str]:
    with path.open(encoding="utf-8-sig") as handle:
        return {str(json.loads(line)["cluster_id"]) for line in handle if line.strip()}


def calibration_agreement(scores: pd.DataFrame, ids: set[str]) -> list[dict[str, object]]:
    wide = scores.loc[scores["cluster_id"].isin(ids)].pivot(
        index="cluster_id", columns="model_name", values="sentiment"
    )
    result: list[dict[str, object]] = []
    for left, right in combinations(wide.columns, 2):
        pair = wide[[left, right]].dropna()
        if pair.empty:
            continue
        a, b = pair[left], pair[right]
        sd_a, sd_b = float(a.std(ddof=0)), float(b.std(ddof=0))
        result.append({
            "model_a": left, "model_b": right, "n": len(pair),
            "spearman": float(a.rank().corr(b.rank())) if sd_a > 1e-9 and sd_b > 1e-9 else None,
            "mae": float((a - b).abs().mean()), "mean_a": float(a.mean()), "mean_b": float(b.mean()),
            "mean_bias_b_minus_a": float((b - a).mean()), "sd_a": sd_a, "sd_b": sd_b,
            "sd_bias_b_minus_a": sd_b - sd_a,
        })
    return result


def _calibrated_mean(group: pd.DataFrame, history: pd.DataFrame, min_shared: int) -> float:
    raw = group.set_index("model_name")["sentiment"]
    if history.empty:
        return float(raw.mean())
    # 用历史重叠样本拟合模型偏差；参考仍保留可解释的原情绪单位。
    counts = history.notna().sum()
    models = counts.index[counts >= min_shared].tolist()
    if len(models) < 2:
        return float(raw.mean())
    shared = history[models].dropna()
    if len(shared) < min_shared:
        return float(raw.mean())
    mean, scale = shared.mean(), shared.std(ddof=0)
    reference_mean, reference_scale = float(mean.mean()), float(scale.mean())
    adjusted = raw.copy()
    for model in raw.index.intersection(mean.index):
        value = float(raw[model])
        # 校准差异很小时不放大估计噪音；退化方差只做均值平移。
        if abs(mean[model] - reference_mean) < 0.02 and abs(scale[model] - reference_scale) < 0.02:
            continue
        adjusted[model] = (
            reference_mean + (value - mean[model]) * reference_scale / scale[model]
            if scale[model] >= 0.02 else value + reference_mean - mean[model]
        )
    return float(adjusted.mean())


def _session_for_score(timestamp: pd.Timestamp, sessions: pd.DatetimeIndex) -> tuple[pd.Timestamp, str]:
    local = timestamp.tz_convert("America/New_York")
    date = local.tz_localize(None).normalize()
    pos = sessions.searchsorted(date)
    minutes = local.hour * 60 + local.minute
    if pos < len(sessions) and sessions[pos] == date and minutes < 16 * 60:
        return date, "PRE_MARKET" if minutes < 9 * 60 + 30 else "INTRADAY"
    if pos < len(sessions) and sessions[pos] == date:
        pos += 1
    return (sessions[pos] if pos < len(sessions) else pd.NaT), "AFTER_HOURS"


def aggregate_scores(
    events: pd.DataFrame, scores: pd.DataFrame, ids: set[str], sessions: pd.DatetimeIndex,
    *, availability: str = "event", min_shared: int = 5,
) -> pd.DataFrame:
    """event 仅是离线回放；scored 推迟到簇内最后一条模型评分可用时。"""
    if availability not in {"event", "scored"}:
        raise ValueError("availability 必须为 event 或 scored")
    metadata = events.copy()
    metadata["trade_session_date"] = pd.to_datetime(metadata["trade_session_date"]).dt.normalize()
    published = pd.to_datetime(metadata["published_ts_utc"], unit="s", utc=True)
    metadata["available_at"] = published
    if "members_latest_ts_utc" in metadata:
        # 原文去重以完整簇为单位，不能在最后一条成员新闻发布前使用最终声量。
        latest = pd.to_datetime(metadata["members_latest_ts_utc"], unit="s", utc=True)
        metadata.loc[latest > published, "available_at"] = latest.loc[latest > published]
    if availability == "scored":
        times = scores.assign(_scored=pd.to_datetime(scores["scored_at"], utc=True, errors="coerce", format="mixed"))
        last = times.groupby("cluster_id")["_scored"].agg(["max", "count", "size"])
        complete = last.loc[last["count"].eq(last["size"]), "max"]
        metadata = metadata.loc[metadata["cluster_id"].isin(complete.index)].copy()
        scored = metadata["cluster_id"].map(complete)
        update = scored > metadata["available_at"]
        metadata.loc[update, "available_at"] = scored.loc[update]
    delayed = metadata["available_at"] > published.reindex(metadata.index)
    for row in metadata.index[delayed]:
        date, bucket = _session_for_score(metadata.at[row, "available_at"], sessions)
        metadata.at[row, "trade_session_date"] = date
        metadata.at[row, "session_bucket"] = bucket
    metadata = metadata.dropna(subset=["available_at", "trade_session_date"]).sort_values("available_at")
    groups = {key: group for key, group in scores.groupby("cluster_id", sort=False)}
    calibration = scores.loc[scores["cluster_id"].isin(ids)].pivot(
        index="cluster_id", columns="model_name", values="sentiment"
    )
    known: list[str] = []
    rows: list[dict[str, object]] = []
    for _, batch in metadata.groupby("available_at", sort=True):
        history = calibration.reindex(known)
        for _, row in batch.iterrows():
            cluster_id = row["cluster_id"]
            group = groups.get(cluster_id)
            if group is None or group.empty:
                continue
            sentiments = group["sentiment"].astype(float)
            if not np.isfinite(sentiments).all():
                continue
            rows.append({**row.to_dict(), "sentiment": _calibrated_mean(group, history, min_shared),
                         "raw_sentiment": float(sentiments.mean()), "novelty": float(group["novelty"].mean()),
                         # 任一模型标为复盘即排除；类别并列用固定顺序，以保证复现。
                         "is_retrospective": int(group["is_retrospective"].astype(int).max()),
                         "category": str(group["category"].mode().iat[0]), "n_models": len(group)})
            # 当前簇和同一时刻的簇不得参与自己的去偏参数。
        known.extend(key for key in batch["cluster_id"] if key in calibration.index)
    return pd.DataFrame(rows, columns=[*metadata.columns, "sentiment", "raw_sentiment", "novelty",
                                      "is_retrospective", "category", "n_models"])


def build_timelines(events: pd.DataFrame, sessions: pd.DatetimeIndex) -> dict[str, pd.DataFrame]:
    sessions = pd.DatetimeIndex(sessions).drop_duplicates().sort_values()
    timelines: dict[str, pd.DataFrame] = {}
    for cutoff in ("pre_market", "eod_all"):
        for universe in ("all", "filtered_weighted"):
            current = events.copy()
            if universe == "filtered_weighted":
                current = current.loc[current["is_retrospective"].eq(0)].copy()
            times = pd.to_datetime(current["trade_session_date"])
            offsets = sessions.get_indexer(times)
            valid = offsets >= 0
            if cutoff == "pre_market":
                # T 盘中事件首次可用于 T+1 盘前；仍保留此前已知的完整新闻历史。
                known_pre = current["session_bucket"].isin(BEFORE_OPEN).to_numpy(dtype=bool)
                valid &= known_pre | current["session_bucket"].eq("INTRADAY").to_numpy(dtype=bool)
                offsets += (~known_pre).astype(int)
            valid &= offsets < len(sessions)
            current = current.loc[valid].copy()
            current["signal_day"] = sessions[offsets[valid]]
            buzz = pd.to_numeric(current["buzz_count"]).clip(lower=0).astype(float)
            weight = (current["novelty"].astype(float) * np.log1p(buzz)
                      * current["source_tier"].map(TIER_WEIGHTS).fillna(1.0)) if universe != "all" else 1.0
            current["voice"] = buzz
            current["weighted_sentiment"] = current["sentiment"].astype(float) * weight
            grouped = current.groupby("signal_day")
            out = pd.DataFrame(index=sessions)
            out["sentiment_pulse"] = grouped["weighted_sentiment"].sum().reindex(sessions, fill_value=0.0)
            out["buzz_count"] = grouped["voice"].sum().reindex(sessions, fill_value=0.0)
            out["event_count"] = grouped.size().reindex(sessions, fill_value=0)
            # 分歧独立测量横截面方向，不把高声量误当成更大的评价差异。
            out["dispersion"] = grouped["sentiment"].std(ddof=0).reindex(sessions, fill_value=0.0)
            window = out["buzz_count"].rolling(20, min_periods=2)
            sd = window.std(ddof=0)
            out["buzz_zscore"] = ((out["buzz_count"] - window.mean()) / sd.where(sd.gt(0))).fillna(0.0)
            for half_life in HALF_LIVES:
                retention = 2 ** (-1 / half_life)
                state = 0.0
                values: list[float] = []
                for pulse in out["sentiment_pulse"]:
                    state = retention * state + pulse
                    values.append(state)
                level = pd.Series(values, index=sessions, dtype=float)
                out[f"sentiment_level_hl{half_life}"] = level
                out[f"sentiment_shock_hl{half_life}"] = level - level.ewm(span=20, adjust=False).mean()
            out["sentiment_shock"] = out["sentiment_shock_hl3"]
            timelines[f"{cutoff}_{universe}"] = out
    return timelines
