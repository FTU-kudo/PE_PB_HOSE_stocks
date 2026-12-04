# tests/test_classification.py
from scripts import config as C
from scripts.classification import load_classification, load_icb_maps, sector_map_from_indexes


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def test_icb_levels_and_layers(tmp_path):
    icb = _write(tmp_path / "industry.csv",
                 "symbol,organ_name,com_type_code,icb_level,icb_code,icb_name\n"
                 "AAA,co,CT,1,7000,Tài chính\n"
                 "AAA,co,CT,2,7110,Ngân hàng\n"
                 "AAA,co,CT,4,7120,Ngân hàng\n"
                 "BBB,co,CT,2,6730,Bất động sản\n"          # no level 4 -> level 3 fallback
                 "BBB,co,CT,3,6731,Bất động sản Khu công nghiệp\n")
    flat = _write(tmp_path / "sectors.csv",
                  "symbol,industry_code,industry_name\n"
                  "CCC,10,Bất động sản\n")
    cls = load_classification(tickers=["AAA", "BBB", "CCC", "DDD", "VIC"],
                              icb_path=icb, flat_path=flat)
    r = cls.set_index("symbol")
    assert r.loc["AAA", "sector"] == "Ngân hàng" and r.loc["AAA", "industry"] == "Ngân hàng"
    assert r.loc["BBB", "sector"] == "Bất động sản" and r.loc["BBB", "industry"] == "Bất động sản Khu công nghiệp"
    assert r.loc["CCC", "sector"] == C.UNCLASSIFIED and r.loc["CCC", "industry"] == "Bất động sản"   # flat fallback
    assert r.loc["DDD", "sector"] == C.UNCLASSIFIED and r.loc["DDD", "industry"] == ""
    assert r.loc["VIC", "group"] == C.VINGROUP_GROUP                                             # special group wins
    assert list(cls.columns) == ["symbol", "sector", "industry", "group"]


def test_missing_files_are_tolerated(tmp_path):
    cls = load_classification(tickers=["AAA"], icb_path=tmp_path / "no.csv", flat_path=tmp_path / "no2.csv")
    assert cls.iloc[0]["sector"] == C.UNCLASSIFIED


class FakeIndexClient:
    def __init__(self, fail=()):
        self.fail = set(fail)

    def list_stocks(self, exchange=None, index_code=None):
        if index_code in self.fail:
            raise RuntimeError("boom")
        return [{"symbol": "NEW", "exchange": "HSX", "type": "ST"}] if index_code == "VNFIN" else []


def test_sector_index_fallback_and_failure_tolerance(tmp_path):
    idx = sector_map_from_indexes(FakeIndexClient(fail={"VNIT", "VNCOND"}))
    assert idx == {"NEW": "Financials"}                       # only the successful index contributed
    cls = load_classification(client=FakeIndexClient(), tickers=["NEW"],
                              icb_path=tmp_path / "no.csv", flat_path=tmp_path / "no2.csv")
    assert cls.iloc[0]["sector"] == "Financials" and cls.iloc[0]["group"] == "Financials"


def test_load_icb_maps_reads_real_repo_file():
    # the committed industry.csv must keep working: it is the primary sector source
    m = load_icb_maps()
    assert m, "industry.csv missing or empty"
    sample = m.get("VCB") or next(iter(m.values()))
    assert sample.get("sector")
