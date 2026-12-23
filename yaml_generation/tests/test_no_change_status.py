"""An incremental run with no new Fivetran sync since the last passed run is NO CHANGE, not FAIL. Other stops stay FAIL."""
import pandas as pd
import pytest
import yaml

from utils.exceptions import FreshnessCheckError, NoNewDataError, NoNewSyncError, NoSyncDates
from utils.utility import data_context
from validators import count_validation, data_validation


@pytest.mark.parametrize("error, status", [(NoNewSyncError, "NO CHANGE"), (FreshnessCheckError, "FAIL"),
                                           (NoNewDataError, "FAIL"), (NoSyncDates, "FAIL")])
@pytest.mark.parametrize("module, run, name", [(count_validation, "validate_count", "count_validation"),
                                               (data_validation, "validate_data", "data_validation")])
def test_status(tmp_path, monkeypatch, module, run, name, error, status):
    def stop(*a):
        raise error("stopped")

    monkeypatch.setattr(module, "get_incremental_dates", stop)
    monkeypatch.setattr(module, "get_database", lambda *a: None)
    query = "select id from units where updated_at >= :start_time and updated_at <= :end_time"
    config = tmp_path / "units.yaml"
    config.write_text(yaml.safe_dump({"tables": {"units": {"validations": {name: {
        "source": "postgres", "target": "snowflake", "sourcequery": query, "targetquery": query,
        "source_table_name": "units", "target_table_name": "units", "sourcecolumn": "id", "targetcolumn": "id"}}}}}))
    layer = "bronze_postgres_edge"
    ctx = data_context()(run_id="r1", run_at="now", validation_dirs=[name], layer_type=[layer],
                         outputpaths={name: str(tmp_path)}, configpaths={name: [str(config)]}, BASE_DIR=str(tmp_path),
                         environment="dev", tables=["all"], run_type="incremental", masterfilepath={layer: "unused.xlsx"})
    assert getattr(module, run)(ctx) == (0, False)
    summary = (pd.read_csv(tmp_path / f"{name}_summary.csv") if module is count_validation
               else pd.read_excel(tmp_path / f"{name}_result_summary.xlsx"))
    assert summary["status"].tolist() == [status]
