"""按交易日处理横截面依赖、风控反事实与样本外预测。"""

from __future__ import annotations

from math import sqrt
from typing import Any

import numpy as np
import pandas as pd
from lightgbm import LGBMRegressor
from scipy.stats import t as student_t
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from statsmodels.stats.multitest import multipletests

from .panel_timeline import SYMBOLS

WINDOWS = {"pre_5_0": (-5, 0), "d0": (0, 0), "post_1_5": (1, 5),
           "post_1_10": (1, 10), "post_6_10": (6, 10)}
STRATEGIES = ("Baseline Tech", "Veto A", "Veto B", "Combined A+B")
TECH = ["ma_ratio", "rsi14", "dist_ma20", "ret", "volatility20"]
SENTIMENT = ["sentiment_shock_hl3", "buzz_zscore", "dispersion"]
NOTIONAL = 10_000.0
SIDE_FEE = 18.0


def holm(rows: list[dict[str, Any]]) -> None:
    valid = [row for row in rows if row["p"] is not None]
    if valid:
        corrected = multipletests([row["p"] for row in valid], method="holm")[1]
        for row, p in zip(valid, corrected, strict=True):
            row["p_holm"] = float(p)


def block_draws(n_days: int, block: int, draws: int, seed: int) -> np.ndarray:
    if min(n_days, block, draws) < 1:
        raise ValueError("交易日、区块大小、重抽次数均须为正")
    block = min(block, n_days)
    starts = np.random.default_rng(seed).integers(n_days, size=(draws, (n_days + block - 1) // block))
    return ((starts[:, :, None] + np.arange(block)) % n_days).reshape(draws, -1)[:, :n_days]


def event_study(panel: pd.DataFrame, events: pd.DataFrame, *, draws: int = 2000, block: int = 10,
                seed: int = 124) -> list[dict[str, Any]]:
    ar = panel.pivot(index="date", columns="symbol", values="ar").sort_index()
    sampled_days = block_draws(len(ar), block, draws, seed)
    lookup = {day: at for at, day in enumerate(ar.index)}
    matrix = ar.to_numpy(dtype=float)
    columns = {symbol: at for at, symbol in enumerate(ar.columns)}
    categories = sorted(set(events["category"]) | {"EXPORT_REGULATION", "NEGATIVE_EXPORT_REGULATION",
                                                  "EXTREME_POS", "EXTREME_NEG"})
    records: list[dict[str, Any]] = []
    for row in events.drop_duplicates(["symbol", "study_date", "category"]).itertuples():
        at = lookup.get(row.study_date)
        if at is None or row.symbol not in columns:
            continue
        data: dict[str, Any] = {"date": at, "category": row.category, "symbol": row.symbol}
        for key, (left, right) in WINDOWS.items():
            if at + left < 0 or at + right >= len(ar):
                continue
            values = matrix[at + left:at + right + 1, columns[row.symbol]]
            if np.isfinite(values).all():
                data[key] = float(values.sum())
        records.append(data)
    samples = pd.DataFrame(records, columns=["date", "category", "symbol", *WINDOWS])
    rows: list[dict[str, Any]] = []
    for scope in ("All-6", "Leave-NVDA-Out", *SYMBOLS):
        subset = samples if scope == "All-6" else samples.loc[
            samples["symbol"].ne("NVDA") if scope == "Leave-NVDA-Out" else samples["symbol"].eq(scope)]
        family: list[dict[str, Any]] = []
        for category in categories:
            group = subset.loc[subset["category"].eq(category)]
            for window in WINDOWS:
                known = group.loc[group[window].notna(), ["date", window, "symbol"]]
                row: dict[str, Any] = {"scope": scope, "category": category, "window": window,
                                       "n_events": len(known), "n_dates": known["date"].nunique(),
                                       "n_symbols": known["symbol"].nunique(),
                                       "occupied_blocks": (known["date"] // block).nunique(),
                                       "mean_car": float(known[window].mean()) if len(known) else None,
                                       "ci_low": None, "ci_high": None, "p": None, "p_holm": None,
                                       "usable_draws": 0}
                if row["n_dates"] >= 3 and row["occupied_blocks"] >= 3:
                    # 同一日期所有股票作为一个整体进入重抽；按事件等权，以重抽后的事件数重新归一。
                    agg = known.groupby("date")[window].agg(["sum", "size"]).reindex(range(len(ar)), fill_value=0)
                    count = agg["size"].to_numpy()[sampled_days].sum(axis=1)
                    valid = count > 0
                    values = agg["sum"].to_numpy()[sampled_days[valid]].sum(axis=1) / count[valid]
                    row["usable_draws"] = int(valid.sum())
                    if len(values) >= min(draws, max(20, draws // 2)):
                        lo, hi = np.quantile(values, [0.025, 0.975])
                        centered = values - row["mean_car"]
                        p = (1 + np.count_nonzero(np.abs(centered) >= abs(row["mean_car"]))) / (len(values) + 1)
                        row.update(ci_low=float(lo), ci_high=float(hi), p=float(p))
                family.append(row)
        # 各视角内对全部可检验类别和窗口一起校正，未达到样本门槛的不报告 p 值。
        holm(family)
        rows.extend(family)
    return rows


def _trade_metrics(trades: list[dict[str, Any]], rejected: list[dict[str, Any]], pnl: np.ndarray,
                   capital: float) -> dict[str, Any]:
    returns = np.asarray([item["net_return"] for item in trades], dtype=float)
    denied = np.asarray([item["net_return"] for item in rejected], dtype=float)
    nav = np.r_[capital, capital + np.cumsum(pnl)]
    daily_returns = pnl / nav[:-1] if np.all(nav[:-1] > 0) else np.zeros(0)
    sigma = np.std(daily_returns, ddof=1) if len(daily_returns) > 1 else 0.0
    wins, losses = returns[returns > 0], returns[returns < 0]
    return {"trades": len(trades), "net_return_sum": float(returns.sum()), "net_pnl_usd": float(returns.sum() * NOTIONAL),
            "mean_net_return": float(returns.mean()) if len(returns) else None,
            "win_rate": float((returns > 0).mean()) if len(returns) else None,
            "max_drawdown": float(np.max(1 - nav / np.maximum.accumulate(nav))),
            "sharpe": float(sqrt(252) * daily_returns.mean() / sigma) if sigma > 0 else None,
            "win_loss_ratio": float(wins.mean() / abs(losses.mean())) if len(wins) and len(losses) else None,
            "rejected_count": len(denied), "rejected_mean_net_return": float(denied.mean()) if len(denied) else None,
            "rejected_win_rate": float((denied > 0).mean()) if len(denied) else None}


def veto_backtest(panel: pd.DataFrame, horizons: tuple[int, ...] = (5, 10)) -> list[dict[str, Any]]:
    sessions = pd.DatetimeIndex(sorted(panel["date"].unique()))
    rows: list[dict[str, Any]] = []
    for h in horizons:
        for strategy in STRATEGIES:
            all_trades: list[dict[str, Any]] = []
            all_rejected: list[dict[str, Any]] = []
            portfolio = np.zeros(len(sessions))
            details: list[dict[str, Any]] = []
            for symbol, group in panel.groupby("symbol", sort=False):
                frame = group.set_index("date").reindex(sessions)
                panic = (frame["negative_export"] | frame["extreme_neg"]).rolling(3, min_periods=1).max().eq(1)
                overheat = frame["extreme_pos"] & (frame["rsi14"].ge(65) | frame["dist_ma20"].gt(0.05))
                opens = frame["adj_open"].to_numpy(dtype=float)
                closes = frame["adj_close"].to_numpy(dtype=float)
                candidates = np.flatnonzero(frame["ma5_above_ma20"].eq(True).to_numpy())
                pnl = np.zeros(len(frame))
                trades: list[dict[str, Any]] = []
                rejected: list[dict[str, Any]] = []
                next_entry = 0
                for at in candidates:
                    entry, exit_at = at + 1, at + h
                    if entry < next_entry or exit_at >= len(frame):
                        continue
                    if not (np.isfinite(opens[entry]) and np.isfinite(closes[entry:exit_at + 1]).all()):
                        continue
                    net = float(closes[exit_at] / opens[entry] - 1 - 2 * SIDE_FEE / NOTIONAL)
                    trade = {"symbol": symbol, "signal_date": sessions[at].date().isoformat(),
                             "entry_date": sessions[entry].date().isoformat(), "exit_date": sessions[exit_at].date().isoformat(),
                             "net_return": net}
                    veto_a = bool(panic.iloc[at]) and strategy in ("Veto A", "Combined A+B")
                    veto_b = bool(overheat.iloc[at]) and strategy in ("Veto B", "Combined A+B")
                    if veto_a or veto_b:
                        # 被否决不占用本金，因此反事实之间可能重叠；保留日期与原因供复核。
                        rejected.append({**trade, "reason": "A+B" if veto_a and veto_b else "A" if veto_a else "B"})
                        continue
                    trades.append(trade)
                    next_entry = exit_at + 1
                    # 固定名义本金，每日盯市并分别在入场/出场扣佣，避免只计平仓日回撤。
                    pnl[entry:exit_at + 1] += np.diff(np.r_[opens[entry], closes[entry:exit_at + 1]]) * (NOTIONAL / opens[entry])
                    pnl[entry] -= SIDE_FEE
                    pnl[exit_at] -= SIDE_FEE
                portfolio += pnl
                all_trades.extend(trades)
                all_rejected.extend(rejected)
                details.append({"symbol": symbol, **_trade_metrics(trades, rejected, pnl, NOTIONAL)})
            rows.append({"horizon": h, "strategy": strategy,
                         **_trade_metrics(all_trades, all_rejected, portfolio, len(details) * NOTIONAL),
                         "by_symbol": details, "executed_trades": all_trades, "rejected_trades": all_rejected})
    return rows


def forward_panel(panel: pd.DataFrame, h: int) -> pd.DataFrame:
    parts: list[pd.DataFrame] = []
    for _, frame in panel.groupby("symbol", sort=False):
        frame = frame.sort_values("date").copy()
        frame["target"] = frame["ar"].rolling(h).sum().shift(-h)
        frame["target_end"] = frame["date"].shift(-h)
        parts.append(frame)
    return pd.concat(parts, ignore_index=True).sort_values(["date", "symbol"])


def local_projections(panel: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    sessions = pd.DatetimeIndex(sorted(panel["date"].unique()))
    features = ["sentiment_shock_hl3", *TECH]
    for h in range(1, 11):
        sample = forward_panel(panel, h).dropna(subset=[*features, "target"])
        cols = [*features, "target"]
        centered = sample[cols] - sample.groupby("symbol")[cols].transform("mean")
        x = centered[features].to_numpy(dtype=float)
        y = centered["target"].to_numpy(dtype=float)
        n_dates = sample["date"].nunique()
        row: dict[str, Any] = {"horizon": h, "n": len(sample), "n_dates": n_dates, "coef": None,
                               "se": None, "ci_low": None, "ci_high": None, "p": None, "p_holm": None,
                               "hac_lags": h}
        if n_dates > max(15, h) and np.linalg.matrix_rank(x) == x.shape[1]:
            coef = np.linalg.lstsq(x, y, rcond=None)[0]
            score = x * (y - x @ coef)[:, None]
            # 先按日汇总各股分数再做 Bartlett HAC，同时容纳同日共振与 h 日标签重叠。
            daily = pd.DataFrame(score).groupby(sample["date"].to_numpy()).sum()
            g = daily.reindex(sessions[sessions.get_loc(sample["date"].min()):
                                      sessions.get_loc(sample["date"].max()) + 1], fill_value=0).to_numpy()
            meat = g.T @ g
            for lag in range(1, h + 1):
                cross = g[lag:].T @ g[:-lag]
                meat += (1 - lag / (h + 1)) * (cross + cross.T)
            bread = np.linalg.pinv(x.T @ x, hermitian=True)
            dof = len(x) - x.shape[1] - sample["symbol"].nunique()
            variance = float((bread @ meat @ bread)[0, 0]) * n_dates / (n_dates - 1) * (len(x) - 1) / dof
            if variance > 0:
                se = sqrt(variance)
                crit = student_t.ppf(0.975, n_dates - 1)
                row.update(coef=float(coef[0]), se=se, ci_low=float(coef[0] - crit * se),
                           ci_high=float(coef[0] + crit * se),
                           p=float(2 * student_t.sf(abs(coef[0] / se), n_dates - 1)))
            else:
                row.update(coef=float(coef[0]))
        rows.append(row)
    holm(rows)
    return rows


def _corr(a: pd.Series, b: pd.Series, *, rank: bool = False) -> float | None:
    if len(a) < 3 or a.nunique() < 2 or b.nunique() < 2:
        return None
    return float(a.rank().corr(b.rank()) if rank else a.corr(b))


def _fit(name: str, train: pd.DataFrame, test: pd.DataFrame, features: list[str]) -> np.ndarray:
    model = (make_pipeline(StandardScaler(), Ridge(alpha=10)) if name == "Ridge" else
             LGBMRegressor(n_estimators=70, learning_rate=0.05, max_depth=2, num_leaves=4,
                           min_child_samples=20, verbosity=-1, random_state=17, n_jobs=1))
    model.fit(train[features], train["target"])
    return np.asarray(model.predict(test[features]), dtype=float)


def walk_forward(panel: pd.DataFrame, *, horizons: tuple[int, ...] = (1, 5, 10),
                 min_train_days: int = 60, refit_days: int = 5) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    all_days = pd.DatetimeIndex(sorted(panel["date"].unique()))
    features = TECH + SENTIMENT
    variants = [(name, variant, cols) for name in ("Ridge", "LightGBM") for variant, cols in
                (("Tech-Only", TECH), ("Tech+Sentiment", features))]
    for h in horizons:
        sample = forward_panel(panel, h).dropna(subset=[*features, "target"])
        predictions: dict[tuple[str, str], list[pd.DataFrame]] = {(name, variant): [] for name, variant, _ in variants}
        folds: list[dict[str, Any]] = []
        for start in range(0, len(all_days), refit_days):
            asof = all_days[start]
            # 首个测试日开盘前锁定模型，训练标签最迟于前一交易日收盘成熟。
            train = sample.loc[sample["target_end"].lt(asof)]
            if train["date"].nunique() < min_train_days:
                continue
            test = sample.loc[sample["date"].isin(all_days[start:start + refit_days])]
            if test.empty:
                continue
            folds.append({"first_test_date": asof.date().isoformat(),
                          "last_train_label_end": train["target_end"].max().date().isoformat(),
                          "n_train": len(train), "n_test": len(test)})
            for name, variant, cols in variants:
                p = _fit(name, train, test, cols)
                predictions[name, variant].append(test[["date", "symbol", "target"]].assign(prediction=p))
        for (name, variant), parts in predictions.items():
            row: dict[str, Any] = {"horizon": h, "model": name, "features": variant, "n": 0, "n_dates": 0,
                                   "ic": None, "rank_ic": None, "pooled_ic": None, "pooled_rank_ic": None,
                                   "direction_accuracy": None, "ic_dates": 0, "folds": folds}
            if parts:
                result = pd.concat(parts, ignore_index=True)
                target, pred = result["target"], result["prediction"]
                daily = [(_corr(g["target"], g["prediction"]), _corr(g["target"], g["prediction"], rank=True))
                         for _, g in result.groupby("date")]
                linear, rank = ([values[i] for values in daily if values[i] is not None] for i in range(2))
                row.update(n=len(result), n_dates=result["date"].nunique(), ic_dates=len(linear),
                           ic=float(np.mean(linear)) if linear else None, rank_ic=float(np.mean(rank)) if rank else None,
                           pooled_ic=_corr(target, pred), pooled_rank_ic=_corr(target, pred, rank=True),
                           direction_accuracy=float((np.sign(target) == np.sign(pred)).mean()))
            output.append(row)
    return output
