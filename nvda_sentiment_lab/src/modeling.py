"""按交易日对齐的统计模型和严格标签到期的样本外验证。"""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np
import pandas as pd
import statsmodels.api as sm
from statsmodels.tools.sm_exceptions import InfeasibleTestError
from statsmodels.tsa.stattools import grangercausalitytests
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

HORIZONS = (1, 3, 5, 10)
FEATURES = ("sentiment_shock", "buzz_zscore", "dispersion", "rsi14", "momentum20", "ma20_deviation", "ar", "ar_lag1")
ROUND_TRIP_COST = 2 * 18 / 10_000


def market_features(prices: pd.DataFrame, window: int = 60) -> tuple[pd.DataFrame, dict[str, object]]:
    source = prices.assign(trade_date=pd.to_datetime(prices["trade_date"]))
    nvda = source.loc[source["symbol"].eq("NVDA")].set_index("trade_date").sort_index()
    aligned = source.pivot(index="trade_date", columns="symbol", values="adj_close").reindex(nvda.index)
    if nvda.empty or not {"NVDA", "SMH", "QQQ"}.issubset(aligned.columns):
        raise ValueError("价格表必须包含 NVDA、SMH 和 QQQ 日线")
    log_returns = np.log(aligned[["NVDA", "SMH", "QQQ"]].where(aligned.gt(0))).diff()
    y = log_returns["NVDA"].to_numpy(dtype=float)
    x = np.column_stack([np.ones(len(log_returns)), log_returns[["SMH", "QQQ"]].to_numpy(dtype=float)])
    params = np.full((len(log_returns), 3), np.nan)
    for i in range(window, len(log_returns)):
        xx, yy = x[i - window:i], y[i - window:i]
        # 只估计截至 T-1 的连续 60 个交易日；缺基准日或共线时不冒充可用样本。
        if np.isfinite(xx).all() and np.isfinite(yy).all() and np.linalg.matrix_rank(xx) == 3:
            params[i] = np.linalg.lstsq(xx, yy, rcond=None)[0]
    finite = np.isfinite(x).all(axis=1) & np.isfinite(y)
    xx, yy = x[finite], y[finite]
    reference: dict[str, object] = {"n": int(finite.sum()), "coefficients": None, "r2": None}
    if len(yy) > 3 and np.linalg.matrix_rank(xx) == 3:
        fit = sm.OLS(yy, xx).fit()
        reference.update(coefficients=dict(zip(("alpha", "beta_smh", "beta_qqq"), fit.params, strict=True)), r2=fit.rsquared)
    out = pd.DataFrame(params, columns=["alpha", "beta_smh", "beta_qqq"], index=nvda.index)
    out["ar"] = y - np.einsum("ij,ij->i", params, x)
    out["ar_lag1"] = out["ar"].shift()
    out["nvda_return"] = y
    out["close"] = nvda["close"]
    out["cum_ar"] = out["ar"].cumsum()
    open_price = nvda["open"].where(nvda["open"].gt(0))
    raw_close = nvda["close"].where(nvda["close"].gt(0))
    out["gap"] = np.log(open_price / raw_close.shift())
    out["adjusted_open"] = open_price * aligned["NVDA"] / raw_close
    out["adjusted_close"] = aligned["NVDA"]
    ratio = nvda["high"].where(nvda["high"].ge(nvda["low"])) / nvda["low"].where(nvda["low"].gt(0))
    out["parkinson"] = np.log(ratio) / np.sqrt(4 * np.log(2))
    close = aligned["NVDA"]
    delta = close.diff()
    gains = delta.clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    losses = (-delta).clip(lower=0).ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    total = gains + losses
    out["rsi14"] = (100 * gains / total.where(total.gt(0))).mask(total.eq(0), 50.0)
    out["momentum20"] = close / close.shift(20) - 1
    out["ma20_deviation"] = close / close.rolling(20).mean() - 1
    return out, reference


