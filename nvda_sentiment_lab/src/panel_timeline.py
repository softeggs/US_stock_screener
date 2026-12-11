"""六股面板：区分历史事件回放和实际评分可用时点。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from itertools import combinations
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

SYMBOLS = ("NVDA", "AMD", "AVGO", "TSM", "MRVL", "SMCI")
BENCHMARKS = ("SMH", "QQQ")
TIER_WEIGHTS = {"L1_SEC": 1.25, "L2_FINNHUB": 1.0}
Clock = Literal["replay", "scored"]


def load_data(path: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    # 只读打开：路径写错时应报错，而不是悄悄创建空数据库。
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")
        prices = pd.read_sql_query("SELECT * FROM prices", conn)
        events = pd.read_sql_query("SELECT * FROM event_clusters", conn)
        scores = pd.read_sql_query("SELECT * FROM llm_scores", conn)
    return prices, events, scores


def build_price_panel(prices: pd.DataFrame, *, beta_window: int = 60) -> pd.DataFrame:
    p = prices.copy()
    p["date"] = pd.to_datetime(p["trade_date"]).dt.normalize()
    present = set(p["symbol"])
    missing = set((*SYMBOLS, *BENCHMARKS)) - present
    if missing:
        raise ValueError(f"缺少价格序列: {', '.join(sorted(missing))}")
    adj = p.pivot(index="date", columns="symbol", values="adj_close").sort_index()
    sessions = adj.dropna(subset=list(BENCHMARKS)).index
    adj = adj.reindex(sessions).where(lambda frame: frame.gt(0))
    returns = adj.pct_change(fill_method=None)
    factors = returns[list(BENCHMARKS)].to_numpy(dtype=float)
    result: list[pd.DataFrame] = []
    for symbol in SYMBOLS:
        frame = p.loc[p["symbol"].eq(symbol)].set_index("date").reindex(sessions)
        close = frame["close"].where(frame["close"].gt(0))
        frame["symbol"] = symbol
        frame["adj_close"] = adj[symbol]
        frame["adj_open"] = frame["open"].where(frame["open"].gt(0)) * adj[symbol] / close
        frame["ret"] = returns[symbol]
        y = returns[symbol].to_numpy(dtype=float)
        alpha, beta_smh, beta_qqq, ar = (np.full(len(y), np.nan) for _ in range(4))
        # 估计只用 t-60 至 t-1；样本断档或因子共线时留空，不补造收益。
        for t in range(beta_window, len(y)):
            x_hist = factors[t-beta_window:t]
            y_hist = y[t-beta_window:t]
            if not (np.isfinite(x_hist).all() and np.isfinite(y_hist).all()):
                continue
            x = np.column_stack((np.ones(beta_window), x_hist))
            coef, _, rank, _ = np.linalg.lstsq(x, y_hist, rcond=None)
            if rank != 3:
                continue
            alpha[t], beta_smh[t], beta_qqq[t] = coef
            ar[t] = y[t] - np.r_[1.0, factors[t]] @ coef
        frame["alpha"], frame["beta_smh"], frame["beta_qqq"], frame["ar"] = alpha, beta_smh, beta_qqq, ar
        frame["ma5"] = close.rolling(5).mean()
        frame["ma20"] = close.rolling(20).mean()
        frame["ma5_above_ma20"] = frame["ma5"].gt(frame["ma20"])
        frame["dist_ma20"] = close / frame["ma20"] - 1
        frame["ma_ratio"] = frame["ma5"] / frame["ma20"] - 1
        frame["volatility20"] = frame["ret"].rolling(20).std(ddof=0)
        # Wilder RSI 从首 14 日变动的简单均值起算，之后递归；缺口重新预热。
        rsi = np.full(len(frame), np.nan)
        gains: list[float] = []
        losses: list[float] = []
        gain = loss = 0.0
        for i, change in enumerate(close.diff().to_numpy(dtype=float)):
            if not np.isfinite(change):
                gains.clear()
                losses.clear()
                continue
            up, down = max(change, 0.0), max(-change, 0.0)
            if len(gains) < 14:
                gains.append(up)
                losses.append(down)
                if len(gains) < 14:
                    continue
                gain, loss = float(np.mean(gains)), float(np.mean(losses))
            else:
                gain, loss = (13 * gain + up) / 14, (13 * loss + down) / 14
            rsi[i] = 100 * gain / (gain + loss) if gain + loss > 0 else 50
        frame["rsi14"] = rsi
        result.append(frame.reset_index())
    return pd.concat(result, ignore_index=True).sort_values(["date", "symbol"]).reset_index(drop=True)


def session_for_timestamp(timestamp: pd.Timestamp, sessions: pd.DatetimeIndex) -> pd.Timestamp:
    """盘中与盘后均顺延到下一个交易日；盘前归属当天。"""
    local = timestamp.tz_convert("America/New_York")
    day = local.tz_localize(None).normalize()
    at = sessions.searchsorted(day)
    if at < len(sessions) and sessions[at] == day and (local.hour, local.minute) >= (9, 30):
        at += 1
    return sessions[at] if at < len(sessions) else pd.NaT


def merge_scores(events: pd.DataFrame, scores: pd.DataFrame) -> pd.DataFrame:
    joined = scores.merge(events, on=["cluster_id", "symbol"], validate="many_to_one")
    joined = joined.loc[joined["symbol"].isin(SYMBOLS)].copy()
    joined["published_at"] = pd.to_datetime(joined["published_ts_utc"], unit="s", utc=True)
    if "members_latest_ts_utc" in joined:
        latest = pd.to_datetime(joined["members_latest_ts_utc"], unit="s", utc=True)
        joined["published_at"] = joined["published_at"].where(~latest.gt(joined["published_at"]), latest)
    joined["score_at"] = pd.to_datetime(joined["scored_at"], format="mixed", utc=True, errors="coerce")
    joined["origin_date"] = pd.to_datetime(joined["trade_session_date"]).dt.normalize()
    return joined


def calendar_calibration(joined: pd.DataFrame) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for cid, group in joined.groupby("cluster_id", sort=True):
        if len(group) < 2:
            continue
        rows.append({
            "cluster_id": cid, "symbol": group["symbol"].iloc[0],
            "event_date": group["origin_date"].iloc[0].date().isoformat(),
            "headline": group["representative_headline"].iloc[0],
            "scores": {str(row.model_name): float(row.sentiment) for row in group.itertuples()},
        })
    return rows


def aggregate_signals(joined: pd.DataFrame, sessions: pd.DatetimeIndex, *, clock: Clock,
                      min_pairs: int = 5) -> pd.DataFrame:
    output = ["cluster_id", "symbol", "signal_date", "study_date", "sentiment", "weight", "buzz_count",
              "dispersion_within", "category", "negative_export", "calibration_pairs_used"]
    if clock not in ("replay", "scored"):
        raise ValueError(f"未知时钟: {clock}")
    if min_pairs < 1:
        raise ValueError("min_pairs 必须为正整数")
    groups: list[tuple[pd.Timestamp, pd.Timestamp, str, pd.DataFrame]] = []
    calibrators: list[tuple[pd.Timestamp, str, str, str, float]] = []
    for cid, group in joined.groupby("cluster_id", sort=True):
        group = group.sort_values("model_name")
        anchor = group["origin_date"].iloc[0]
        if pd.isna(anchor) or anchor not in sessions:
            continue
        publication = group["published_at"].iloc[0]
        if pd.isna(publication):
            continue
        if clock == "scored":
            group = group.loc[group["score_at"].notna()]
            timestamps = group["score_at"].clip(lower=publication)
        else:
            timestamps = pd.Series(publication, index=group.index)
        for a, b in combinations(group.itertuples(), 2):
            calibrators.append((max(timestamps.at[a.Index], timestamps.at[b.Index]), cid, str(a.model_name),
                                str(b.model_name), float(a.sentiment - b.sentiment)))
        qualified = timestamps.loc[group["is_retrospective"].eq(0)]
        if qualified.empty:
            continue
        signal_date = session_for_timestamp(qualified.min(), sessions)
        anchor_at = sessions.get_loc(anchor) + int(group["session_bucket"].iloc[0] == "INTRADAY")
        if pd.isna(signal_date) or anchor_at >= len(sessions):
            continue
        # 即使来源时间戳与桶标记略有冲突，盘中标签也不得提前到 t 日。
        signal_date = max(signal_date, sessions[anchor_at])
        study_date = anchor if clock == "replay" else signal_date
        if clock == "scored":
            # 首次能交易时锁定该事件，用开盘前实际可见的模型，不等待未知未来评分。
            ready = (signal_date + pd.Timedelta(hours=9, minutes=30)).tz_localize("America/New_York")
            group = group.loc[timestamps.lt(ready)]
        else:
            ready = publication
        groups.append((ready, study_date, cid, group.assign(_signal_date=signal_date)))
    rows: list[tuple[object, ...]] = []
    for ready, study_date, cid, group in groups:
        retained = group.loc[group["is_retrospective"].eq(0)]
        if retained.empty:
            continue
        residuals: dict[tuple[str, str], list[float]] = {}
        for known_at, hist_id, left, right, diff in calibrators:
            # 只比较同一事件上的模型打分，避免把股票/题材差异误当模型偏差。
            if hist_id != cid and known_at < ready:
                residuals.setdefault((left, right), []).append(diff)
        edges = {pair: diffs for pair, diffs in residuals.items() if len(diffs) >= min_pairs}
        names = sorted({name for edge in edges for name in edge})
        bias: dict[str, float] = {}
        if edges:
            positions = {name: at for at, name in enumerate(names)}
            design = np.zeros((len(edges), len(names)))
            target = np.empty(len(edges))
            for row, ((left, right), diffs) in enumerate(edges.items()):
                scale = np.sqrt(len(diffs))
                design[row, positions[left]], design[row, positions[right]] = scale, -scale
                target[row] = np.mean(diffs) * scale
            # 最小范数使各连通分量零均值，维持原始情绪量纲；不估不稳定的斜率。
            bias = dict(zip(names, np.linalg.lstsq(design, target, rcond=None)[0], strict=True))
        adjusted = (retained["sentiment"] - retained["model_name"].map(bias).fillna(0.0)).clip(-1, 1)
        sentiment = float(adjusted.mean())
        novelty = float(retained["novelty"].mean())
        buzz = int(retained["buzz_count"].iloc[0])
        weight = novelty * np.log1p(buzz) * TIER_WEIGHTS.get(retained["source_tier"].iloc[0], 1.0)
        category = str(retained["category"].mode().iloc[0])
        rows.append((cid, retained["symbol"].iloc[0], retained["_signal_date"].iloc[0], study_date, sentiment,
                     weight, buzz, float(adjusted.std(ddof=0)), category,
                     category == "EXPORT_REGULATION" and sentiment < 0 and weight > 0,
                     sum(map(len, edges.values()))))
    return pd.DataFrame(rows, columns=output)


def build_timeline(prices: pd.DataFrame, signals: pd.DataFrame, *, min_event_days: int = 15
                   ) -> tuple[pd.DataFrame, pd.DataFrame]:
    timelines: list[pd.DataFrame] = []
    extremes: list[pd.DataFrame] = []
    for symbol, group in prices.groupby("symbol", sort=False):
        daily = group.set_index("date").sort_index().copy()
        news = signals.loc[signals["symbol"].eq(symbol) & signals["weight"].gt(0)].copy()
        news["pulse"] = news["sentiment"] * news["weight"]
        news["second"] = news["weight"] * (news["sentiment"]**2 + news["dispersion_within"]**2)
        by_date = news.groupby("signal_date")
        totals = by_date[["pulse", "weight", "second", "buzz_count"]].sum().reindex(daily.index).astype(float).fillna(0)
        daily["event_count"] = by_date.size().reindex(daily.index, fill_value=0).astype(int)
        daily["negative_export"] = by_date["negative_export"].sum().reindex(daily.index, fill_value=0).gt(0)
        daily["sentiment_pulse"] = totals["pulse"]
        weight = totals["weight"].replace(0, np.nan)
        daily["dispersion"] = np.sqrt((totals["second"] / weight - (totals["pulse"] / weight)**2).clip(lower=0)).fillna(0)
        daily["buzz_count"] = totals["buzz_count"]
        base = daily["buzz_count"].shift().rolling(20, min_periods=5)
        daily["buzz_zscore"] = ((daily["buzz_count"] - base.mean()) / base.std(ddof=0).replace(0, np.nan)).fillna(0)
        state, decay = 0.0, 2 ** (-1 / 3)
        shocks: list[float] = []
        for pulse in daily["sentiment_pulse"]:
            state = decay * state + float(pulse)
            shocks.append(state)
        daily["sentiment_shock_hl3"] = shocks
        # 只在事件日更新每股分位数；当日冲击不能定义自己的极端门槛。
        previous = daily.loc[daily["event_count"].gt(0), "sentiment_pulse"].shift().expanding(min_periods=min_event_days)
        daily["extreme_q10"] = previous.quantile(0.1)
        daily["extreme_q90"] = previous.quantile(0.9)
        daily["extreme_pos"] = daily["sentiment_pulse"].gt(daily["extreme_q90"].clip(lower=0))
        daily["extreme_neg"] = daily["sentiment_pulse"].lt(daily["extreme_q10"].clip(upper=0))
        # 极端事件由可用信号日触发，不把来自后一天的多条新闻归到更早的经济日。
        for label in ("EXTREME_POS", "EXTREME_NEG"):
            mask = daily[label.lower()]
            extremes.append(pd.DataFrame({"symbol": symbol, "study_date": daily.index[mask], "category": label}))
        timelines.append(daily.reset_index())
    base_events = news_events(signals)
    return (pd.concat(timelines, ignore_index=True).sort_values(["date", "symbol"]).reset_index(drop=True),
            pd.concat([base_events, *extremes], ignore_index=True).drop_duplicates())


def news_events(signals: pd.DataFrame) -> pd.DataFrame:
    active = signals.loc[signals["weight"].gt(0)]
    cols = ["symbol", "study_date", "category"]
    negative = active.loc[active["negative_export"].eq(True), cols].assign(category="NEGATIVE_EXPORT_REGULATION")
    return pd.concat([active[cols], negative], ignore_index=True).drop_duplicates()
