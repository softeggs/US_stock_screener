"""多策略组合合并器：跨策略排名归一打分 + 退出信号来源投影（防幽灵平仓）。

纯函数实现，确保历史回测与实时模拟复用同一套合并语义。
"""

from __future__ import annotations

from typing import Mapping, Sequence

import numpy as np

_NEUTRAL_NORM = 0.5


def project_exit_mask(entries: np.ndarray, exits: np.ndarray, max_hold_bars: int) -> np.ndarray:
    """将单个子策略的 exit 限制在其自身 entry 后的持仓窗口内，防止误平其他策略仓位。"""
    entry_bool = np.asarray(entries, dtype=bool)
    exit_bool = np.asarray(exits, dtype=bool)
    if entry_bool.shape != exit_bool.shape:
        raise ValueError('entries 与 exits 形状必须一致')
    n = entry_bool.shape[0]
    hold = np.zeros_like(entry_bool, dtype=bool)
    limit = max(1, int(max_hold_bars))
    for i in range(n):
        if entry_bool[i]:
            end = min(n, i + limit + 1)
            hold[i:end] = True
    return exit_bool & hold


def merge_strategy_signals(
    entries_list: Sequence[np.ndarray],
    exits_list: Sequence[np.ndarray],
    scores_list: Sequence[np.ndarray],
    weights: Sequence[float],
    *,
    mode: str = 'union',
    min_confirm: int = 1,
    max_hold_bars: int = 36,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """合并多策略布尔信号与得分：支持 union/intersect、排名归一融合与来源投影退出。"""
    count = len(entries_list)
    if count == 0:
        raise ValueError('至少需要一个子策略信号')
    shape = np.asarray(entries_list[0]).shape
    entry_stack = np.stack([np.asarray(e, dtype=bool) for e in entries_list], axis=0)
    if mode == 'intersect':
        req = max(1, min(min_confirm, count))
        merged_entry = entry_stack.sum(axis=0) >= req
    else:
        merged_entry = entry_stack.any(axis=0)

    merged_exit = np.zeros(shape, dtype=bool)
    for entries, exits in zip(entries_list, exits_list, strict=True):
        merged_exit |= project_exit_mask(entries, exits, max_hold_bars)

    norm_stack = np.full((count, *shape), _NEUTRAL_NORM, dtype=np.float64)
    for i, raw in enumerate(scores_list):
        arr = np.asarray(raw, dtype=np.float64)
        flat = arr.reshape(-1)
        hit = entry_stack[i].reshape(-1)
        idx = np.flatnonzero(hit & np.isfinite(flat))
        if idx.size > 1:
            order = np.argsort(-flat[idx], kind='stable')
            ranks = np.empty(idx.size, dtype=np.float64)
            ranks[order] = np.arange(idx.size, dtype=np.float64)
            norm_stack[i].reshape(-1)[idx] = 1.0 - ranks / (idx.size - 1)

    w = np.asarray(weights, dtype=np.float64).reshape((-1, *([1] * len(shape))))
    hit_w = np.where(entry_stack, w, 0.0)
    w_sum = hit_w.sum(axis=0)
    safe_sum = np.where(w_sum > 0, w_sum, 1.0)
    merged_score = np.where(merged_entry, (norm_stack * hit_w).sum(axis=0) / safe_sum * 100.0, 0.0)
    return merged_entry, merged_exit, np.nan_to_num(merged_score, nan=0.0, posinf=0.0, neginf=0.0)


def blend_ranked_candidates(
    candidates: Mapping[str, Mapping[str, float]],
    weights: Mapping[str, float],
    *,
    mode: str = 'union',
    min_confirm: int = 1,
) -> dict[str, float]:
    """按截面排名归一融合多策略候选字典（{strategy_id: {symbol: raw_score}}）。"""
    strategy_ids = list(candidates.keys())
    if not strategy_ids:
        return {}
    per_norm: dict[str, dict[str, float]] = {}
    universe: set[str] = set()
    for sid in strategy_ids:
        raw_map = candidates[sid]
        universe.update(raw_map.keys())
        ordered = sorted(raw_map.keys(), key=lambda sym: raw_map[sym], reverse=True)
        n = len(ordered)
        per_norm[sid] = {
            sym: (_NEUTRAL_NORM if n <= 1 else 1.0 - idx / (n - 1))
            for idx, sym in enumerate(ordered)
        }
    req = max(1, min(min_confirm, len(strategy_ids))) if mode == 'intersect' else 1
    out: dict[str, float] = {}
    for sym in sorted(universe):
        hits = [sid for sid in strategy_ids if sym in per_norm[sid]]
        if len(hits) < req:
            continue
        ws = [max(0.0, float(weights.get(sid, 1.0))) for sid in hits]
        total_w = sum(ws)
        if total_w <= 0:
            ws = [1.0] * len(hits)
            total_w = float(len(hits))
        score = sum(w * per_norm[sid][sym] for sid, w in zip(hits, ws, strict=True)) / total_w * 100.0
        out[sym] = round(score, 4)
    return out
