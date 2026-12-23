import json
from datetime import datetime, timezone

import pytest

from backend.db.core import Database
from backend.db.migrate import application_migrations, migrate
from backend.db.runtime import bind
from backend.services import proxy_service, proxy_sources, proxy_usage, webshare_service

KEY = 'abcdefgh1234'
NOW = datetime(2026, 12, 10, 12, 30, tzinfo=timezone.utc)


@pytest.fixture
def source(tmp_path, monkeypatch):
    path = tmp_path / 'proxy_pool.json'
    path.write_text(json.dumps([]))
    monkeypatch.setattr(proxy_service, 'PROXY_POOL_FILE', path)
    monkeypatch.setattr(proxy_sources, 'LEGACY_KEY_FILE', tmp_path / 'webshare.json')
    proxy_sources.update(proxy_sources.DEFAULT_ID, {'provider': 'webshare', 'api_key': KEY}, verify=lambda key: None)
    proxy_usage._cache.clear()
    return proxy_sources.DEFAULT_ID


@pytest.fixture
def database(tmp_path, source):
    database = Database(tmp_path / 'data' / 'app.sqlite3')
    database.path.parent.mkdir()
    migrate(database, application_migrations())
    with bind(database):
        yield database


class FakeWebshare:
    """Activity: two requests an hour through 1.1.1.1 (one failed) and one through 2.2.2.2, over two pages."""

    def __init__(self):
        self.calls = []
        self.fail_on = None

    def __call__(self, method, path, key=None, **kwargs):
        assert method == 'GET' and key == KEY
        self.calls.append((path, kwargs.get('params')))
        if path == '/v2/subscription/':
            return {'start_date': '2026-12-01T00:00:00Z', 'end_date': '2026-12-31T00:00:00Z', 'plan': 7, 'throttled': True}
        if path == '/v2/subscription/plan/7/':
            return {'bandwidth_limit': 50.0}
        if path == '/v2/stats/':
            assert kwargs['params']['timestamp__lte'] == '2026-12-10T12:30:00Z'
            return [{'timestamp': '2026-12-01T00:00:00Z', 'bandwidth_total': 3 * 10**9, 'requests_total': 10, 'requests_failed': 1},
                    {'timestamp': '2026-12-02T00:00:00Z', 'bandwidth_total': 10**9, 'requests_total': 5, 'requests_failed': 0},
                    {'timestamp': '2026-12-20T00:00:00Z', 'bandwidth_total': 9 * 10**9, 'is_projected': True}]
        if path == '/v2/proxy/activity/':
            hour = kwargs['params']['timestamp__gte']
            if hour == self.fail_on:
                raise webshare_service.WebshareError('Webshare answered 429')
            return {'next': f'{webshare_service.API_BASE}/v2/proxy/activity/?page=2&hour={hour}', 'results': [
                {'proxy_address': '1.1.1.1', 'bytes': 100, 'error_reason': None},
                {'proxy_address': '1.1.1.1', 'bytes': 50, 'error_reason': 'client_connect_forbidden_host'}]}
        if path.startswith(f'{webshare_service.API_BASE}/v2/proxy/activity/?page=2'):
            return {'next': None, 'results': [{'proxy_address': '2.2.2.2', 'bytes': 7},
                                              {'proxy_address': None, 'bytes': 999}]}
        raise AssertionError(path)


def test_source_usage_counts_this_period_against_the_plan_limit(source, monkeypatch):
    fake = FakeWebshare()
    monkeypatch.setattr(webshare_service, '_request', fake)
    usage = proxy_usage.source_usage(source, now=lambda: NOW)
    assert usage['used_bytes'] == 4 * 10**9  # the projected row is left out
    assert usage['limit_bytes'] == 50 * 10**9
    assert usage['throttled'] is True and usage['requests'] == 15 and usage['failed'] == 1
    # 4 GB over 9.52 of 30 days.
    assert usage['projected_bytes'] == round(4 * 10**9 * 30 / (9 + 12.5 / 24))
    assert len(usage['hourly']) == 2 and 'abcdefgh' not in json.dumps(usage)

    # Cached: a second read, even asking to refresh straight away, doesn't call Webshare again.
    calls = len(fake.calls)
    proxy_usage.source_usage(source, refresh=True, now=lambda: NOW)
    assert len(fake.calls) == calls


def test_an_unlimited_plan_has_no_limit(source, monkeypatch):
    fake = FakeWebshare()
    real = fake.__call__
    monkeypatch.setattr(webshare_service, '_request',
                        lambda m, p, k=None, **kw: {'bandwidth_limit': 0} if p.startswith('/v2/subscription/plan/') else real(m, p, k, **kw))
    assert proxy_usage.source_usage(source, now=lambda: NOW)['limit_bytes'] is None


