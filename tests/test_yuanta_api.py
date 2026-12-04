# tests/test_yuanta_api.py
from datetime import date

import pytest

from scripts.yuanta_api import (
    YuantaAPIError, YuantaClient, challenge_redirect, parse_history, parse_index_list, parse_stock_list,
)

HOST = "https://ysradar.yuanta.com.vn"
CHALLENGE = ('<html><head><title>Attention Required</title></head><body><script>window.location.href='
             f'"{HOST}/api/v3/market_data/price_board/index/list_index?jskey=B0C9rGJdyLmkSISF5PDt3AZVjC%2B"'
             "</script></body></html>")


# ---------------------------------------------------------------- parsers
def test_parse_stock_list_filters_and_dedupes():
    payload = {"success": True, "response": [
        {"StockCode": "VIC", "Exchange": "HSX", "SymbolType": "ST", "LastMP": 240.0},
        {"StockCode": "vic", "Exchange": "HSX", "SymbolType": "ST", "LastMP": 240.0},   # duplicate
        {"StockCode": "", "Exchange": "HSX", "SymbolType": "ST"},                       # empty
        {"StockCode": "VCB", "Exchange": "HSX", "SymbolType": "OTC"},                   # kept (filtering happens upstream)
    ]}
    out = parse_stock_list(payload)
    assert [s["symbol"] for s in out] == ["VIC", "VCB"]
    assert out[0]["type"] == "ST" and out[0]["last_mp"] == 240.0


def test_parse_stock_list_rejects_bad_payload():
    with pytest.raises(YuantaAPIError):
        parse_stock_list({"success": False})
    assert parse_stock_list({"success": True, "response": None}) == []


def test_parse_index_list():
    payload = {"success": True, "response": [
        {"IndexCode": "VN30", "IndexName": "VN30", "OrderID": 2},
        {"IndexCode": "VNINDEX", "IndexName": "VN-INDEX", "OrderID": 1},
    ]}
    assert [i["code"] for i in parse_index_list(payload)] == ["VNINDEX", "VN30"]   # sorted by OrderID


def test_parse_history_bars_layout():
    payload = {"s": "ok", "bars": [
        {"t": 1577923200, "o": 51.0, "h": 52.0, "l": 50.5, "c": 51.5, "v": 1000},     # 2020-01-02
        {"t": 1578009600, "o": 51.5, "h": 53.0, "l": 51.0, "c": 52.5, "v": 1200},     # 2020-01-03
        {"t": 1578009600, "o": 1, "h": 1, "l": 1, "c": 9.9, "v": 5},                  # duplicate date: last wins
    ]}
    bars = parse_history(payload)
    assert [b["date"] for b in bars] == [date(2020, 1, 2), date(2020, 1, 3)]
    assert bars[1]["c"] == 9.9 and bars[1]["h"] == max(1, 1, 1, 9.9)


def test_parse_history_drops_bad_bars_and_accepts_udf_layout():
    payload = {"s": "ok", "t": [1577923200, 1578009600, 1578096000],
               "o": [51.0, None, 52.0], "h": [52.0, 53.0, 53.0], "l": [50.0, 51.0, 51.0],
               "c": [51.5, 52.5, None], "v": [1000, 1200, 900]}
    bars = parse_history(payload)
    assert [b["date"] for b in bars] == [date(2020, 1, 2)]      # only the fully valid bar survives
    assert parse_history({"s": "no_data"}) == []
    with pytest.raises(YuantaAPIError):
        parse_history({"s": "error"})


# ---------------------------------------------------------------- edge challenge
def test_parse_challenge():
    assert challenge_redirect(CHALLENGE).endswith("?jskey=B0C9rGJdyLmkSISF5PDt3AZVjC%2B")
    assert challenge_redirect('{"success": true}') is None


def test_challenge_must_stay_on_api_host():
    evil = CHALLENGE.replace("ysradar.yuanta.com.vn", "evil.example.com")
    assert challenge_redirect(evil) is None


class Resp:
    def __init__(self, text="", status=200, url="u", payload=None):
        self.text, self.status_code, self.url, self.reason, self.headers = text, status, url, "OK", {"content-type": "x"}
        self._p = payload

    def json(self):
        if self._p is None:
            raise ValueError("no json")
        return self._p


class Sess:
    def __init__(self, responses):
        self.responses, self.urls = list(responses), []

    def get(self, url, params=None, timeout=None):
        self.urls.append(url)
        return self.responses.pop(0)


def test_client_follows_challenge_then_gets_json():
    ok = {"success": True, "response": [{"IndexCode": "VNINDEX", "IndexName": "VN-INDEX", "OrderID": 1}]}
    s = Sess([Resp(CHALLENGE), Resp(payload=ok, text='{"success":true}')])
    assert YuantaClient(session=s).list_indexes()[0]["code"] == "VNINDEX"
    assert len(s.urls) == 2 and "jskey=" in s.urls[1]


def test_client_gives_up_after_max_hops():
    s = Sess([Resp(CHALLENGE)] * 6)
    with pytest.raises(YuantaAPIError, match="non-JSON"):
        YuantaClient(session=s).list_indexes()
    assert len(s.urls) == 4  # 1 request + 3 hops
