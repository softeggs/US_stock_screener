"""时序样本、跨界标签与独立校准测试。"""

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from trading_model_lab import trainer
from trading_model_lab.schemas import BarRecord
from trading_model_lab.warehouse import MarketWarehouse


def _ts(day: str) -> int:
    return int(datetime.fromisoformat(f'{day}T14:00:00+00:00').timestamp())


def test_triple_barrier_requires_full_window_and_records_completed_bar() -> None:
    base = _ts('2025-09-29')
    bars = [BarRecord(time=base + i * 900, open=100, high=104, low=96, close=100) for i in range(4)]
    assert trainer._triple_barrier_label(bars[:3], 0, atr_now=2, max_hold_bars=3) is None
    label, ret, known_at = trainer._triple_barrier_label(bars, 0, atr_now=2, max_hold_bars=3)
    assert label == 0  # 同柱止盈止损均触及，保守先止损。
    assert ret == pytest.approx(-0.03)
    assert known_at == base + 1800


def _sample(day: str, label_end: str) -> dict[str, int]:
    return {'timestamp': _ts(day), 'label_end_ts': _ts(label_end)}


def test_calendar_split_purges_both_boundaries_and_excludes_embargo_and_holdout() -> None:
    samples = [
        _sample('2021-12-31', '2022-01-03'),
        _sample('2022-01-03', '2022-01-05'),
        _sample('2025-09-29', '2025-10-01'),
        _sample('2025-10-02', '2025-10-03'),
        _sample('2025-10-08', '2025-10-10'),
        _sample('2026-03-30', '2026-04-01'),
        _sample('2026-04-06', '2026-04-08'),
        _sample('2026-04-08', '2026-04-10'),
    ]
    train, validation = trainer._calendar_split_indices(
        samples, train_start='2022-01-03', train_end='2025-09-30',
        val_start='2025-10-08', val_end='2026-03-31', holdout_start='2026-04-08',
    )
    assert list(train) == [1]
    assert list(validation) == [4]


def test_calendar_training_does_not_fall_back_to_ratio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wh = MarketWarehouse(db_path=tmp_path / 'wh.duckdb', parquet_dir=tmp_path / 'pq')
    fake = [_sample('2025-10-08', '2025-10-10') for _ in range(100)]
    monkeypatch.setattr(trainer, 'build_training_samples', lambda *args, **kwargs: fake)
    assert datetime.fromtimestamp(fake[0]['timestamp'], UTC).year == 2025
    with pytest.raises(ValueError, match='日期切分.*训练集.*0.*验证集.*100'):
        trainer.train_lightgbm_meta_model(wh, version='calendar-insufficient', weights_dir=tmp_path)
    assert not (tmp_path / 'calendar-insufficient' / 'model.txt').exists()


def test_calibration_respects_coverage_positivity_and_score_ties() -> None:
    scores = np.array([0.1, 0.2, 0.25, 0.3, 0.35, 0.36, 0.43, 0.5, 0.6, 0.9])
    ret = np.array([-0.01] * 7 + [0.01, 0.02, 0.04])
    result = trainer._choose_threshold(scores, ret, payoff_ratio=1.5)
    assert result is not None
    assert result['threshold'] == 0.5
    assert result['coverage'] == 0.3
    assert result['realized_mean_return_pct'] == pytest.approx(7 / 3)
    assert trainer._choose_threshold(np.full(10, 0.9), ret, payoff_ratio=1.5) is None
    assert trainer._choose_threshold(scores / 4, ret, payoff_ratio=1.5) is None