def test_a_source_without_a_key_reports_no_usage(source):
    proxy_sources.update(source, {'api_key': ''})
    with pytest.raises(webshare_service.WebshareError, match='API key'):
        proxy_usage.source_usage(source, now=lambda: NOW)


def test_activity_is_summed_per_ip_and_hour_following_pages(database, source, monkeypatch):
    fake = FakeWebshare()
    monkeypatch.setattr(webshare_service, '_request', fake)
    monkeypatch.setattr(proxy_usage, 'FIRST_SYNC_DAYS', 1 / 8)  # three hours back
    later = datetime(2026, 12, 10, 15, 20, tzinfo=timezone.utc)
    result = proxy_usage.sync_source(source, now=lambda: later)
    # Hours 12, 13 and 14 are closed; 15 isn't.
    assert result == {'hours': 3, 'synced_until': '2026-12-10T15:00:00Z'}
    usage = proxy_usage.proxy_usage(1, now=lambda: later)
    assert usage['by_address'] == {'1.1.1.1': {'bytes': 450, 'requests': 6, 'failed': 3, 'partial': False},
                                   '2.2.2.2': {'bytes': 21, 'requests': 3, 'failed': 0, 'partial': False}}
    assert usage['synced'][source] == {'synced_until': '2026-12-10T15:00:00Z', 'last_error': None}

    # The next run reads the last hour again, which overwrites it rather than adding to it.
    again = proxy_usage.sync_source(source, now=lambda: datetime(2026, 12, 10, 16, 20, tzinfo=timezone.utc))
    assert again == {'hours': 2, 'synced_until': '2026-12-10T16:00:00Z'}
    assert proxy_usage.proxy_usage(1, now=lambda: later)['by_address']['1.1.1.1']['bytes'] == 600


def test_a_failed_hour_keeps_the_cursor_and_the_error(database, source, monkeypatch):
    fake = FakeWebshare()
    fake.fail_on = '2026-12-10T13:00:00Z'
    monkeypatch.setattr(webshare_service, '_request', fake)
    later = datetime(2026, 12, 10, 15, 20, tzinfo=timezone.utc)
    with database.transaction() as db:
        db.execute("INSERT INTO proxy_usage_cursor VALUES(?,?,NULL,0)", (source, '2026-12-10T13:00:00Z'))
    with pytest.raises(webshare_service.WebshareError):
        proxy_usage.sync_source(source, now=lambda: later)
    # 12:00 (the overlap hour) was summed again; 13:00 failed, so the cursor stays at 13:00 with the error.
    assert proxy_usage.sync_state(source) == {'synced_until': '2026-12-10T13:00:00Z', 'last_error': 'Webshare answered 429'}

    fake.fail_on = None
    proxy_usage.sync_source(source, now=lambda: later)
    assert proxy_usage.sync_state(source) == {'synced_until': '2026-12-10T15:00:00Z', 'last_error': None}


def test_old_usage_and_sources_without_a_key_are_pruned(database, source):
    with database.transaction() as db:
        db.executemany("INSERT INTO proxy_usage_hourly VALUES(?,?,?,?,?,?,0)", [
            (source, '1.1.1.1', '2026-08-01T00:00:00Z', 5, 1, 0), (source, '1.1.1.1', '2026-12-09T00:00:00Z', 6, 1, 0)])
        db.executemany("INSERT INTO proxy_usage_cursor VALUES(?,?,NULL,0)", [(source, '2026-12-10T00:00:00Z'),
                                                                              ('deleted', '2026-12-10T00:00:00Z')])
    proxy_usage.prune(now=lambda: NOW)
    with database.read() as db:
        assert [r['hour'] for r in db.execute("SELECT hour FROM proxy_usage_hourly")] == ['2026-12-09T00:00:00Z']
        assert [r['source_id'] for r in db.execute("SELECT source_id FROM proxy_usage_cursor")] == [source]


def test_next_links_outside_the_webshare_api_are_refused(monkeypatch):
    monkeypatch.setattr(webshare_service.httpx, 'request', lambda *a, **k: pytest.fail('sent the key elsewhere'))
    with pytest.raises(webshare_service.WebshareError, match='outside its API'):
        webshare_service._request('GET', 'https://evil.example/v2/proxy/activity/?page=2', KEY)
    with pytest.raises(webshare_service.WebshareError, match='outside its API'):
        webshare_service._request('GET', 'https://proxy.webshare.io/apix/', KEY)
