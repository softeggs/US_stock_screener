"""事件覆盖原型：在逐股基线窗口核对实现前，不计算独有增量。"""
from __future__ import annotations

import sqlite3
from typing import Any


def build_report(c: sqlite3.Connection) -> dict[str, Any]:
    result: dict[str, Any] = {'sources': {}, 'limitations': ['原型不支持逐股逐日基线窗口校验；独有增量全部标记不可比较', '只统计有证据的已建事件；关联及独有性须人工复核', '未知模型身份不推断']}
    sources = [r[0] for r in c.execute('SELECT DISTINCT source FROM source_observations ORDER BY source')]
    for source in sources:
        count = c.execute('''SELECT count(DISTINCT ea.event_id) FROM source_observations o JOIN event_articles ea ON ea.article_id=o.article_id WHERE o.source=?''', (source,)).fetchone()[0]
        obs = c.execute('SELECT count(*),min(published_date),max(published_date),count(DISTINCT article_id) FROM source_observations WHERE source=?', (source,)).fetchone()
        result['sources'][source] = {'events': count, 'observations': obs[0], 'first_date': obs[1], 'last_date': obs[2], 'distinct_articles': obs[3], 'unique_comparable': None, 'overlap': None, 'not_comparable': count, 'recommendation': '证据不足，待人工复核'}
    result['runs'] = [dict(r) for r in c.execute('SELECT * FROM collection_runs ORDER BY id')]
    result['symbols'] = [dict(r) for r in c.execute('SELECT symbol,count(*) AS events FROM event_symbols GROUP BY symbol ORDER BY symbol')]
    return result


def ingest_scores(c: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    import math
    from datetime import datetime, timezone
    prepared = []
    keys = set()
    for r in rows:
        for key in ('event_id', 'symbol', 'model_id', 'prompt_version', 'scored_at_utc', 'rationale'):
            if not isinstance(r.get(key), str) or not r[key].strip():
                raise ValueError(f'{key} 必须为非空字符串')
        try:
            stamp = datetime.fromisoformat(r['scored_at_utc'].replace('Z', '+00:00'))
            if stamp.utcoffset() is None:
                raise ValueError
            normalized_stamp = stamp.astimezone(timezone.utc).isoformat()
        except ValueError:
            raise ValueError('评分时间必须包含时区') from None
        for key, lower, upper in (('sentiment', -1, 1), ('novelty', 0, 1)):
            v = r.get(key)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lower <= v <= upper):
                raise ValueError(f'{key} 超出范围')
        symbol = r['symbol'].upper()
        if not c.execute('SELECT 1 FROM event_symbols WHERE event_id=? AND symbol=?', (r['event_id'], symbol)).fetchone():
            raise ValueError('事件与股票关联不存在')
        identity = (r['event_id'], symbol, r['model_id'], r['prompt_version'])
        if identity in keys:
            raise ValueError('评分重复')
        keys.add(identity)
        prepared.append((r['event_id'],symbol,r['model_id'],None,r['prompt_version'],normalized_stamp,r.get('sentiment'),r.get('novelty'),r.get('category'),r.get('impact_horizon'),r['rationale']))
    # 先完整校验，再使用保存点保证批次的原子性。
    c.execute('SAVEPOINT score_batch')
    try:
        c.executemany('INSERT INTO impact_scores(event_id,symbol,model_id,legacy_model_slot,prompt_version,scored_at_utc,sentiment,novelty,category,impact_horizon,rationale) VALUES (?,?,?,?,?,?,?,?,?,?,?)', prepared)
        c.execute('RELEASE score_batch')
    except Exception:
        c.execute('ROLLBACK TO score_batch')
        c.execute('RELEASE score_batch')
        raise
    return len(prepared)


def export_review(c: sqlite3.Connection, symbols: list[str]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for symbol in dict.fromkeys(x.upper() for x in symbols):
        rows = c.execute('''SELECT es.event_id,es.symbol,es.relation,es.reason,es.evidence_article_id,a.title,a.summary,a.canonical_url FROM event_symbols es JOIN articles a ON a.id=es.evidence_article_id WHERE es.symbol=? ORDER BY es.event_id LIMIT 20''', (symbol,))
        result.extend(dict(row) for row in rows)
    return result


def render_html(report: dict[str, Any]) -> str:
    import html
    import json
    content = html.escape(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>事件覆盖原型报告</title><h1>事件覆盖原型报告</h1><p>不可将元数据数量解释为相关事件或覆盖率。</p><pre>' + content + '</pre></html>'
