"""回测证据指纹与自动化有限次前视抽检（Causality Audit）。

借鉴「截断未来 + 扰动未来 + 复算基线区分非确定性」思想，纯美股自研实现，
用于拦截训练/特征/策略改动引入的未来函数回归。
"""

from __future__ import annotations

import hashlib
import json
import math
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from .schemas import BarRecord


def file_sha256(path: Path | None) -> str | None:
    """计算本地文件 SHA-256 指纹；文件不存在时返回 None。"""
    if path is None or not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()


def bars_digest(bars_map: Mapping[str, Sequence[BarRecord]]) -> dict[str, Any]:
    """对实际加载的行情序列生成稳定摘要（行数、标的数、起止时间戳与 SHA-256）。"""
    digest = hashlib.sha256()
    total_rows = 0
    min_ts: int | None = None
    max_ts: int | None = None
    for sym in sorted(bars_map):
        seq = bars_map[sym]
        digest.update(f'{sym}:{len(seq)}'.encode('utf-8'))
        total_rows += len(seq)
        if seq:
            s_min, s_max = seq[0].time, seq[-1].time
            min_ts = s_min if min_ts is None else min(min_ts, s_min)
            max_ts = s_max if max_ts is None else max(max_ts, s_max)
            # 对首尾与等距抽样点做内容摘要，兼顾敏感度与速度。
            step = max(1, len(seq) // 64)
            for idx in (*range(0, len(seq), step), len(seq) - 1):
                b = seq[idx]
                digest.update(
                    f'|{b.time},{b.open:.6f},{b.high:.6f},{b.low:.6f},{b.close:.6f},{b.volume}'.encode('ascii')
                )
    return {
        'sha256': digest.hexdigest(),
        'symbols': len(bars_map),
        'rows': total_rows,
        'start_ts': min_ts,
        'end_ts': max_ts,
    }


def _perturb_future(seq: Sequence[BarRecord], cutoff_ts: int, scale: float = 1.37) -> list[BarRecord]:
    out: list[BarRecord] = []
    for b in seq:
        if b.time > cutoff_ts:
            out.append(
                BarRecord(
                    time=b.time,
                    open=round(b.open * scale, 4),
                    high=round(b.high * scale, 4),
                    low=round(b.low * scale, 4),
                    close=round(b.close * scale, 4),
                    volume=int(b.volume * 2 + 1),
                    is_rth=b.is_rth,
                )
            )
        else:
            out.append(b)
    return out


def _outputs_close(left: Mapping[str, Any], right: Mapping[str, Any], *, rtol: float = 1e-6, atol: float = 1e-7) -> bool:
    if set(left.keys()) != set(right.keys()):
        return False
    for k in left:
        a, b = left[k], right[k]
        if a is None and b is None:
            continue
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
            if math.isfinite(a) and math.isfinite(b):
                if abs(float(a) - float(b)) <= atol + rtol * max(abs(float(a)), abs(float(b))):
                    continue
            return False
        if a != b:
            return False
    return True


def audit_causality(
    bars: Sequence[BarRecord],
    eval_at: Callable[[Sequence[BarRecord], int], Mapping[str, Any]],
    *,
    max_samples: int = 3,
    min_warmup: int = 30,
) -> dict[str, Any]:
    """自动化有限次前视抽检：在截点分别执行截断未来与扰动未来重算并比对输出。"""
    n = len(bars)
    if n < min_warmup + 2:
        return {
            'status': 'insufficient_data',
            'checked_points': 0,
            'message': f'样本长度不足（{n} < {min_warmup + 2}），跳过前视抽检。',
            'mismatches': [],
        }

    candidates = np.linspace(min_warmup, n - 2, min(max_samples, n - min_warmup - 1), dtype=int)
    cut_indices = sorted({int(i) for i in candidates})
    mismatches: list[dict[str, Any]] = []
    nondeterministic = False

    for idx in cut_indices:
        cutoff_ts = bars[idx].time
        base = dict(eval_at(bars, cutoff_ts))
        truncated = dict(eval_at(bars[: idx + 1], cutoff_ts))
        perturbed = dict(eval_at(_perturb_future(bars, cutoff_ts), cutoff_ts))

        if not _outputs_close(base, truncated) or not _outputs_close(base, perturbed):
            recheck = dict(eval_at(bars, cutoff_ts))
            if not _outputs_close(base, recheck):
                nondeterministic = True
                mismatches.append({'cutoff_ts': cutoff_ts, 'kind': 'nondeterministic'})
            else:
                mismatches.append({
                    'cutoff_ts': cutoff_ts,
                    'kind': 'future_dependency',
                    'base': base,
                    'truncated': truncated,
                    'perturbed': perturbed,
                })

    if mismatches:
        status = 'nondeterministic' if nondeterministic and all(m['kind'] == 'nondeterministic' for m in mismatches) else 'leakage_detected'
        msg = '检测到非确定性输出，请排查随机性或外部状态。' if status == 'nondeterministic' else f'在 {len(mismatches)} 个截点检测到未来数据依赖！'
    else:
        status = 'passed'
        msg = f'抽样 {len(cut_indices)} 个时点均未发现截断或扰动未来导致的差异。'

    return {
        'status': status,
        'checked_points': len(cut_indices),
        'cutoff_timestamps': [bars[i].time for i in cut_indices],
        'message': msg,
        'mismatches': mismatches[:5],
    }


def build_backtest_evidence(
    *,
    run_id: str,
    model_version: str,
    weights_sha256: str | None,
    symbols: Sequence[str],
    start_date: str,
    end_date: str,
    execution_interval: str,
    params: Mapping[str, Any],
    data_digest: Mapping[str, Any],
    causality: Mapping[str, Any],
    window_note: str | None = None,
) -> dict[str, Any]:
    """组装轻量可审计回测证据 JSON（仅含指纹与概要，不含全量行情拷贝）。"""
    params_digest = hashlib.sha256(
        json.dumps(dict(params), sort_keys=True, ensure_ascii=False, default=str).encode('utf-8')
    ).hexdigest()[:16]
    return {
        'schema_version': 1,
        'run_id': run_id,
        'generated_at': datetime.now(UTC).isoformat(),
        'model_version': model_version,
        'weights_sha256': weights_sha256,
        'execution_interval': execution_interval,
        'start_date': start_date,
        'end_date': end_date,
        'symbols': list(symbols),
        'params_sha256': params_digest,
        'data_digest': dict(data_digest),
        'causality_audit': dict(causality),
        'window_note': window_note,
        'runtime': {
            'python': sys.version.split()[0],
            'platform': platform.platform(),
        },
    }
