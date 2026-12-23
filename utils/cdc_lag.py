# CHANGE: CDC lag (draft, 2026-12-21). SQL Server sources with CDC (SiteLink): which failing keys changed after the last
# Fivetran sync. Labels rows only; the status stays FAIL.
import pandas as pd
from utils.utility import get_logger

logger = get_logger(__name__)


def cdc_changed_after_sync(source_obj, schema, table, key_cols, sync_date):
    """{key: last CDC commit (UTC)} for keys committed after sync_date; None when CDC cannot tell (not tracked, history gone)."""
    sync = pd.Timestamp(sync_date)
    if sync.tzinfo is not None:
        sync = sync.tz_convert("UTC").tz_localize(None)   # server clock is UTC, like _fivetran_synced
    sync = sync.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

    ci = source_obj.execute_query(f"""
        SELECT TOP 1 capture_instance,
               sys.fn_cdc_map_lsn_to_time(sys.fn_cdc_get_min_lsn(capture_instance)) AS min_time
        FROM cdc.change_tables WHERE source_object_id = OBJECT_ID('[{schema}].[{table}]')
        ORDER BY create_date DESC""")
    if ci.empty:
        logger.info("CDC lag: %s.%s is not tracked by CDC", schema, table)
        return None
    capture, min_time = ci.iloc[0, 0], ci.iloc[0, 1]
    if pd.notna(min_time) and pd.Timestamp(min_time) > pd.Timestamp(sync):
        logger.info("CDC lag: %s history starts %s, after the sync %s; cannot tell", capture, min_time, sync)
        return None

    keys = ", ".join(f"CAST([{k}] AS NVARCHAR(4000)) AS [{k}]" for k in key_cols)
    group = ", ".join(f"CAST([{k}] AS NVARCHAR(4000))" for k in key_cols)
    df = source_obj.execute_query(f"""
        SELECT {keys}, MAX(sys.fn_cdc_map_lsn_to_time(__$start_lsn)) AS last_commit_utc
        FROM cdc.[{capture}_CT]
        WHERE __$start_lsn > ISNULL(sys.fn_cdc_map_time_to_lsn('largest less than or equal', '{sync}'), 0x00)
        GROUP BY {group}""")
    logger.info("CDC lag: %s keys of %s.%s changed after the sync %s UTC", len(df), schema, table, sync)
    labels = df.iloc[:, 0] if len(key_cols) == 1 else df.iloc[:, :len(key_cols)].apply(tuple, axis=1)
    return dict(zip(labels.astype(str) if len(key_cols) == 1 else labels, df["last_commit_utc"].astype(str)))


def label_rows(df, n_keys, changed):
    """Adds changed_after_sync (Yes/No) and cdc_last_commit_utc; the first n_keys columns of df are the key."""
    if changed is None or df.empty:
        return df
    keys = df.iloc[:, 0].astype(str) if n_keys == 1 else df.iloc[:, :n_keys].astype(str).apply(tuple, axis=1)
    df = df.copy()
    df["changed_after_sync"] = keys.map(lambda k: "Yes" if k in changed else "No")
    df["cdc_last_commit_utc"] = keys.map(lambda k: changed.get(k, ""))
    return df
