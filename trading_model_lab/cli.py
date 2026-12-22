"""模型 Worktree 统一 CLI 入口：增量同步真实历史数仓 + Walk-Forward 训练归档 V1 基线模型。"""

from __future__ import annotations

import argparse
import asyncio
import json

from .config import ALL_TRACKED_SYMBOLS, CORE_SYNC_SYMBOLS, SECTOR_UNIVERSE, Interval
from .strategies import EXIT_PROFILE_LIGHTWEIGHT_3P, EXIT_PROFILE_V2, REGISTERED_STRATEGY_IDS
from .trainer import train_lightgbm_meta_model
from .warehouse import MarketWarehouse


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='US Tech Trading Model Lab CLI')
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_sync = sub.add_parser('sync', help='增量同步核心科技股与大盘宏观历史数仓')
    p_sync.add_argument('--symbols', nargs='*', default=None)
    p_sync.add_argument('--full', action='store_true', help='回补早期历史；默认使用全部标的')
    p_sync.add_argument('--universe', choices=['all', 'core'], help='指定预设标的池（可用 --symbols 覆盖）')

    p_train = sub.add_parser('train', help='训练并归档 Walk-Forward LightGBM 元标签模型')
    p_train.add_argument('--version', default='v0.2.0-lgbm-tech-oos')
    p_train.add_argument('--interval', default='15m', choices=['5m', '15m', '1h'])
    p_train.add_argument('--threshold', type=float, default=0.52, help='独立验证集无法校准时的回退阈值')
    p_train.add_argument('--train-end', default='2025-09-30')
    p_train.add_argument('--val-start', default='2025-10-08')
    p_train.add_argument('--val-end', default='2026-03-31')
    p_train.add_argument('--holdout-start', default='2026-04-08')
    p_train.add_argument('--strategies', help='逗号分隔的策略 ID 或 S1～S7 简写')
    p_train.add_argument('--universe', choices=['all', 'core'], default='all')
    p_train.add_argument('--pure-signals-only', action='store_true', default=True, help='仅训练白盒入场信号（生产默认）')
    p_train.add_argument('--exit-v2', action='store_true', help='采用 V2 宽止损与 48 柱窗口')
    p_train.add_argument('--exit-3p', action='store_true', help='采用轻量级三参数追踪止损（3%%/6%%/70%%）')

    args = parser.parse_args(argv)
    wh = MarketWarehouse()

    if args.cmd == 'sync':
        use_all = args.universe == 'all' or (args.universe is None and args.full)
        symbols = args.symbols or (ALL_TRACKED_SYMBOLS if use_all else CORE_SYNC_SYMBOLS)
        windows: dict[Interval, int] = (
            {'1d': 3650, '1h': 2190, '15m': 1825, '5m': 730} if args.full
            else {'1d': 730, '1h': 365, '15m': 180, '5m': 90}
        )
        groups: tuple[tuple[Interval, ...], ...] = (
            (('1d', '1h', '15m'), ('5m',)) if args.full else (('1d', '1h', '15m', '5m'),)
        )

        async def sync_groups() -> None:
            total = 0
            for intervals in groups:
                if args.full:
                    print(f'开始回补 {", ".join(intervals)}：{len(symbols)} 只标的', flush=True)
                res = await wh.sync_universe(symbols, intervals, lookback_days=windows, backfill=args.full)
                total += res['total_bars_upserted']
                if not args.full:
                    for item in res['items']:
                        print(f"  {item['symbol']:6s} {item['interval']:3s} -> {item['source']:6s} ({item['bars']} bars)")
            print(json.dumps({'symbols': len(symbols), 'total_bars_upserted': total}, ensure_ascii=False), flush=True)

        asyncio.run(sync_groups())
    elif args.cmd == 'train':
        strategy_ids = None
        if args.strategies:
            aliases = {sid.split('_', 1)[0]: sid for sid in REGISTERED_STRATEGY_IDS}
            tokens = [value.strip().upper() for value in args.strategies.split(',')]
            strategy_ids = [aliases.get(value, value) for value in tokens]
            if set(strategy_ids) - set(REGISTERED_STRATEGY_IDS):
                parser.error('--strategies 包含无效策略 ID')
        symbols = [symbol for bucket in SECTOR_UNIVERSE.values() for symbol in bucket] if args.universe == 'all' else CORE_SYNC_SYMBOLS
        if args.exit_3p:
            exit_profile = EXIT_PROFILE_LIGHTWEIGHT_3P
        elif args.exit_v2:
            exit_profile = EXIT_PROFILE_V2
        else:
            exit_profile = None
        manifest = train_lightgbm_meta_model(
            wh,
            version=args.version,
            execution_interval=args.interval,
            prob_threshold=args.threshold,
            symbols=symbols,
            train_end=args.train_end,
            val_start=args.val_start,
            val_end=args.val_end,
            holdout_start=args.holdout_start,
            enabled_strategies=strategy_ids,
            pure_signals_only=args.pure_signals_only,
            exit_profile=exit_profile,
        )
        print('Trained & Archived:', manifest.version)
        print(json.dumps(manifest.eval_summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