def future_outcome(series: pd.Series, horizon: int, mean: bool = False) -> pd.Series:
    block = pd.concat([series.shift(-offset) for offset in range(1, horizon + 1)], axis=1)
    return block.sum(axis=1, min_count=horizon) / (horizon if mean else 1)


def _corr(a: pd.Series, b: pd.Series, *, rank: bool = False) -> float | None:
    pair = pd.concat([a, b], axis=1).dropna()
    if len(pair) < 3 or pair.iloc[:, 0].nunique() < 2 or pair.iloc[:, 1].nunique() < 2:
        return None
    if rank:
        pair = pair.rank()
    return float(pair.iloc[:, 0].corr(pair.iloc[:, 1]))


def lead_lag(signal: pd.Series, target: pd.Series) -> list[dict[str, object]]:
    # 正 k 表示 corr(S_t, AR_{t+k})；不对缺失日先 dropna 再移位。
    result: list[dict[str, object]] = []
    for lag in range(-5, 11):
        future = target.shift(-lag)
        result.append({"lag": lag, "correlation": _corr(signal, future), "n": int((signal.notna() & future.notna()).sum())})
    return result


def granger(signal: pd.Series, target: pd.Series, max_lag: int = 5) -> list[dict[str, object]]:
    joined = pd.DataFrame({"signal": signal, "target": target}).replace([np.inf, -np.inf], np.nan)
    valid = joined.notna().all(axis=1)
    # Granger 假设连续采样；不能把缺失日之前和之后当成相邻两天。
    runs = [part for _, part in joined.loc[valid].groupby((~valid).cumsum().loc[valid])]
    current = max(runs, key=len, default=joined.iloc[:0])
    output: list[dict[str, object]] = []
    for cause, effect in (("signal", "target"), ("target", "signal")):
        for lag in range(1, max_lag + 1):
            p_value: float | None = None
            if len(current) > 3 * lag + 2 and current.nunique().min() > 1:
                try:
                    fit = grangercausalitytests(current[[effect, cause]], [lag])
                    p_value = float(fit[lag][0]["ssr_ftest"][1])
                except (ValueError, InfeasibleTestError, np.linalg.LinAlgError):
                    pass
            output.append({"direction": f"{cause}_to_{effect}", "lag": lag, "p_value": p_value, "n": len(current)})
    return output


def event_study(
    ar: pd.Series, events: pd.DataFrame, shock: pd.Series, *, n_boot: int = 750, seed: int = 42,
) -> dict[str, list[dict[str, object]]]:
    rng = np.random.default_rng(seed)
    groups: dict[str, pd.DatetimeIndex] = {
        str(category): pd.DatetimeIndex(rows["trade_session_date"]).unique().sort_values()
        for category, rows in events.groupby("category")
    }
    prior = shock.shift().expanding(min_periods=30)
    # 极端阈值用先前交易日分位点；避免事后按全样本排名选择事件。
    groups["POSITIVE_TOP_10"] = shock.index[(shock > 0) & (shock >= prior.quantile(0.9))]
    groups["NEGATIVE_BOTTOM_10"] = shock.index[(shock < 0) & (shock <= prior.quantile(0.1))]
    offsets = np.arange(-5, 11)
    values = ar.to_numpy(dtype=float)
    result: dict[str, list[dict[str, object]]] = {}
    for name, dates in groups.items():
        centers = ar.index.get_indexer(dates)
        centers = centers[(centers >= 5) & (centers + 10 < len(ar))]
        windows = values[centers[:, None] + offsets] if len(centers) else np.empty((0, len(offsets)))
        complete = np.isfinite(windows).all(axis=1)
        centers, windows = centers[complete], windows[complete]
        paths = windows.cumsum(axis=1)
        avg = paths.mean(axis=0) if len(paths) else [None] * len(offsets)
        low: Iterable[float | None] = [None] * len(offsets)
        high: Iterable[float | None] = [None] * len(offsets)
        # 相同类别同日仅计一次；相邻重叠窗口通过 16 日交易时间区块做配对 Bootstrap。
        block_labels = centers // len(offsets)
        blocks = [paths[block_labels == key] for key in np.unique(block_labels)]
        if len(blocks) >= 2:
            sampled = rng.integers(0, len(blocks), size=(n_boot, len(blocks)))
            totals = np.asarray([block.sum(axis=0) for block in blocks])
            sizes = np.asarray([len(block) for block in blocks])
            distribution = totals[sampled].sum(axis=1) / sizes[sampled].sum(axis=1)[:, None]
            low, high = np.quantile(distribution, [0.025, 0.975], axis=0)
        result[name] = [
            {"relative_day": int(day), "mean_car": val, "ci_low": lo, "ci_high": hi, "n": len(paths), "blocks": len(blocks)}
            for day, val, lo, hi in zip(offsets, avg, low, high, strict=True)
        ]
    return result


