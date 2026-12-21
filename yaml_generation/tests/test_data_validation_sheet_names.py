"""A mismatch on a column longer than Excel's 31-character sheet limit (Edge tenant) gets a start..end sheet name."""
import pandas as pd
import yaml

from utils.utility import data_context
from validators import data_validation as dv

LONG = "ihowmanyotherstoragecosdidyoucontact"


def test_a_long_column_mismatch_gets_a_shortened_sheet_named_in_column_counts(tmp_path, monkeypatch):
    rows = {"postgres": [("1", "a", "x")], "snowflake": [("1", "b", "x")]}

    class Fake:
        def __init__(self, side):
            self.side = side

        def execute_query(self, sql):
            return pd.DataFrame(rows[self.side], columns=["id", LONG, "name"])

    monkeypatch.setattr(dv, "get_database", lambda db_type, *a: Fake(db_type))
    monkeypatch.setattr(dv, "get_max_sync_date", lambda *a: None)
    config = tmp_path / "tenant.yaml"
    config.write_text(yaml.safe_dump({"tables": {"tenant": {"validations": {"data": {
        "source": "postgres", "target": "snowflake", "sourcequery": "select 1", "targetquery": "select 1",
        "source_table_name": "tenant", "target_table_name": "TENANT", "sourcecolumn": "id", "targetcolumn": "id"}}}}}))
    out = tmp_path / "out"
    out.mkdir()
    ctx = data_context()(run_id="r1", run_at="now", validation_dirs=["data_validation"], layer_type=["bronze_postgres_edge"],
                         outputpaths={"data_validation": str(out)}, configpaths={"data_validation": [str(config)]},
                         BASE_DIR=str(tmp_path), environment="dev", tables=["all"], masterfilepath={"bronze_postgres_edge": ""})
    assert dv.validate_data(ctx) == (1, False)
    book = pd.ExcelFile(out / "tenant_result.xlsx")
    assert "ihowmanyothersto..didyoucontact" in book.sheet_names
    counts = pd.read_excel(book, sheet_name="column_counts")
    assert counts.loc[0, "Column Name"] == LONG and counts.loc[0, "Sheet Name"] == "ihowmanyothersto..didyoucontact"
