# CHANGE: CDC lag (draft). Checks the CDC lookup and row labels without a database.
import pandas as pd
from utils.cdc_lag import cdc_changed_after_sync, label_rows


class FakeMssql:
    def __init__(self): self.queries = []
    def execute_query(self, q):
        self.queries.append(q)
        if "cdc.change_tables" in q:
            return pd.DataFrame({"capture_instance": ["dbo_Units"], "min_time": [pd.Timestamp("2026-12-15 01:55")]})
        return pd.DataFrame({"unitid": ["33348", "33404"], "last_commit_utc": [pd.Timestamp("2026-12-17 12:37:32.733")] * 2})


def test_changed_keys_and_labels():
    db = FakeMssql()
    changed = cdc_changed_after_sync(db, "dbo", "units", ["unitid"], "2026-12-17 12:23:10.000 +0000")
    assert set(changed) == {"33348", "33404"}
    assert "'2026-12-17 12:23:10.000'" in db.queries[1] and "cdc.[dbo_Units_CT]" in db.queries[1]
    df = label_rows(pd.DataFrame({"unitid": ["33348", "1"], "self": ["a", "b"]}), 1, changed)
    assert df["changed_after_sync"].tolist() == ["Yes", "No"]


def test_history_gone_or_not_tracked_gives_none():
    db = FakeMssql()
    assert cdc_changed_after_sync(db, "dbo", "units", ["unitid"], "2026-12-01 00:00:00") is None
    class NotTracked(FakeMssql):
        def execute_query(self, q): return pd.DataFrame()
    assert cdc_changed_after_sync(NotTracked(), "dbo", "units", ["unitid"], "2026-12-17 12:00:00") is None
    assert label_rows(pd.DataFrame({"unitid": ["1"]}), 1, None).columns.tolist() == ["unitid"]
