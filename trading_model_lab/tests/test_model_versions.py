"""验证旧清单与新版特征、白盒退出基线可共存。"""

from pathlib import Path

from trading_model_lab.features import FEATURE_NAMES, extract_features
from trading_model_lab.registry import ModelRegistry
from trading_model_lab.schemas import ModelManifest
from trading_model_lab.strategies import StrategyContext
from trading_model_lab.regime import evaluate_market_regime
from test_strategies_and_risk import _trending_bars


def test_legacy_manifest_preserves_original_feature_order() -> None:
    path = Path(__file__).resolve().parents[2] / 'model_manifests' / 'v0.1.0-lgbm-tech-v1' / 'manifest.json'
    manifest = ModelManifest.model_validate_json(path.read_text(encoding='utf-8'))
    assert len(manifest.feature_names) == 28
    assert FEATURE_NAMES[:28] == manifest.feature_names
    assert len(FEATURE_NAMES) == 34
    assert manifest.train_end_date == manifest.val_end_date == manifest.holdout_start_date == ''
    assert manifest.calibrated_threshold is None
    assert manifest.exit_profile == {}


def test_v2_feature_values_have_known_point_in_time_inputs() -> None:
    daily = _trending_bars(n=32, step_sec=86400)
    hourly = _trending_bars(n=40, step_sec=3600)
    execution = _trending_bars(n=10)
    ctx = StrategyContext('SNDK', '15m', execution, execution, hourly, daily, evaluate_market_regime({}))
    result = extract_features(ctx, strategy_id='S4_ORB_BREAKOUT', qqq_20d_return_pct=2.0)
    assert list(result) == FEATURE_NAMES
    assert result['strategy_code'] == 4
    assert result['sector_code'] == 1
    assert result['rs_vs_qqq_20d_pct'] == round((daily[-1].close / daily[-21].close - 1) * 100 - 2.0, 6)
    assert result['tf1h_atr_pct'] > 0
    assert result['drawdown_from_20d_high_pct'] < 0
    assert 0 < result['intraday_pos_in_range'] < 1


def test_rule_registry_keeps_legacy_and_exposes_v2_exit_profile(tmp_path: Path) -> None:
    registry = ModelRegistry(repo_manifests_dir=tmp_path, shared_manifests_dir=tmp_path, weights_dir=tmp_path)
    old = registry.load_model('v0.0.0-rule-baseline').manifest
    v2 = registry.load_model('v0.0.2-rule-v2').manifest
    assert old.exit_profile == {}
    assert len(old.feature_names) == 28
    assert v2.enabled_strategies == old.enabled_strategies
    assert v2.exit_profile == {
        'sl_atr_mult': 2.4, 'tp_atr_mult': 3.6, 'atr_1h_mult': 1.15,
        'max_hold_bars': 48, 'max_stop_pct': 0.065,
    }



def test_s5_rule_baseline_matches_v2_exit_profile(tmp_path: Path) -> None:
    registry = ModelRegistry(repo_manifests_dir=tmp_path, shared_manifests_dir=tmp_path, weights_dir=tmp_path)
    baseline = registry.load_model('v0.0.4-rule-s5-v2').manifest
    v2 = registry.load_model('v0.0.2-rule-v2').manifest
    assert baseline.model_type == 'rule_only'
    assert baseline.execution_interval == '15m'
    assert baseline.enabled_strategies == ['S5_DONCHIAN_MOMENTUM']
    assert len(baseline.feature_names) == 34
    assert baseline.feature_names == FEATURE_NAMES
    assert baseline.exit_profile == v2.exit_profile


def test_repo_manifest_weights_fallback_when_local_weights_missing(tmp_path: Path) -> None:
    """其他设备 clone 后即使本机 registry/weights 为空，也能直接加载仓库内归档的轻量权重。"""
    empty_weights = tmp_path / 'empty_weights'
    empty_weights.mkdir()
    empty_shared = tmp_path / 'empty_shared'
    empty_shared.mkdir()
    registry = ModelRegistry(shared_manifests_dir=empty_shared, weights_dir=empty_weights)
    for version in (
        'v0.1.0-lgbm-tech-v1',
        'v0.2.0-lgbm-tech-oos',
        'v0.2.1-lgbm-core-oos',
        'v0.3.0-lgbm-s5-oos',
        'v0.4.0-lgbm-lightweight-3p-oos',
    ):
        model = registry.load_model(version)
        assert model.version == version
