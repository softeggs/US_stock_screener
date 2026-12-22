"""回测证据指纹、自动前视抽检、退出信号来源投影与账本熔断测试。"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from trading_model_lab.composite import blend_ranked_candidates, project_exit_mask
from trading_model_lab.evidence import audit_causality, bars_digest, file_sha256
from trading_model_lab.ledger import SimulationLedger
from trading_model_lab.schemas import BarRecord, LiveSessionConfig


def _make_bars(n: int = 50) -> list[BarRecord]:
    return [
        BarRecord(
            time=1700000000 + i * 86400,
            open=100.0 + i,
            high=101.0 + i,
            low=99.0 + i,
            close=100.5 + i,
            volume=1000 + i * 10,
            is_rth=True,
        )
        for i in range(n)
    ]


def test_audit_causality_passes_causal_and_catches_leakage() -> None:
    bars = _make_bars(45)

    def causal_fn(seq, cutoff_ts):
        sub = [b for b in seq if b.time <= cutoff_ts]
        return {'last_close': sub[-1].close, 'sma5': sum(b.close for b in sub[-5:]) / min(5, len(sub))}

    ok = audit_causality(bars, causal_fn, max_samples=3, min_warmup=20)
    assert ok['status'] == 'passed'
    assert ok['checked_points'] == 3

    def leaky_fn(seq, cutoff_ts):
        # 故意偷看未来最后一根 K 线收盘价
        return {'peek': seq[-1].close}

    bad = audit_causality(bars, leaky_fn, max_samples=3, min_warmup=20)
    assert bad['status'] == 'leakage_detected'
    assert len(bad['mismatches']) >= 1

    counter = {'v': 0}

    def nondet_fn(seq, cutoff_ts):
        counter['v'] += 1
        return {'rand': counter['v']}

    nd = audit_causality(bars, nondet_fn, max_samples=2, min_warmup=20)
    assert nd['status'] == 'nondeterministic'


def test_bars_digest_and_file_sha256(tmp_path: Path) -> None:
    bars = _make_bars(10)
    d1 = bars_digest({'NVDA': bars})
    d2 = bars_digest({'NVDA': bars})
    assert d1['sha256'] == d2['sha256']
    assert d1['rows'] == 10 and d1['symbols'] == 1

    f = tmp_path / 'sample.bin'
    f.write_bytes(b'hello-world')
    assert file_sha256(f) is not None
    assert file_sha256(tmp_path / 'missing.bin') is None


def test_composite_exit_projection_prevents_ghost_close() -> None:
    # 策略 A 在 t=1 入场；策略 B 未入场但在 t=2 发出 exit，不应误平 A 的仓位
    b_entries = np.array([False, False, False, False, False])
    b_exits = np.array([False, False, True, False, False])
    projected = project_exit_mask(b_entries, b_exits, max_hold_bars=5)
    assert not projected.any()

    # 若 B 自己在 t=1 入场，则 t=2 的 exit 在窗口内生效
    b_entries_active = np.array([False, True, False, False, False])
    projected_active = project_exit_mask(b_entries_active, b_exits, max_hold_bars=2)
    assert bool(projected_active[2]) is True

    blended = blend_ranked_candidates(
        {'S1': {'NVDA': 90.0, 'AMD': 50.0}, 'S2': {'NVDA': 80.0}},
        {'S1': 1.0, 'S2': 1.0},
        mode='intersect',
        min_confirm=2,
    )
    assert list(blended.keys()) == ['NVDA']
    assert blended['NVDA'] == 75.0


def test_ledger_snapshot_freeze_and_halt(tmp_path: Path) -> None:
    ledger = SimulationLedger(tmp_path / 'ledger.sqlite')
    cfg = LiveSessionConfig(session_id='s1', model_version='v0.0.0-rule-baseline', symbols=['NVDA'])
    ledger.upsert_live_session(cfg, reset=True)
    ledger.freeze_live_snapshot('s1', 'abc123def456', {'frozen_at': '2026-12-21T00:00:00+00:00'})
    snap = ledger.get_live_snapshot('s1')
    assert snap is not None and snap.weights_sha256 == 'abc123def456' and snap.halt_reason is None

    ledger.halt_live_session('s1', '指纹变动熔断测试')
    halted = ledger.get_live_snapshot('s1')
    assert halted is not None and halted.status == 'paused' and halted.halt_reason == '指纹变动熔断测试'
