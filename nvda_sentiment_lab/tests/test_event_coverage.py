"""共享事件库的离线数据契约。"""
import hashlib
import json
import sqlite3
from datetime import date

import pytest

from nvda_sentiment_lab.src import event_store, event_collect, event_coverage


def test_observations_share_article_and_allow_any_symbol(tmp_path):
    db = tmp_path / 'new.db'
    with event_store.connect(db) as c:
        a = event_store.add_observation(c, source='official', upstream_id='1', title='公告', url='https://example.org/a', published_date='2026-10-01', time_precision='day')
        b = event_store.add_observation(c, source='news', upstream_id='2', title='转载', url='https://example.org/a', published_date='2026-10-01', time_precision='day')
        assert a == b
        assert c.execute('select count(*) from source_observations').fetchone()[0] == 2
        assert c.execute('select published_at_utc from source_observations').fetchone()[0] is None
        event_store.link_event(c, 'e', a, 'MSFT', 'INDIRECT', '相关证据')
        event_store.link_event(c, 'e', a, 'NVDA', 'DIRECT', '相关证据')
        assert c.execute('select count(*) from event_symbols').fetchone()[0] == 2


def test_similarity_does_not_merge_policy_stages(tmp_path):
    with event_store.connect(tmp_path / 'a.db') as c:
        ids = [event_store.add_observation(c, source='x', upstream_id=str(i), title='policy '+stage, url=f'https://example.org/{i}', published_date='2026-10-01', time_precision='day') for i, stage in enumerate(('proposed', 'published', 'effective'))]
        assert len(set(ids)) == 3


def test_finnhub_split_and_truncation():
    calls = []
    def fetch(start, end):
        calls.append((start, end))
        return [{}] * (250 if start < end else 1)
    caps = []
    result = event_collect.fetch_windows(fetch, date(2026, 1, 1), date(2026, 1, 7), caps)
    assert len(result) == 7
    assert len(calls) > 7
    assert any(x['count'] == 250 for x in caps)


def test_failed_baseline_is_not_unique(tmp_path):
    with event_store.connect(tmp_path / 'a.db') as c:
        a = event_store.add_observation(c, source='industry', upstream_id='1', title='x', url='https://example.org/1', published_date='2026-10-01', time_precision='day')
        event_store.link_event(c, 'e', a, 'SNDK', 'UNCERTAIN', '待复核')
        report = event_coverage.build_report(c)
        assert report['sources']['industry']['unique_comparable'] is None
        assert report['sources']['industry']['not_comparable'] == 1
        json.dumps(report, allow_nan=False)


def test_legacy_read_only_and_idempotent(tmp_path):
    old = tmp_path / 'old.db'
    with sqlite3.connect(old) as c:
        c.executescript('''create table raw_news(symbol,id,source_tier,provider,source_name,published_ts_utc,published_et,headline,summary,url,dedup_hash); create table event_clusters(cluster_id,symbol,trade_session_date,session_bucket,source_tier,published_ts_utc,published_et,buzz_count,representative_headline,representative_summary,source_list,member_ids_json); create table llm_scores(cluster_id,symbol,model_name,sentiment,novelty,impact_horizon,category,is_retrospective,rationale,scored_at);''')
        c.execute('insert into raw_news values (?,?,?,?,?,?,?,?,?,?,?)', ('NVDA','n1','tier','finnhub','news',None,None,'headline','','https://example.org/n','x'))
        c.execute('insert into event_clusters values (?,?,?,?,?,?,?,?,?,?,?,?)', ('e1','NVDA',None,None,None,None,None,1,'headline','','news','["n1"]'))
        c.execute('insert into llm_scores values (?,?,?,?,?,?,?,?,?,?)', ('e1','NVDA','slot',.2,.5,'day','news',1,'reason',None))
    before = hashlib.sha256(old.read_bytes()).hexdigest()
    target = tmp_path / 'new.db'
    event_store.import_legacy(old, target)
    event_store.import_legacy(old, target)
    with event_store.connect(target) as c:
        row = c.execute('select model_id, legacy_model_slot, scored_at_utc, is_retrospective from impact_scores').fetchone()
        assert tuple(row) == (None, 'slot', None, 1)
        assert c.execute('select count(*) from events').fetchone()[0] == 1
    assert before == hashlib.sha256(old.read_bytes()).hexdigest()