def _hac(y: pd.Series, x: pd.DataFrame, horizon: int) -> tuple[object | None, int]:
    data = pd.concat([y.rename("_y"), x], axis=1).replace([np.inf, -np.inf], np.nan)
    valid = data.notna().all(axis=1)
    # HAC 的滞后以连续交易日计数，不能在缺口处拼接时间轴。
    runs = [part for _, part in data.loc[valid].groupby((~valid).cumsum().loc[valid])]
    packed = max(runs, key=len, default=data.iloc[:0])
    design = sm.add_constant(packed.drop(columns="_y"), has_constant="add")
    n = len(packed)
    if n < max(20, design.shape[1] + 5) or np.linalg.matrix_rank(design.to_numpy()) < design.shape[1]:
        return None, n
    bandwidth = min(n - 1, max(horizon, int(4 * (n / 100) ** (2 / 9))))
    return sm.OLS(packed["_y"], design).fit(cov_type="HAC", cov_kwds={"maxlags": bandwidth, "use_correction": True}), n


def local_projections(frame: pd.DataFrame) -> list[dict[str, object]]:
    columns = ["sentiment_shock", "ar", "ar_lag1", "buzz_zscore"]
    result: list[dict[str, object]] = []
    for horizon in range(1, 11):
        fit, n = _hac(future_outcome(frame["ar"], horizon), frame[columns], horizon)
        row: dict[str, object] = {"horizon": horizon, "n": n, "coefficient": None, "ci_low": None, "ci_high": None, "p_value": None}
        if fit is not None:
            row["coefficient"] = float(fit.params["sentiment_shock"])
            row["ci_low"], row["ci_high"] = map(float, fit.conf_int().loc["sentiment_shock"])
            row["p_value"] = float(fit.pvalues["sentiment_shock"])
        result.append(row)
    return result


def volatility_tests(frame: pd.DataFrame) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for name, realized in (("parkinson", frame["parkinson"]), ("abs_return", frame["nvda_return"].abs())):
        factors = frame[["buzz_zscore", "dispersion"]].assign(lagged_vol=realized)
        for horizon in (1, 5):
            y = future_outcome(realized, horizon, mean=True)
            fit, n = _hac(y, factors, horizon)
            row: dict[str, object] = {"target": name, "horizon": horizon, "n": n, "delta_r2": None, "buzz_p": None,
                                      "dispersion_p": None, "joint_p": None}
            if fit is not None:
                baseline = sm.OLS(fit.model.endog, fit.model.exog[:, [0, 3]]).fit()
                row.update(delta_r2=float(fit.rsquared - baseline.rsquared),
                           buzz_p=float(fit.pvalues["buzz_zscore"]), dispersion_p=float(fit.pvalues["dispersion"]),
                           joint_p=float(fit.wald_test("buzz_zscore = 0, dispersion = 0", scalar=True).pvalue))
            result.append(row)
    return result


