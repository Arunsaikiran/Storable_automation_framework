import yaml
from db.factory import get_database
from utils.utility import get_logger, create_summary, get_incremental_dates, update_control_table, get_max_sync_date
from utils.exceptions import NoNewDataError,NoNewSyncError,FreshnessCheckError,NoSyncDates
# CHANGE: YAML generation. Flattens the json_columns of a generated YAML (jsonb, json, hstore) before the comparison.
from utils.json_normalize import flatten_columns
# CHANGE: CDC lag (draft). Labels SiteLink failing rows that changed after the last Fivetran sync.
from utils.cdc_lag import cdc_changed_after_sync, label_rows
from datetime import datetime
import time
import pyodbc
import psycopg2
import traceback
import os
import pandas as pd

logger = get_logger(__name__)

def validate_data(ctx):
    run_id = ctx.run_id
    run_at = ctx.run_at
    layer = ctx.layer_type
    outputpaths = ctx.outputpaths
    configpaths = ctx.configpaths
    masterfilepath = ctx.masterfilepath
    BASE_DIR = ctx.BASE_DIR
    environment = ctx.environment
    tables = ctx.tables
    run_type = ctx.run_type
    report_pack = ctx.report_pack
    # CHANGE: YAML generation. The generated-YAML flag is no longer read here: every incremental YAML uses the freshness check.
    failure_count = 0
    system_error = False

    validation = "data_validation"
    output_path = outputpaths[validation]
    config_path_yaml = configpaths[validation]
    logger.info("Processing validation type: %s", validation)
    logger.debug("Output path: %s", output_path)
    logger.debug("Config path: %s", config_path_yaml)

    control_table_path = masterfilepath[layer[0]]

    for yamlfile in config_path_yaml:
        with open(yamlfile) as f:
            config = yaml.safe_load(f)
        logger.info("Loaded configuration: %s", config_path_yaml)

        if "all" in tables:
            tables_to_process = config["tables"].items()
        else:
            tables_to_process = [
                (table, config["tables"][table]) for table in tables if table in config["tables"]]
            if len(tables_to_process) == 0:
                raise ValueError("No tables found to process.")

        for table_name, table_config in tables_to_process:
            logger.info("Processing table: %s", table_name)
            filepath = os.path.join(output_path,f"{table_name}_result.xlsx")

            for validation_name, validation_config in table_config["validations"].items():
                logger.debug("Validation configuration: %s", validation_name)
                source = validation_config.get("source")
                source_query = validation_config.get("sourcequery")

                target = validation_config.get("target")
                target_query = validation_config.get("targetquery")
                # CHANGE: YAML generation. schema_env is now passed for qat and prod too, as readme.md lists it (QAT, PRD). Before,
                # a query with {schema_env} failed with KeyError on those two. local stays DEV, as before.
                ENV_MAP = {
                    "dev":  ("DEV", "DEV"),
                    "stg":  ("STG", "STAGING"),
                    "qat":  ("QAT", "QAT"),
                    "prod": ("PRD", "PRD"),
                }
                env_value, schema_env_value = ENV_MAP.get(environment, ("DEV", "DEV"))
                target_query = target_query.format(env=env_value, schema_env=schema_env_value)
                # CHANGE: YAML generation (16/11/2026). {env} on the source side too (e.g. {env}_NEWBOOK_AU_BRONZE), same values as the target.
                source_query = source_query.replace("{env}", {"stg": "STG", "qat": "QAT", "prod": "PRD"}.get(environment, "DEV"))

                source_table_name = validation_config.get("source_table_name",'')
                target_table_name = validation_config.get("target_table_name",'')
                sourcecolumn = validation_config.get("sourcecolumn",'').lower()
                targetcolumn = validation_config.get("targetcolumn",'').lower()

                report_tile = None
                test_case = None
                summary = None
                if layer[0] == "reports":
                    report_tile = validation_config.get("report_tile")
                    test_case = validation_config.get("test_case")
                    source_table_name = table_name
                    summary = validation_config.get("summary")

                sync_date = None
                max_updated_at = None   # CHANGE: YAML generation (F2 option A). Set only by an incremental window.
                try:
                    batch_start_time = datetime.now()
                    source_df = pd.DataFrame()
                    target_df = pd.DataFrame()
                    source_obj = get_database(source,BASE_DIR,environment)
                    target_obj = get_database(target,BASE_DIR,environment)  
                    # CHANGE: YAML generation (07/12/2026). An incremental query with no window (incremental_load_type full)
                    # runs as historical: whole table, no freshness check, control table updated on PASS.
                    if run_type == "historical" or ":start_time" not in source_query + target_query:
                        # Capture the target sync watermark BEFORE the comparison so rows synced meanwhile are not marked validated
                        try:
                            sync_date = get_max_sync_date(target_obj,target_table_name,control_table_path,layer[0],environment)
                        except Exception:
                            logger.warning("Could not fetch sync date for table=%s; control table will not be updated",table_name,exc_info=True)
                            sync_date = None
                        #source
                        logger.info("Executing source query for table %s", table_name)
                        logger.debug("Source query: %s", source_query)
                        obj = get_database(source,BASE_DIR,environment)
                        source_df = obj.execute_query(source_query)
                        source_df = source_df.astype(str)

                        #target
                        logger.info("Executing target query for table %s", table_name)
                        logger.debug("Target query: %s", target_query)
                        obj = get_database(target,BASE_DIR,environment)
                        target_df = obj.execute_query(target_query)
                        target_df = target_df.astype(str)

                    elif run_type == "incremental":
                        # CHANGE: YAML generation. The freshness check also runs for a generated YAML: its queries hold the
                        # same :start_time and :end_time placeholders as a hand-written one.
                        #Check freshness, then get the latest sync date (fivetran) and previous sync date (control table)
                        max_updated_at,min_updated_at,sync_date = get_incremental_dates(BASE_DIR,source_obj,target_obj,source_table_name,target_table_name,control_table_path,layer[0],environment,'data')
                        for key, value in {
                            "start_time": min_updated_at,
                            "end_time": max_updated_at
                        }.items():
                            source_query = source_query.replace(f":{key}", f"'{value}'")
                            target_query = target_query.replace(f":{key}", f"'{value}'")
                        logger.info("Executing source query for table %s", table_name)
                        logger.debug("Source query: %s", source_query)
                        source_df = source_obj.execute_query(source_query)
                        source_df = source_df.astype(str)
                        logger.info("Executing target query for table %s", table_name)
                        logger.debug("Target query: %s", target_query)
                        target_df = target_obj.execute_query(target_query)
                        target_df = target_df.astype(str)


                    source_df.columns = source_df.columns.str.strip().str.lower()
                    target_df.columns = target_df.columns.str.strip().str.lower()
                    # CHANGE: YAML generation. json_columns (only a generated YAML has them) are compared as flattened text, on both sides.
                    source_df = flatten_columns(source_df, validation_config.get("json_columns"))
                    target_df = flatten_columns(target_df, validation_config.get("json_columns"))

                    source_rows = len(source_df)
                    target_rows = len(target_df)
                    sourcecolumn = sourcecolumn.split(',')
                    source_df = source_df.set_index(sourcecolumn)
                    targetcolumn = targetcolumn.split(',')
                    target_df = target_df.set_index(targetcolumn)
                    source_df = source_df.sort_values(sourcecolumn)
                    target_df = target_df.sort_values(targetcolumn)
                    logger.debug("Source row count: %s", source_rows)
                    logger.debug("Target row count: %s", target_rows)

                    if source_df.equals(target_df):
                        logger.info("Match/Mismatch: Match")
                        # CHANGE: YAML generation. 0 rows on both sides is NO DATA, not PASS: nothing was compared.
                        status = "PASS" if source_rows else "NO DATA"
                        logger.info(
                        "Validation passed for table=%s for the validation=%s",
                        table_name,
                        validation_name
                        )
                        logger.info("Creating summary file")
                        batch_end_time = datetime.now()
                        diff_batch = batch_end_time - batch_start_time
                        batch_start_time_str = batch_start_time.strftime("%H:%M:%S")
                        batch_end_time_str = batch_end_time.strftime("%H:%M:%S")
                        total_batch_time_taken = time.strftime("%H:%M:%S",time.gmtime(diff_batch.total_seconds()))
                        create_summary(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,source_rows,target_rows,filepath,batch_start_time_str,batch_end_time_str,total_batch_time_taken,layer_type=layer[0],report_pack=report_pack[0] if layer[0] == "reports" else None,report_tile=report_tile,test_case=test_case,summary=summary)

                        if sync_date is not None:
                            logger.info("Updating control table")
                            update_control_table(control_table_path,target_table_name,layer[0],'data',sync_date,environment,window_end=max_updated_at)

                    else:
                        logger.info("Match/Mismatch: Mismatch")
                        status = "FAIL"
                        logger.warning(
                        "Validation failed for table=%s validation=%s",
                        table_name,
                        validation_name
                        )
                        failure_count += 1
                        logger.info("Current failure count: %s", failure_count)
    
                        logger.info("Saving mismatch data to %s", filepath)

                        missing_in_source = target_df.index.difference(source_df.index)
                        missing_in_source_df = missing_in_source.to_frame(index=False)
                        missing_in_source = len(missing_in_source.to_list())
                        logger.info("Count of ID's missing_in_source: %s",missing_in_source)
                        missing_in_target = source_df.index.difference(target_df.index)
                        missing_in_target_df = missing_in_target.to_frame(index=False)
                        missing_in_target = len(missing_in_target.to_list())
                        logger.info("Count of ID's missing_in_target: %s",missing_in_target)

                        common_idx = source_df.index.intersection(target_df.index)
                        logger.info("Count of ID's common: %s",len(common_idx.to_list()))

                        logger.debug(
                        "Comparing source and target data for table=%s",table_name)

                        diff_df = (source_df.loc[common_idx].sort_index().compare(target_df.loc[common_idx].sort_index()                    # type: ignore
                        ))
                        mismatch_count = len(diff_df)

                        # CHANGE: CDC lag (draft). SiteLink (mssql) only: label failing keys CDC committed after the last sync.
                        # Status stays FAIL; the reason goes to the summary's failure_reason.
                        changed, failure_reason = None, None
                        if source == "mssql" and sync_date is not None:
                            try:
                                changed = cdc_changed_after_sync(source_obj, validation_config.get("source_schema", "dbo"), source_table_name, sourcecolumn, sync_date)
                            except Exception:
                                logger.warning("CDC lag check failed for table=%s", table_name, exc_info=True)
                        if changed is not None:
                            failing = set(diff_df.index) | set(source_df.index.symmetric_difference(target_df.index))
                            n_changed = len(failing & changed.keys())
                            failure_reason = (f"CDC: {n_changed} of {len(failing)} failing row(s) changed in SiteLink after the last sync ({sync_date})"
                                              + ("; all sync lag" if failing and n_changed == len(failing) else "; the rest are not sync lag"))
                            missing_in_source_df = label_rows(missing_in_source_df, len(sourcecolumn), changed)
                            missing_in_target_df = label_rows(missing_in_target_df, len(sourcecolumn), changed)

                        writer_kwargs = {
                            "engine": "openpyxl",
                            "mode": "a" if os.path.exists(filepath) else "w"
                        }
                        if writer_kwargs["mode"] == "a":
                            writer_kwargs["if_sheet_exists"] = "replace"

                        with pd.ExcelWriter(filepath, **writer_kwargs) as writer:
                            sheets_written = 0
                            columns = set()
                            summary = []
                            if not diff_df.empty:
                                for i in diff_df.columns.to_list():
                                    columns.add(i[0])
                                for col in columns:
                                    col_df =  diff_df.loc[:,col]
                                    col_df = col_df.reset_index()
                                    col_df = col_df[col_df.notna().all(axis=1)]
                                    col_df = label_rows(col_df, len(sourcecolumn), changed)   # CHANGE: CDC lag (draft)
                                    col_df_count = len(col_df)
                                    failure_percentage = round((col_df_count / mismatch_count) * 100, 2)
                                    #col_df.iloc[:2000].to_excel(writer, sheet_name=col.rsplit('_', 1)[0], index=False)
                                    # CHANGE: YAML generation. Excel caps sheet names at 31 characters, so a longer
                                    # column keeps its start and end (iHowManyOtherSto..DidYouContact); column_counts maps it back.
                                    sheet = col if len(col) <= 31 else f"{col[:16]}..{col[-13:]}"
                                    if sheet in (s["Sheet Name"] for s in summary):
                                        raise ValueError(f"Columns {col} and another both shorten to sheet name {sheet}")
                                    col_df.iloc[:2000].to_excel(writer, sheet_name=sheet, index=False)
                                    sheets_written += 1
                                    summary.append({"Column Name":col,"Sheet Name":sheet,"Count":col_df_count,"Failure Percentage":failure_percentage})
                                counts_df = pd.DataFrame(summary)                                    
                                #counts_df = pd.DataFrame(d.items(),index=None,columns=['Column Name','Count'])
                                counts_df.to_excel(writer, sheet_name="column_counts", index=False)

                            if not missing_in_source_df.empty:
                                missing_in_source_df.iloc[:2000].to_excel(
                                    writer,
                                    sheet_name="Missing_in_Source",
                                    index=False
                                )
                                sheets_written += 1

                            if not missing_in_target_df.empty:
                                missing_in_target_df.iloc[:2000].to_excel(
                                    writer,
                                    sheet_name="Missing_in_Target",
                                    index=False
                                )
                                sheets_written += 1

                            if sheets_written == 0:
                                pd.DataFrame({"Message": ["No differences found"]}).to_excel(
                                    writer,
                                    sheet_name="Summary",
                                    index=False
                                )

                        logger.info("Creating summary file")
                        batch_end_time = datetime.now()
                        diff_batch = batch_end_time - batch_start_time
                        batch_start_time_str = batch_start_time.strftime("%H:%M:%S")
                        batch_end_time_str = batch_end_time.strftime("%H:%M:%S")
                        total_batch_time_taken = time.strftime("%H:%M:%S",time.gmtime(diff_batch.total_seconds()))
                        create_summary(run_at,run_id,validation_name,table_name,source,target_table_name,target,status,output_path,source_rows,target_rows,filepath,batch_start_time_str,batch_end_time_str,total_batch_time_taken,missing_in_source,missing_in_target,mismatch_count,layer_type=layer[0],report_pack=report_pack[0] if layer[0] == "reports" else None,report_tile=report_tile if layer[0] == "reports" else None,test_case=test_case if layer[0] == "reports" else None,summary=summary if layer[0] == "reports" else None,failure_reason=failure_reason)   # CHANGE: CDC lag (draft)
                        # CHANGE: YAML generation. As on PASS, the control table is updated only when there is a freshness watermark.
                        # A historical run has no sync date, and writing it would store 'None' as the watermark.
                        # Dont update control table on a failure
                        # if sync_date is not None:
                        #     logger.info("Updating control table")
                        #     update_control_table(control_table_path,target_table_name,layer[0],'data',sync_date)
                        print("+"*100)

                except NoSyncDates as e:
                    error_message = e
                    logger.info("Skipping table=%s validation=%s: %s", table_name, validation_name, e)
                    status = "FAIL"
                    # CHANGE: YAML generation. Was create_summary_count, which exists only in count_validation.py (NameError).
                    create_summary(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0],report_pack=report_pack[0] if layer[0] == "reports" else None,report_tile=report_tile,test_case=test_case,summary=summary)
                    continue

                except FreshnessCheckError as e:
                    error_message = e
                    logger.info("Skipping table=%s validation=%s: %s", table_name, validation_name, e)
                    status = "FAIL"
                    create_summary(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0],report_pack=report_pack[0] if layer[0] == "reports" else None,report_tile=report_tile,test_case=test_case,summary=summary)
                    continue

                except NoNewSyncError as e:
                    error_message = e
                    logger.info("Skipping table=%s validation=%s: %s", table_name, validation_name, e)
                    status = "NO CHANGE"   # CHANGE: 23/12/2026. Nothing synced since the last passed run, so not a failure.
                    create_summary(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0],report_pack=report_pack[0] if layer[0] == "reports" else None,report_tile=report_tile,test_case=test_case,summary=summary)
                    continue

                except NoNewDataError as e:
                    error_message = e
                    logger.info("Skipping table=%s validation=%s: %s", table_name, validation_name, e)
                    status = "FAIL"
                    create_summary(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0],report_pack=report_pack[0] if layer[0] == "reports" else None,report_tile=report_tile,test_case=test_case,summary=summary)
                    continue

                except (pyodbc.Error, psycopg2.Error):
                    error_message = (f"Database/network error for table={table_name} for validation={validation_name}\n {traceback.format_exc()}")
                    logger.error(
                        "Database/network error for table=%s validation=%s",
                        table_name,
                        validation_name,
                        exc_info=True
                    )
                    status = "FAIL"
                    system_error = True 
                    create_summary(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0],report_pack=report_pack[0] if layer[0] == "reports" else None,report_tile=report_tile,test_case=test_case,summary=summary)
                    continue

                except Exception:
                    error_message = (f"Unexpected error for table={table_name} for validation={validation_name}\n {traceback.format_exc()}")
                    logger.error(
                        "Unexpected error for table=%s validation=%s",
                        table_name,
                        validation_name,
                        exc_info=True
                    )
                    status = "FAIL"
                    failure_count += 1
                    system_error = False
                    create_summary(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0],report_pack=report_pack[0] if layer[0] == "reports" else None,report_tile=report_tile,test_case=test_case,summary=summary)
                    continue

    return failure_count, system_error