def test_cli_exposes_commands_and_unsupported_collect_fails_explicitly(tmp_path):
    from nvda_sentiment_lab.src.run_event_coverage import main
    with pytest.raises(SystemExit) as exc:
        main(['--db', str(tmp_path / 'out.db'), 'collect'])
    assert exc.value.code != 0


def test_federal_register_collection_records_day_and_actual_seen(tmp_path):
    def fetch(page):
        return {'count': 1, 'total_pages': 1, 'results': [{'document_number': '2026-12345', 'title': 'Rule', 'html_url': 'https://www.federalregister.gov/documents/2026/10/01/2026-12345', 'publication_date': '2026-10-01', 'type': 'Rule'}]}
    with event_store.connect(tmp_path / 'fr.db') as c:
        event_collect.collect_federal_register(c, date(2026,10,1), date(2026,10,2), 'backfill', fetch)
        row = c.execute('select published_at_utc,time_precision,first_seen_at_utc,mode from source_observations').fetchone()
        assert row[0] is None and row[1] == 'day' and row[2] and row[3] == 'backfill'
        assert c.execute('select status from collection_runs').fetchone()[0] == 'success'


def test_refuses_existing_unrelated_database(tmp_path):
    old = tmp_path / 'old.db'
    with sqlite3.connect(old) as c:
        c.execute('create table old_data(id integer)')
    before = hashlib.sha256(old.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        with event_store.connect(old):
            pass
    assert hashlib.sha256(old.read_bytes()).hexdigest() == before


def test_sec_missing_acceptance_time_is_day_only(tmp_path):
    filing = {'accessionNumber':['0001-01'], 'form':['8-K'], 'filingDate':['2026-10-01'], 'acceptanceDateTime':[''], 'primaryDocument':['x.htm']}
    with event_store.connect(tmp_path / 'sec.db') as c:
        event_collect.collect_sec(c, 'XYZ', '1234', date(2026,10,1), date(2026,10,2), 'backfill', lambda: {'filings': {'recent': filing, 'files': []}})
        row = c.execute('select published_at_utc,published_date,time_precision from source_observations').fetchone()
        assert tuple(row) == (None, '2026-10-01', 'day')


def test_finnhub_collect_records_window_and_observations(tmp_path):
    from datetime import datetime, timezone
    ts = int(datetime(2026, 10, 1, 14, tzinfo=timezone.utc).timestamp())
    with event_store.connect(tmp_path / 'fh.db') as c:
        event_collect.collect_finnhub(c, 'XYZ', date(2026,10,1), date(2026,10,1), 'backfill', lambda start,end: [{'id':1,'datetime':ts,'headline':'news','url':'https://example.org/news'}])
        assert c.execute('select source from source_observations').fetchone()[0] == 'finnhub'
        assert c.execute('select status from collection_runs').fetchone()[0] == 'success'


def test_scores_are_per_symbol_and_require_real_provenance(tmp_path):
    with event_store.connect(tmp_path / 's.db') as c:
        aid = event_store.add_observation(c, source='test', upstream_id='1', title='t')
        event_store.link_event(c, 'e', aid, 'NVDA', 'UNCERTAIN', '待确认')
        event_store.link_event(c, 'e', aid, 'SNDK', 'UNCERTAIN', '待确认')
        score = {'event_id':'e','symbol':'NVDA','model_id':'model-v1','prompt_version':'v1','scored_at_utc':'2026-10-02T12:00:00+00:00','sentiment':0.2,'novelty':0.5,'category':'news','impact_horizon':'day','rationale':'依据'}
        event_coverage.ingest_scores(c, [score])
        assert c.execute("select count(*) from impact_scores where symbol='SNDK'").fetchone()[0] == 0
        with pytest.raises(ValueError):
            event_coverage.ingest_scores(c, [{**score, 'model_id': ''}])


def test_export_review_limits_each_symbol_and_contains_evidence(tmp_path):
    with event_store.connect(tmp_path / 'review.db') as c:
        for i in range(25):
            aid = event_store.add_observation(c, source='test', upstream_id=str(i), title=f't{i}')
            event_store.link_event(c, f'e{i}', aid, 'MSFT', 'UNCERTAIN', '待审核')
        rows = event_coverage.export_review(c, ['MSFT'])
        assert len(rows) == 20
        assert rows[0]['evidence_article_id']


def test_report_exposes_failed_runs_and_raw_observations(tmp_path):
    with event_store.connect(tmp_path / 'report.db') as c:
        event_store.add_observation(c, source='x', upstream_id='1', title='metadata', published_date='2026-10-01', time_precision='day')
        c.execute("insert into collection_runs(source,symbol,start_date,end_date,status,error) values ('finnhub','XYZ','2026-10-01','2026-10-07','failed','offline')")
        report = event_coverage.build_report(c)
        assert report['sources']['x']['observations'] == 1
        assert report['runs'][0]['error'] == 'offline'


def test_url_lookup_uses_index(tmp_path):
    with event_store.connect(tmp_path / 'index.db') as c:
        plan = c.execute("EXPLAIN QUERY PLAN " + event_store.ARTICLE_BY_URL_SQL, ('https://example.org/a',)).fetchall()
        assert any('USING INDEX articles_url' in row[3] for row in plan)


def test_html_report_escapes_source_text():
    result = event_coverage.render_html({'sources': {'<script>alert(1)</script>': {}}, 'runs': [], 'limitations': []})
    assert '<script>' not in result
    assert '&lt;script&gt;' in result


def test_manual_import_requires_provenance_and_preserves_unknown_time(tmp_path):
    with event_store.connect(tmp_path / 'manual.db') as c:
        rows = [{'source':'micron_ir','upstream_id':'abc','title':'公告','url':'https://example.org/announcement','published_date':'2026-10-01','time_precision':'day'}]
        assert event_collect.import_manual(c, rows) == 1
        obs = c.execute('select mode,first_seen_at_utc,published_at_utc from source_observations').fetchone()
        assert tuple(obs) == ('manual',None,None)
        with pytest.raises(ValueError):
            event_collect.import_manual(c, [{**rows[0], 'source': ''}])


def test_output_refuses_existing_database_and_files(tmp_path):
    from nvda_sentiment_lab.src.run_event_coverage import main
    db = tmp_path / 'test.db'
    with event_store.connect(db): pass
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    for command in (['report'], ['export-review','--symbol','NVDA']):
        with pytest.raises((FileExistsError, ValueError, SystemExit)):
            main(['--db',str(db), *command, '--output',str(db)])
        assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    existing = tmp_path / 'report.json'
    existing.write_text('keep',encoding='utf-8')
    with pytest.raises((FileExistsError, ValueError, SystemExit)):
        main(['--db',str(db),'report','--output',str(existing)])
    assert existing.read_text(encoding='utf-8') == 'keep'


def test_refuses_articles_impostor_without_modification(tmp_path):
    db = tmp_path / 'impostor.db'
    with sqlite3.connect(db) as c:
        c.execute('create table articles(id integer)')
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        with event_store.connect(db): pass
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_repeated_observation_tracks_each_run_without_changing_first_seen(tmp_path):
    with event_store.connect(tmp_path / 'runs.db') as c:
        for symbol in ('NVDA','MSFT'):
            run = c.execute("insert into collection_runs(source,symbol,status) values ('test',?,'success')",(symbol,)).lastrowid
            event_store.add_observation(c,source='test',upstream_id='1',title='x',first_seen_at_utc='2026-01-01T00:00:00+00:00',run_id=run)
        assert c.execute('select count(*) from observation_runs').fetchone()[0] == 2
        assert c.execute('select first_seen_at_utc from source_observations').fetchone()[0] == '2026-01-01T00:00:00+00:00'


def test_partial_federal_failure_has_correct_status_and_count(tmp_path):
    def fetch(page):
        if page == 2: raise RuntimeError('offline')
        return {'results':[{'document_number':'n1','title':'x','publication_date':'2026-10-01'}], 'total_pages':2}
    with event_store.connect(tmp_path / 'partial.db') as c:
        with pytest.raises(RuntimeError): event_collect.collect_federal_register(c,date(2026,10,1),date(2026,10,2),'backfill',fetch)
        row = c.execute('select status,count from collection_runs').fetchone()
        assert tuple(row) == ('partial',1)


def test_manual_timestamps_are_utc_and_consistent(tmp_path):
    item = {'source':'manual','upstream_id':'1','title':'x','url':'https://example.org/x','published_date':'2026-10-01','time_precision':'second','published_at_utc':'2026-10-01T08:00:00+08:00','first_seen_at_utc':'2026-10-02T08:00:00+08:00'}
    with event_store.connect(tmp_path / 'manual-time.db') as c:
        event_collect.import_manual(c,[item])
        r = c.execute('select published_at_utc,first_seen_at_utc from source_observations').fetchone()
        assert tuple(r) == ('2026-10-01T00:00:00+00:00','2026-10-02T00:00:00+00:00')
        with pytest.raises(ValueError): event_collect.import_manual(c,[{**item,'upstream_id':'2','published_date':'2026-10-02'}])
        with pytest.raises(ValueError): event_collect.import_manual(c,[{**item,'upstream_id':'3','time_precision':'unknown'}])


def test_identified_database_with_changed_schema_is_refused_without_ddl(tmp_path):
    db = tmp_path / 'modified.db'
    with event_store.connect(db): pass
    with sqlite3.connect(db) as c: c.execute('drop table observation_runs')
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        with event_store.connect(db): pass
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_retro_flag_true_is_preserved(tmp_path):
    db = tmp_path / 'retrospective.db'
    with event_store.connect(db) as c:
        a = event_store.add_observation(c,source='x',upstream_id='1',title='x')
        event_store.link_event(c,'e',a,'NVDA','UNCERTAIN','test')
        c.execute("insert into impact_scores(event_id,symbol,legacy_model_slot,is_retrospective) values('e','NVDA','slot',1)")
        assert c.execute('select is_retrospective from impact_scores').fetchone()[0] == 1


def test_existing_output_and_symlink_never_modified(tmp_path):
    from nvda_sentiment_lab.src.run_event_coverage import validate_output, write_new_output
    target = tmp_path / 'target'
    target.write_text('original', encoding='utf-8')
    with pytest.raises(FileExistsError): write_new_output(target, 'replace')
    assert target.read_text(encoding='utf-8') == 'original'
    symlink = tmp_path / 'link'
    try: symlink.symlink_to(target)
    except OSError: pytest.skip('当前平台未授予创建符号链接权限')
    with pytest.raises((FileExistsError,ValueError)): validate_output(symlink,tmp_path / 'db')
    assert target.read_text(encoding='utf-8') == 'original'


def test_partial_finnhub_counts_actual_retained_observations(tmp_path):
    from datetime import datetime, timezone
    ts = int(datetime(2026,10,1,14,tzinfo=timezone.utc).timestamp())
    with event_store.connect(tmp_path / 'fail.db') as c:
        def fetch(start,end):
            return [{'id':1,'datetime':ts,'headline':'ok'}, {'id':2,'datetime':'bad','headline':'bad'}]
        with pytest.raises(ValueError): event_collect.collect_finnhub(c,'NVDA',date(2026,10,1),date(2026,10,1),'backfill',fetch)
        assert tuple(c.execute('select status,count from collection_runs').fetchone()) == ('partial',1)
        assert c.execute('select count(*) from observation_runs').fetchone()[0] == 1


def test_output_parent_junction_is_rejected(tmp_path, monkeypatch):
    from nvda_sentiment_lab.src.run_event_coverage import validate_output
    parent = tmp_path / 'junction'
    parent.mkdir()
    monkeypatch.setattr(type(parent), 'is_junction', lambda p: p == parent)
    with pytest.raises(ValueError): validate_output(parent / 'out.json', tmp_path / 'db')


def test_finnhub_utc_date_across_dst_midnight(tmp_path):
    from datetime import datetime, timezone
    for i, stamp in enumerate(('2026-03-08T04:30:00+00:00','2026-11-01T03:30:00+00:00')):
        dt = datetime.fromisoformat(stamp)
        with event_store.connect(tmp_path / f'dst-{i}.db') as c:
            day = date(2026,3,7) if i == 0 else date(2026,10,31)
            event_collect.collect_finnhub(c,'XYZ',day,day,'backfill',lambda start,end: [{'id':i+1,'datetime':int(dt.timestamp()),'headline':'x'}])
            assert c.execute('select published_date from source_observations').fetchone()[0] == dt.date().isoformat()


def test_sec_exact_time_uses_utc_date(tmp_path):
    filing = {'accessionNumber':['1'], 'form':['8-K'], 'filingDate':['2026-10-01'], 'acceptanceDateTime':['2026-10-01T23:30:00-04:00'], 'primaryDocument':['x.htm']}
    with event_store.connect(tmp_path / 'sec-utc.db') as c:
        event_collect.collect_sec(c,'XYZ','1234',date(2026,10,1),date(2026,10,1),'backfill',lambda: {'filings':{'recent':filing,'files':[]}})
        assert c.execute('select published_date from source_observations').fetchone()[0] == '2026-10-02'


def test_score_time_is_normalized_to_utc(tmp_path):
    with event_store.connect(tmp_path / 'score-utc.db') as c:
        a=event_store.add_observation(c,source='x',upstream_id='1',title='x')
        event_store.link_event(c,'e',a,'MSFT','UNCERTAIN','test')
        event_coverage.ingest_scores(c,[{'event_id':'e','symbol':'MSFT','model_id':'m','prompt_version':'v','scored_at_utc':'2026-10-01T23:30:00-04:00','rationale':'x'}])
        assert c.execute('select scored_at_utc from impact_scores').fetchone()[0] == '2026-10-02T03:30:00+00:00'


def test_legacy_score_naive_time_is_not_utc(tmp_path):
    old = tmp_path / 'old.db'
    with sqlite3.connect(old) as c:
        c.executescript('''create table raw_news(symbol,id,source_tier,provider,source_name,published_ts_utc,published_et,headline,summary,url,dedup_hash); create table event_clusters(cluster_id,symbol,trade_session_date,session_bucket,source_tier,published_ts_utc,published_et,buzz_count,representative_headline,representative_summary,source_list,member_ids_json); create table llm_scores(cluster_id,symbol,model_name,sentiment,novelty,impact_horizon,category,is_retrospective,rationale,scored_at);''')
        c.execute('insert into raw_news values (?,?,?,?,?,?,?,?,?,?,?)', ('NVDA','n','tier','x','news',None,None,'headline','','','x'))
        c.execute('insert into event_clusters values (?,?,?,?,?,?,?,?,?,?,?,?)', ('e','NVDA',None,None,None,None,None,1,'headline','','','["n"]'))
        c.execute('insert into llm_scores values (?,?,?,?,?,?,?,?,?,?)', ('e','NVDA','slot',None,None,None,None,1,'reason','2026-10-01T09:30:00'))
    db = tmp_path / 'new.db'
    event_store.import_legacy(old,db)
    with event_store.connect(db) as c:
        row=c.execute('select scored_at_utc,legacy_scored_at_raw,is_retrospective from impact_scores').fetchone()
        assert tuple(row) == (None,'2026-10-01T09:30:00',1)


def test_sec_naive_acceptance_preserved_without_claiming_utc(tmp_path):
    filing = {'accessionNumber':['1'], 'form':['8-K'], 'filingDate':['2026-10-01'], 'acceptanceDateTime':['2026-10-01T23:30:00'], 'primaryDocument':['x.htm']}
    with event_store.connect(tmp_path / 'sec-naive.db') as c:
        event_collect.collect_sec(c,'XYZ','1234',date(2026,10,1),date(2026,10,1),'backfill',lambda: {'filings':{'recent':filing,'files':[]}})
        row=c.execute('select published_at_utc,published_at_raw,published_date,time_precision from source_observations').fetchone()
        assert tuple(row) == (None,'2026-10-01T23:30:00','2026-10-01','day')