def _strategy(prediction: pd.DataFrame, horizon: int) -> dict[str, object]:
    # 信号在 T 收盘后，实际模拟 T+1 开盘至 T+h 收盘；按日历隔离不重叠仓位。
    chosen: list[int] = []
    next_origin = -1
    for i, position in enumerate(prediction["position"]):
        if position >= next_origin:
            chosen.append(i)
            next_origin = int(position) + horizon
    selected = prediction.iloc[chosen]
    direction = np.sign(selected["forecast"])
    actual = selected["trade_return"]
    signed_pnl = direction * actual - ROUND_TRIP_COST * direction.ne(0)
    long_pnl = np.where(direction > 0, actual - ROUND_TRIP_COST, 0.0)
    return {"trade_windows": len(selected), "long_short_trades": int(direction.ne(0).sum()),
            "long_only_trades": int(direction.gt(0).sum()),
            "long_short_net": float(signed_pnl.sum()) if len(selected) else None,
            "long_only_net": float(long_pnl.sum()) if len(selected) else None}


def walk_forward(frame: pd.DataFrame, *, min_train: int = 65, refit_every: int = 5) -> list[dict[str, object]]:
    from lightgbm import LGBMRegressor

    output: list[dict[str, object]] = []
    x = frame[list(FEATURES)].replace([np.inf, -np.inf], np.nan)
    valid_x = x.notna().all(axis=1).to_numpy()
    positions = np.arange(len(frame))
    for horizon in HORIZONS:
        y = future_outcome(frame["ar"], horizon)
        # 分别对入场开盘和出场收盘做同口径复权，避免拆股/分红制造虚假摩擦。
        trade_return = frame["adjusted_close"].shift(-horizon) / frame["adjusted_open"].shift(-1) - 1
        predictions: dict[str, list[dict[str, object]]] = {"ridge": [], "lightgbm": []}
        for origin in range(min_train, len(frame), refit_every):
            # 训练标签最早在 origin 收盘全部结算；不能用滚动标签穿越预测时点。
            train_rows = positions[(positions + horizon <= origin) & valid_x & y.notna().to_numpy()]
            test_rows = positions[(positions >= origin) & (positions < origin + refit_every) & valid_x & y.notna().to_numpy()]
            if len(train_rows) < min_train or not len(test_rows):
                continue
            xt, yt, xv = x.iloc[train_rows], y.iloc[train_rows], x.iloc[test_rows]
            models = {
                "ridge": make_pipeline(StandardScaler(), Ridge(alpha=10.0)),
                "lightgbm": LGBMRegressor(max_depth=2, num_leaves=4, min_child_samples=15, n_estimators=40,
                                           learning_rate=0.05, reg_alpha=0.03, reg_lambda=2.0,
                                           random_state=42, n_jobs=1, verbosity=-1),
            }
            for name, model in models.items():
                model.fit(xt, yt)
                for row, prediction in zip(test_rows, model.predict(xv), strict=True):
                    predictions[name].append({"position": int(row), "date": frame.index[row].date().isoformat(),
                                              "forecast": float(prediction), "actual": float(y.iloc[row]),
                                              "trade_return": float(trade_return.iloc[row]),
                                              "last_training_label_position": int(train_rows[-1] + horizon)})
        for name, rows in predictions.items():
            scored = pd.DataFrame(rows, columns=["position", "date", "forecast", "actual", "trade_return", "last_training_label_position"])
            output.append({"model": name, "horizon": horizon, "n": len(scored),
                           "ic": _corr(scored["forecast"], scored["actual"]),
                           "rank_ic": _corr(scored["forecast"], scored["actual"], rank=True),
                           "direction_accuracy": float(np.sign(scored["forecast"]).eq(np.sign(scored["actual"])).mean()) if len(scored) else None,
                           **_strategy(scored.dropna(subset=["trade_return"]), horizon), "predictions": rows})
    return output
