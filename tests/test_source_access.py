import ipaddress
import urllib.error
import pytest
from .test_dashboard import server,_get

@pytest.mark.parametrize("ip,code",[("127.0.0.1",200),("100.64.0.1",200),("100.127.255.255",200),("100.128.0.1",403),("203.0.113.5",403)])
def test_manual_route_source(server,monkeypatch,ip,code):
    original=ipaddress.ip_address
    monkeypatch.setattr(ipaddress,"ip_address",lambda value:original(ip))
    try:
        with _get(server+"/parlays/1/bet","admin","correct-horse-battery") as response:
            status=response.status
    except urllib.error.HTTPError as e:status=e.code
    assert status==code
