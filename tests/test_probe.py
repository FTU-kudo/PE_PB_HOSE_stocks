# tests/test_probe.py
"""Probe tiering: --core must survive a statement-API outage, the strict mode must not."""
from scripts import probe


class FakeCore:
    """Price/universe endpoints all healthy."""
    def list_indexes(self):
        return [{"code": "VNINDEX"}, {"code": "VN30"}]
    def list_stocks(self, exchange=None, index_code=None):
        return [{"symbol": "AAA", "type": "ST"}]
    def history(self, ticker, start, end=None):
        return [{"date": "2026-12-04", "c": 10.0}]


class FakeCoreDown:
    def list_indexes(self):
        raise RuntimeError("universe host down")
    def list_stocks(self, exchange=None, index_code=None):
        return []
    def history(self, ticker, start, end=None):
        return []


class FakeStatementsDown:
    def report(self, *a, **k):
        raise RuntimeError("ConnectTimeoutError: ysradarapi timed out")


def test_statements_outage_is_fatal_in_strict_mode(data_dir, monkeypatch, capsys):
    monkeypatch.setattr(probe, "YuantaClient", FakeCore)
    monkeypatch.setattr(probe, "FundamentalsClient", FakeStatementsDown)
    assert probe.main([]) == 1
    out = capsys.readouterr().out
    assert "FAIL report VCB" in out


def test_statements_outage_is_only_a_warning_with_core(data_dir, monkeypatch, capsys):
    monkeypatch.setattr(probe, "YuantaClient", FakeCore)
    monkeypatch.setattr(probe, "FundamentalsClient", FakeStatementsDown)
    assert probe.main(["--core"]) == 0
    out = capsys.readouterr().out
    assert "WARNING report VCB" in out and "FAIL report" not in out
    assert "OK   list_stock_info index_code=VNFIN" in out     # core steps still exercised


def test_core_failure_is_fatal_even_with_core(data_dir, monkeypatch, capsys):
    monkeypatch.setattr(probe, "YuantaClient", FakeCoreDown)
    monkeypatch.setattr(probe, "FundamentalsClient", FakeStatementsDown)
    assert probe.main(["--core"]) == 1
    assert "FAIL list_index" in capsys.readouterr().out
