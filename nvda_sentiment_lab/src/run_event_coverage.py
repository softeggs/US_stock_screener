"""独立事件库原型；未实现的操作显式拒绝而不生成伪数据。"""
from __future__ import annotations

import argparse
import json
import os
import time
import tempfile
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from typing import Sequence

from . import event_collect, event_coverage, event_store


def validate_output(output: Path, db: Path) -> None:
    if output.resolve() == db.resolve():
        raise ValueError('输出路径不能与数据库相同')
    if any(p.is_symlink() or p.is_junction() for p in (output, *output.parents)):
        raise ValueError('输出路径不能包含符号链接')
    if output.exists():
        raise FileExistsError(f'输出文件已存在：{output}')


def write_new_output(output: Path, content: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    # 临时文件和目标处于同一文件系统；硬链接创建不会覆盖已有文件。
    fd, name = tempfile.mkstemp(prefix='.event-output-', dir=output.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(name, output)
    finally:
        Path(name).unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=event_store.DB_PATH)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init')
    manual = commands.add_parser('import-manual')
    manual.add_argument('--input', type=Path, required=True)
    legacy = commands.add_parser('import-legacy')
    legacy.add_argument('--source', type=Path, required=True)
    collector = commands.add_parser('collect')
    collector.add_argument('--source', required=True, choices=['federal_register', 'sec', 'finnhub'])
    collector.add_argument('--symbol')
    collector.add_argument('--cik')
    collector.add_argument('--start', required=True, type=date.fromisoformat)
    collector.add_argument('--end', required=True, type=date.fromisoformat)
    collector.add_argument('--mode', required=True, choices=['backfill', 'prospective'])
    review = commands.add_parser('export-review')
    review.add_argument('--symbol', action='append', required=True)
    review.add_argument('--output', type=Path, required=True)
    scores = commands.add_parser('ingest-scores')
    scores.add_argument('--input', type=Path, required=True)
    report = commands.add_parser('report')
    report.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command in ('report', 'export-review'):
        validate_output(args.output, args.db)
    if args.command == 'import-manual':
        with args.input.open(encoding='utf-8') as f:
            rows = [json.loads(line) for line in f if line.strip()]
        with event_store.connect(args.db) as c:
            print('人工元数据记录数:', event_collect.import_manual(c, rows))
    elif args.command == 'export-review':
        with event_store.connect(args.db) as c:
            rows = event_coverage.export_review(c, args.symbol)
        write_new_output(args.output, ''.join(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n' for row in rows))
        print(f'导出 {len(rows)} 条；样本未保证来源分层或无关样本。')
    elif args.command == 'ingest-scores':
        with args.input.open(encoding='utf-8') as f:
            rows = [json.loads(line) for line in f if line.strip()]
        with event_store.connect(args.db) as c:
            print('已导入评分数:', event_coverage.ingest_scores(c, rows))
    elif args.command == 'collect':
        def fetch(page: int) -> dict:
            query = urlencode({'conditions[agencies][]': 'industry-and-security-bureau', 'conditions[publication_date][gte]': args.start.isoformat(), 'conditions[publication_date][lte]': args.end.isoformat(), 'per_page': 100, 'page': page})
            req = Request('https://www.federalregister.gov/api/v1/documents.json?' + query, headers={'User-Agent': 'US-stock-event-research/1.0', 'Accept': 'application/json'})
            with urlopen(req, timeout=30) as response:
                if response.headers.get('cf-mitigated', '').lower() == 'challenge' or 'json' not in response.headers.get('Content-Type', '').lower():
                    raise RuntimeError('访问验证或非 JSON 响应；停止采集')
                return json.load(response)
        def sec_fetch(name: str | None = None) -> dict:
            from .config import required_env
            agent = required_env('SEC_USER_AGENT')
            if name and (not name.startswith('CIK') or '/' in name or '\\' in name):
                raise ValueError('SEC 归档文件名无效')
            filename = name or f'CIK{int(args.cik):010d}.json'
            req = Request('https://data.sec.gov/submissions/' + filename, headers={'User-Agent': agent, 'Accept': 'application/json'})
            time.sleep(0.2)
            with urlopen(req, timeout=30) as response:
                if response.headers.get('cf-mitigated', '').lower() == 'challenge' or 'json' not in response.headers.get('Content-Type', '').lower():
                    raise RuntimeError('访问验证或非 JSON 响应；停止采集')
                return json.load(response)
        last_request = 0.0
        def finnhub_fetch(start: date, end: date) -> list:
            nonlocal last_request
            from .config import required_env
            token = required_env('FINNHUB_API_KEY')
            query = urlencode({'symbol': args.symbol, 'from': start.isoformat(), 'to': end.isoformat()})
            req = Request('https://finnhub.io/api/v1/company-news?' + query, headers={'X-Finnhub-Token': token, 'User-Agent': 'US-stock-event-research/1.0', 'Accept': 'application/json'})
            time.sleep(max(0.0, last_request + 1.1 - time.monotonic()))
            last_request = time.monotonic()
            with urlopen(req, timeout=30) as response:
                if response.headers.get('cf-mitigated', '').lower() == 'challenge' or 'json' not in response.headers.get('Content-Type', '').lower():
                    raise RuntimeError('访问验证或非 JSON 响应；停止采集')
                return json.load(response)
        if args.source == 'finnhub' and not args.symbol:
            parser.error('Finnhub 需要 --symbol')
        if args.source == 'sec' and (not args.cik or not args.cik.isdecimal() or not args.symbol):
            parser.error('SEC 需要 --symbol 和 --cik')
        try:
            with event_store.connect(args.db) as c:
                if args.source == 'sec':
                    count = event_collect.collect_sec(c, args.symbol, args.cik, args.start, args.end, args.mode, sec_fetch)
                elif args.source == 'finnhub':
                    count = event_collect.collect_finnhub(c, args.symbol, args.start, args.end, args.mode, finnhub_fetch)
                else:
                    count = event_collect.collect_federal_register(c, args.start, args.end, args.mode, fetch)
                print('采集记录数:', count)
        except Exception as exc:
            parser.exit(1, f'采集失败，已停止：{type(exc).__name__}: {exc}\n')
    elif args.command == 'import-legacy':
        print(json.dumps(event_store.import_legacy(args.source, args.db), ensure_ascii=False))
    elif args.command == 'init':
        with event_store.connect(args.db):
            pass
    else:
        with event_store.connect(args.db) as c:
            data = event_coverage.build_report(c)
        write_new_output(args.output, event_coverage.render_html(data) if args.output.suffix.lower() == '.html' else json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
