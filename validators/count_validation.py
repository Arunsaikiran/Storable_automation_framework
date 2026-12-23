import yaml
from db.factory import get_database
from utils.utility import get_logger,get_incremental_dates,update_control_table,get_max_sync_date
from utils.exceptions import NoNewDataError,NoNewSyncError,FreshnessCheckError,NoSyncDates
from datetime import datetime
import time
import pyodbc
import psycopg2
import traceback
import os
import pandas as pd

logger = get_logger(__name__)

def create_summary_count(run_at,run_id,validation_type,source_table_name,source_type,target_table_name,target_type,status,output_path,source_rows=None,target_rows=None,batch_start_time=None,batch_end_time=None,diff_batch=None,error_message=None,layer_type=None):
    summary_df = pd.DataFrame([{
        "run_id": run_id,
        "run_at": run_at,
        "validation_performed": validation_type,
        "source_table_name": source_table_name,
        "source_type": source_type,
        "target_table_name": target_table_name,
        "target_type": target_type,
        "source_count": source_rows,
        "target_count": target_rows,
        # CHANGE: ZeroDivisionError on empty tables. The counts arrive as text, so "0" != 0 never guarded.
        # Source 0: 0% when the target is 0 too, else 100%.
        "failure_percentage": (None if target_rows is None or source_rows is None
                               else round(abs(int(target_rows) - int(source_rows)) / int(source_rows) * 100, 2) if int(source_rows)
                               else 0.0 if int(target_rows) == 0 else 100.0),
        "count_difference": (abs(int(target_rows) - int(source_rows)) if target_rows is not None and source_rows is not None else None),
        "status": status,
        "batch_start_time": batch_start_time,
        "batch_end_time": batch_end_time,
        "total_time_taken": diff_batch,
        "error_message": error_message
    }])
    summary_file = os.path.join(output_path, f"{validation_type}_summary.csv")

    summary_df.to_csv(summary_file,
        mode="a",
        index=False,
        header=not os.path.exists(summary_file))

def validate_count(ctx):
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
    failure_count = 0
    system_error = False

    validation = "count_validation"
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

            for validation_name, validation_config in table_config["validations"].items():
                logger.debug("Validation configuration: %s", validation_name)
                source = validation_config.get("source")
                source_query = validation_config.get("sourcequery")
                target = validation_config.get("target")
                target_query = validation_config.get("targetquery")
                # CHANGE: YAML generation. schema_env is now passed for qat and prod too, as readme.md lists it (QAT, PRD). Before,
                # a query with {schema_env} failed with KeyError on those two. local stays DEV, as before.
                if environment == "dev":
                    target_query = target_query.format(env = "DEV",schema_env= "DEV")
                elif environment == "stg":
                    target_query = target_query.format(env = "STG",schema_env= "STAGING")
                elif environment == "qat":
                    target_query = target_query.format(env = "QAT",schema_env= "QAT")
                elif environment == "prod":
                    target_query = target_query.format(env = "PRD",schema_env= "PRD")
                else:
                    target_query = target_query.format(env = "DEV",schema_env= "DEV")
                # CHANGE: YAML generation (16/11/2026). {env} on the source side too (e.g. {env}_NEWBOOK_AU_BRONZE), same values as the target.
                source_query = source_query.replace("{env}", {"stg": "STG", "qat": "QAT", "prod": "PRD"}.get(environment, "DEV"))

                
                source_table_name = validation_config.get("source_table_name",'')
                target_table_name = validation_config.get("target_table_name",'')
            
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
                        source_df = source_obj.execute_query(source_query)
                        source_df = source_df.astype(str)

                        #target
                        logger.info("Executing target query for table %s", table_name)
                        logger.debug("Target query: %s", target_query)
                        target_df = target_obj.execute_query(target_query)
                        target_df = target_df.astype(str)

                    elif run_type == "incremental":
                        # CHANGE: YAML generation. The freshness check also runs for a generated YAML: its queries hold the
                        # same :start_time and :end_time placeholders as a hand-written one.
                        #Check freshness, then get the latest sync date (fivetran) and previous sync date (control table)
                        #max_fivetran_start,min_fivetran_start,sync_date = get_incremental_dates(BASE_DIR,source_obj,target_obj,source_table_name,target_table_name,layer[0],'count')
                        max_updated_at,min_updated_at,sync_date = get_incremental_dates(BASE_DIR,source_obj,target_obj,source_table_name,target_table_name,control_table_path,layer[0],environment,'count')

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

                    source_rows = source_df['source_row_count'].iloc[0]
                    target_rows = target_df['target_row_count'].iloc[0]
                    source_df.columns = ['count']
                    target_df.columns = ['count']
                    logger.debug("Source row count: %s", source_rows)
                    logger.debug("Target row count: %s", target_rows)

                    #Comparison
                    if source_df.equals(target_df):
                        logger.info("Match/Mismatch: Match")
                        # CHANGE: YAML generation. 0 rows on both sides is NO DATA, not PASS: nothing was compared.
                        status = "PASS" if source_rows != "0" else "NO DATA"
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
                        create_summary_count(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,source_rows,target_rows,batch_start_time_str,batch_end_time_str,total_batch_time_taken,layer_type=layer[0])
                        if sync_date is not None:
                            logger.info("Updating control table")
                            update_control_table(control_table_path,target_table_name,layer[0],'count',sync_date,environment,window_end=max_updated_at)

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

                        logger.info("Creating summary file")
                        batch_end_time = datetime.now()
                        diff_batch = batch_end_time - batch_start_time
                        batch_start_time_str = batch_start_time.strftime("%H:%M:%S")
                        batch_end_time_str = batch_end_time.strftime("%H:%M:%S")
                        total_batch_time_taken = time.strftime("%H:%M:%S",time.gmtime(diff_batch.total_seconds()))
                        create_summary_count(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,source_rows,target_rows,batch_start_time_str,batch_end_time_str,total_batch_time_taken,layer_type=layer[0])
                        #Dont update control table on a failure
                        # if sync_date is not None:
                        #     logger.info("Updating control table")
                        #     update_control_table(control_table_path,target_table_name,layer[0],'count',sync_date)
                        print("+"*100)

                except NoSyncDates as e:
                    error_message = e
                    logger.info("Skipping table=%s validation=%s: %s", table_name, validation_name, e)
                    status = "FAIL"
                    create_summary_count(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0])
                    continue

                except FreshnessCheckError as e:
                    error_message = e
                    logger.info("Skipping table=%s validation=%s: %s", table_name, validation_name, e)
                    status = "FAIL"
                    create_summary_count(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0])
                    continue

                except NoNewSyncError as e:
                    error_message = e
                    logger.info("Skipping table=%s validation=%s: %s", table_name, validation_name, e)
                    status = "NO CHANGE"   # CHANGE: 23/12/2026. Nothing synced since the last passed run, so not a failure.
                    create_summary_count(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0])
                    continue

                except NoNewDataError as e:
                    error_message = e
                    logger.info("Skipping table=%s validation=%s: %s", table_name, validation_name, e)
                    status = "FAIL"
                    create_summary_count(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0])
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
                    create_summary_count(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0])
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
                    create_summary_count(run_at,run_id,validation_name,source_table_name,source,target_table_name,target,status,output_path,error_message=error_message,layer_type=layer[0])
                    continue

    return failure_count, system_error
