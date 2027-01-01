import base64
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from parlaybot.dashboard import gather, make_handler, render, _ro_connect

from .test_core import _insert


@pytest.fixture
def server(cfg, db, monkeypatch):
    monkeypatch.setattr('parlaybot.dashboard.ScheduleCache.get', lambda self, **kwargs: {})
    pid = _insert(db, cfg)
    db.update(pid, rationale="<script>alert(1)</script>")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cfg, "admin", "correct-horse-battery"))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def _get(url, user=None, pw=None):
    req = urllib.request.Request(url)
    if user:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode())
    return urllib.request.urlopen(req, timeout=5)


def test_requires_auth(server):
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(server + "/")
    assert e.value.code == 401
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(server + "/", "admin", "wrong")
    assert e.value.code == 401


def test_renders_picks_and_escapes(server):
    body = _get(server + "/", "admin", "correct-horse-battery").read().decode()
    assert "Parlay" in body and "Warriors vs Jazz" in body and "PENDING" in body
    assert "<script>alert(1)</script>" not in body and "&lt;script&gt;" in body


def test_json_and_404(server):
    d = json.loads(_get(server + "/api/parlays", "admin", "correct-horse-battery").read())
    assert d["mode"] == "PAPER" and d["parlays"][0]["legs"][0]["market_slug"] == "gsw-win"
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(server + "/../.env", "admin", "correct-horse-battery")
    assert e.value.code == 404


def test_readonly_connection_cannot_write(cfg, db):
    _insert(db, cfg)
    conn = _ro_connect(cfg.db_path)
    with pytest.raises(Exception):
        conn.execute("UPDATE parlays SET status='FILLED'")


def test_no_database_yet(cfg, tmp_path):
    d = gather(cfg, None)
    assert "No database yet" in render(d)


def test_refuses_weak_password(cfg, monkeypatch):
    from parlaybot.dashboard import serve
    monkeypatch.setenv("DASHBOARD_PASSWORD", "short")
    assert serve(cfg) == 2


def test_login_can_be_off_for_localhost_only(cfg, db, monkeypatch):
    from parlaybot import dashboard
    monkeypatch.setattr('parlaybot.dashboard.ScheduleCache.get', lambda self, **kwargs: {})
    started = []
    monkeypatch.setattr(dashboard, 'ThreadingHTTPServer',
                        lambda address, handler: started.append((address, handler)) or type('S', (), {'serve_forever': lambda self: None})())
    monkeypatch.setenv('DASHBOARD_LOGIN', 'off')
    monkeypatch.delenv('DASHBOARD_PASSWORD', raising=False)
    for host in ('0.0.0.0', '::', '10.0.0.5'):
        monkeypatch.setenv('DASHBOARD_HOST', host)
        assert dashboard.serve(cfg) == 2
    monkeypatch.delenv('DASHBOARD_HOST')
    assert dashboard.serve(cfg) == 2 and not started
    monkeypatch.setenv('DASHBOARD_HOST', '127.0.0.1')
    assert dashboard.serve(cfg) == 0 and started[0][0][0] == '127.0.0.1'

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), started[0][1])
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{httpd.server_port}/'
    try:
        assert _get(url).status == 200
        for name, code in (('localhost:8095', 200), ('evil.example', 403), ('localhost.evil.example:8095', 403), ('[', 403)):
            request = urllib.request.Request(url, headers={'Host': name})
            try:
                seen = urllib.request.urlopen(request, timeout=5).status
            except urllib.error.HTTPError as error:
                seen = error.code
            assert seen == code, name
        with pytest.raises(urllib.error.HTTPError) as e:       # generating picks still needs the page's own token
            urllib.request.urlopen(urllib.request.Request(url + 'strategies/a/generate', data=b'csrf=bad'), timeout=5)
        assert e.value.code == 403
    finally:
        httpd.shutdown()
