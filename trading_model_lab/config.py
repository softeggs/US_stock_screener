"""量化模型实验室配置、科技股三赛道标的池与跨 Worktree 共享路径管理。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final, Literal

Interval = Literal['1m', '5m', '15m', '1h', '1d']
SectorName = Literal['Storage', 'Chips', 'AI']

# 三大科技核心赛道种子标的池（SNDK 闪迪置于存储赛道首位）
SECTOR_UNIVERSE: Final[dict[SectorName, list[str]]] = {
    'Storage': ['SNDK', 'MU', 'WDC', 'STX', 'PSTG', 'NTAP'],
    'Chips': ['NVDA', 'AMD', 'AVGO', 'INTC', 'TSM', 'ASML', 'MRVL', 'ARM', 'AMAT', 'LRCX', 'KLAC'],
    'AI': ['MSFT', 'META', 'GOOGL', 'AMZN', 'PLTR', 'ORCL', 'ANET', 'VRT'],
}

SECTOR_LABELS_CN: Final[dict[str, str]] = {
    'Storage': '存储',
    'Chips': '芯片半导体',
    'AI': '人工智能',
}

# 宽基大盘与垂直行业基准
BENCHMARK_SYMBOLS: Final[list[str]] = ['SPY', 'QQQ', 'IWM', 'SMH', 'SOXX', 'XLK']

# 宏观恐慌与利率/汇率门控指数（仅作环境特征与风控门控，不参与交易）
MACRO_REGIME_SYMBOLS: Final[list[str]] = ['^VIX', '^TNX', 'UUP']

# 全部默认同步标的
ALL_TRACKED_SYMBOLS: Final[list[str]] = [
    *[sym for group in SECTOR_UNIVERSE.values() for sym in group],
    *BENCHMARK_SYMBOLS,
    *MACRO_REGIME_SYMBOLS,
]

# 训练首个 V1 基线模型的核心代表池（兼顾拉取速度与全赛道/大盘覆盖）
CORE_SYNC_SYMBOLS: Final[list[str]] = [
    'SNDK', 'MU', 'WDC', 'STX',
    'NVDA', 'AMD', 'AVGO', 'INTC', 'TSM',
    'MSFT', 'META', 'GOOGL', 'AMZN', 'PLTR',
    'SPY', 'QQQ', 'IWM', 'SMH', 'SOXX', 'XLK',
    '^VIX', '^TNX', 'UUP',
]


def get_registry_dir() -> Path:
    """获取跨 Worktree 零拷贝共享运行态数据根目录。"""
    raw = os.environ.get('QUANT_REGISTRY_DIR', '').strip()
    base = Path(raw).expanduser() if raw else Path.home() / '.us_stock_screener' / 'registry'
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_warehouse_db_path() -> Path:
    """返回本地 DuckDB 时序数仓路径。"""
    return get_registry_dir() / 'market_warehouse.duckdb'


def get_parquet_cache_dir() -> Path:
    """返回 Parquet 行情分区缓存目录。"""
    path = get_registry_dir() / 'market_cache'
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_weights_dir() -> Path:
    """返回模型权重文件共享目录。"""
    path = get_registry_dir() / 'weights'
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_shared_manifests_dir() -> Path:
    """返回共享运行时模型元数据镜像目录。"""
    path = get_registry_dir() / 'manifests'
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_ledger_db_path() -> Path:
    """返回模拟绩效与逐笔盈亏 SQLite 账本路径。"""
    return get_registry_dir() / 'simulation_ledger.sqlite'


def get_repo_manifests_dir() -> Path:
    """返回模型分支代码仓库内追踪的轻量元数据目录。"""
    env_dir = os.environ.get('QUANT_MANIFESTS_DIR', '').strip()
    if env_dir:
        path = Path(env_dir).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    pkg_root = Path(__file__).resolve().parent.parent
    path = pkg_root / 'model_manifests'
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_weight_path(
    version: str,
    weight_filename: str = 'model.txt',
    weights_dir: Path | None = None,
    repo_manifests_dir: Path | None = None,
) -> Path:
    """解析模型权重文件路径：优先读取本机 registry/weights，缺失时回退至仓库内 model_manifests。"""
    primary = (weights_dir or get_weights_dir()) / version / weight_filename
    if primary.is_file():
        return primary
    repo_candidate = (repo_manifests_dir or get_repo_manifests_dir()) / version / weight_filename
    if repo_candidate.is_file():
        return repo_candidate
    return primary


def symbol_to_sector(symbol: str) -> str | None:
    """查找标的代码所属的科技子赛道，非个股池标的白名单外返回 None。"""
    upper = symbol.strip().upper()
    for sector, symbols in SECTOR_UNIVERSE.items():
        if upper in symbols:
            return sector
    return None


def safe_symbol_filename(symbol: str) -> str:
    """将含特殊符号的指数代码（如 ^VIX）转为跨平台安全文件名。"""
    return symbol.strip().upper().replace('^', '_IDX_').replace('/', '_').replace('=', '_')
