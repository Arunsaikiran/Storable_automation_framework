from datetime import datetime
from pathlib import Path
import os
import pandas as pd
import logging
from openpyxl import load_workbook
import sys
import argparse
from dataclasses import dataclass, field
import yaml
import requests
from utils.exceptions import NoNewDataError,NoNewSyncError,FreshnessCheckError,NoSyncDates

# CHANGE: YAML generation. The bronze layers that have YAML generation, filter workbooks and schema validation. Every layer
# check below and in main.py reads this one tuple, so a new bronze layer (bronze_mysql_ess) is added here once, not at each check.
# CHANGE: YAML generation (17/11/2026). The layers now come from yaml_generation/filter_files.LAYERS, the one list of layer ->
# engine. Before, this tuple repeated them by hand. The layers were renamed bronze_<engine>_<application> so the name says the
# application: bronze_postgres -> bronze_postgres_edge, bronze_mssql -> bronze_mssql_sitelink. CRM and Newbook keep their names.
from yaml_generation.filter_files import LAYERS as _LAYERS
from yaml_generation.filter_files import fill_env, sync_mode_rule  # CHANGE: YAML generation (02/12/2026). Sync-date queries follow fivetran_sync_mode.
BRONZE_LAYERS = tuple(_LAYERS)


#Generating runids
def generate_runid():
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f"),datetime.now().strftime("%d-%b-%Y %H:%M:%S.%f")

#Function to read the correct configuration file based on the parameters passed
def get_config_output_paths(run_id,layer_type,report_pack,base_dir,config_path,validation_dirs,table_list):
    outputpaths = {}
    configpaths = {}
    masterfilepath = {}
    logpath = None
    master_file = None
    output_dir = os.path.join(base_dir, "output")
    
    master_file_path = os.path.join(base_dir,"yaml_generation","master_files")
    # CHANGE: YAML generation (16/11/2026). The master workbook comes from filter_files.WORKBOOKS, the same list the YAML
    # generator reads, instead of one if/elif per layer. Before, only bronze_postgres and bronze_mssql had one (the mssql
    # branch was written twice), so Newbook and CRM got None. Now every bronze layer gets its workbook, and a new layer
    # needs no edit here or in the validators. Layers with no workbook (silver, gold, reports, sanity) keep None.
    # CHANGE: YAML generation (17/11/2026). The workbook is named after the layer (<layer>_master.xlsx), so it is looked up by the layer.
    workbook = f"{layer_type[0]}_master.xlsx" if layer_type[0] in BRONZE_LAYERS else None
    if workbook:
        master_file = os.path.join(master_file_path, workbook)
    masterfilepath[layer_type[0]] = master_file

    if layer_type[0] == "reports" or layer_type[0] == "sanity":
        logpath = os.path.join(
        output_dir,
        layer_type[0],
        report_pack[0],
        f"validation_{run_id}"
        )

        os.makedirs(output_dir, exist_ok=True)

        if layer_type[0] == "sanity":
            integrity_yaml = os.path.join(
                config_path,
                layer_type[0],
                "integrity_check.yaml"
            )
            # CHANGE: integrity_check.yaml only exists for some run_types
            # (e.g. incremental). Only wire up the path when the config is
            # actually there, so historical sanity runs can still proceed
            # with just the requested data_validation/count_validation.
            if os.path.exists(integrity_yaml):
                integrity_path = os.path.join(
                    output_dir,
                    layer_type[0],
                    f"validation_{run_id}",
                    f"integrity_check_{run_id}"
                )
                os.makedirs(integrity_path, exist_ok=True)
                outputpaths["integrity_check"] = integrity_path
                configpaths["integrity_check"] = [integrity_yaml]

        for validation in validation_dirs:
                if validation == 'integrity_check':
                    path = os.path.join(
                        output_dir,
                        layer_type[0],
                        report_pack[0],
                        f"validation_{run_id}",
                        f"{validation}_{run_id}"
                    )
                    integrity_dir = os.path.join(config_path, layer_type[0], report_pack[0], validation)

                    yaml_paths = []
                    if 'all' in table_list:
                        for table in os.listdir(integrity_dir):
                            yaml_paths.append(os.path.join(integrity_dir, table))
                    else:
                        for table in table_list:
                            yaml_paths.append(os.path.join(integrity_dir, f"{table}.yaml"))

                    os.makedirs(path, exist_ok=True)
                    outputpaths[validation] = path
                    configpaths[validation] = yaml_paths

                if validation == 'count_validation':
                    path = os.path.join(
                        output_dir,
                        layer_type[0],
                        report_pack[0],
                        f"validation_{run_id}",
                        f"{validation}_{run_id}" 
                    )
        
                    yamlpath = os.path.join(
                        config_path,
                        layer_type[0],
                        report_pack[0],
                        validation,
                        f"{layer_type[0]}.yaml"
                    )
                    
                    os.makedirs(path, exist_ok=True)
                    outputpaths[validation] = path
                    configpaths[validation] = [yamlpath]
        
                if validation == 'data_validation':
                    path = os.path.join(
                        output_dir,
                        layer_type[0],
                        report_pack[0],
                        f"validation_{run_id}",
                        f"{validation}_{run_id}" 
                    )
        
                    yaml_paths = []
                    if 'all' in table_list:
                        all_configs = (os.listdir(os.path.join(config_path, layer_type[0],report_pack[0], validation)))
                        for table in all_configs:
                            yaml_paths.extend([(os.path.join(config_path, layer_type[0],report_pack[0], validation,f"{table}"))])

                    else:
                        for table in table_list:
                            yaml_paths.extend([(os.path.join(config_path, layer_type[0],report_pack[0], validation,f"{table}.yaml"))])
        
                    configpaths[validation] = yaml_paths
                    outputpaths[validation] = path
                    
                    os.makedirs(path, exist_ok=True)

    # CHANGE: YAML generation. The bronze layers come from BRONZE_LAYERS (top of the file); silver keeps the same output paths.
    elif layer_type[0] in (*BRONZE_LAYERS, "silver"):
        logpath = os.path.join(
            output_dir,
            layer_type[0],
            f"validation_{run_id}"
        )
        os.makedirs(output_dir, exist_ok=True)
        #Creating directories based on parameters passed
        for validation in validation_dirs:
            if validation == 'schema_validation':
                path = os.path.join(
                    output_dir,
                    layer_type[0],
                    f"validation_{run_id}",
                    f"{validation}_{run_id}" 
                )

                yamlpath = os.path.join(
                    config_path,
                    layer_type[0],
                    validation,
                    f"{validation}.yaml"
                )

                os.makedirs(path, exist_ok=True)
                outputpaths[validation] = path
                configpaths[validation] = [yamlpath]


            elif validation == 'count_validation':
                path = os.path.join(
                    output_dir,
                    layer_type[0],
                    f"validation_{run_id}",
                    f"{validation}_{run_id}" 
                )

                yamlpath = os.path.join(
                    config_path,
                    layer_type[0],
                    validation,
                    f"{layer_type[0]}.yaml"
                )
                
                os.makedirs(path, exist_ok=True)
                outputpaths[validation] = path
                configpaths[validation] = [yamlpath]

            elif validation == 'data_validation':
                path = os.path.join(
                    output_dir,
                    layer_type[0],
                    f"validation_{run_id}",
                    f"{validation}_{run_id}" 
                )

                yaml_paths = []
                if 'all' in table_list:
                    all_configs = (os.listdir(os.path.join(base_dir, config_path, layer_type[0], validation)))
                    for table in all_configs:
                        yaml_paths.extend([(os.path.join(base_dir,config_path, layer_type[0], validation,f"{table}"))])

                else:
                    for table in table_list:
                        yaml_paths.extend([(os.path.join(base_dir, config_path, layer_type[0], validation,f"{table}.yaml"))])

                configpaths[validation] = yaml_paths
                outputpaths[validation] = path
                
                os.makedirs(path, exist_ok=True)

    return outputpaths,configpaths,logpath,masterfilepath

def _write_summary_to_table_result_excel(summary_df, output_path, table_name):
    """
    Replicate the row produced by create_summary() into:
        <table_name>_result.xlsx
    as:
        <table_name>_summary

    The existing <validation_type>_summary.csv behavior is intentionally
    preserved. This helper only adds the Excel-sheet copy.
    """
    if not table_name:
        return

    sheet_name = f"{table_name}_summary"[:31]
    result_file = os.path.join(output_path, f"{table_name}_result.xlsx")
    os.makedirs(output_path, exist_ok=True)

    try:
        if os.path.exists(result_file):
            with pd.ExcelWriter(
                result_file,
                engine="openpyxl",
                mode="a",
                if_sheet_exists="replace"
            ) as writer:
                summary_df.to_excel(writer, sheet_name=sheet_name, index=False)
        else:
            with pd.ExcelWriter(result_file, engine="openpyxl") as writer:
                summary_df.to_excel(writer, sheet_name=sheet_name, index=False)

    except Exception:
        logging.getLogger(__name__).exception(
            "Unable to write table summary sheet for table=%s to %s",
            table_name,
            result_file
        )

def _write_overall_summary_excel(summary_df, output_path, validation_type):
    result_file = os.path.join(output_path, f"{validation_type}_result_summary.xlsx")

    os.makedirs(output_path, exist_ok=True)

    try:
        if os.path.exists(result_file):
            existing_df = pd.read_excel(result_file, sheet_name="summary")
            combined_df = pd.concat([existing_df, summary_df], ignore_index=True)
            with pd.ExcelWriter(
                result_file,
                engine="openpyxl",
                mode="a",
                if_sheet_exists="replace"
            ) as writer:
                combined_df.to_excel(writer, sheet_name="summary", index=False)
        else:
            with pd.ExcelWriter(result_file, engine="openpyxl") as writer:
                summary_df.to_excel(writer, sheet_name="summary", index=False)

    except Exception:
        logging.getLogger(__name__).exception(
            "Unable to write overall summary for validation_type=%s to %s",
            validation_type,
            result_file
        )

def create_summary_schema(run_at,run_id,validation_type,source_table_name,source_type,target_table_name,target_type,status,output_path,test_case_status=None,batch_start_time=None,batch_end_time=None,diff_batch=None,error_message=None,layer_type=None,warning=None):
    if validation_type == "schema_validation":

        summary_dict = {
            "run_id": run_id,
            "validation_performed": validation_type,
            "table_name": source_table_name,
            "source_type": source_type,
            "target_type": target_type,
        }

        if test_case_status:
            summary_dict.update(test_case_status)

        summary_dict.update({
            "overall_status": status,
            "warning": warning,
            "batch_start_time": batch_start_time,
            "batch_end_time": batch_end_time,
            "total_time_taken": diff_batch,
            "run_at": run_at,
            "error_message": error_message,
        })

        result_file = os.path.join(
            output_path,
            f"schema_validation_result_summary.xlsx"
        )

        new_df = pd.DataFrame([summary_dict])

        if os.path.exists(result_file):
            existing_df = pd.read_excel(result_file, sheet_name="summary")
            summary_df = pd.concat(
                [existing_df, new_df],
                ignore_index=True
            )
        else:
            summary_df = new_df

        os.makedirs(output_path, exist_ok=True)

        if os.path.exists(result_file):
            with pd.ExcelWriter(
                result_file,
                engine="openpyxl",
                mode="a",
                if_sheet_exists="replace"
            ) as writer:
                summary_df.to_excel(writer, sheet_name="summary", index=False)
        else:
            with pd.ExcelWriter(result_file, engine="openpyxl") as writer:
                summary_df.to_excel(writer, sheet_name="summary", index=False)


def create_summary(run_at,run_id,validation_type,source_table_name,source_type,target_table_name,target_type,status,output_path,source_rows=None,target_rows=None,output_file_path=None,batch_start_time=None,batch_end_time=None,diff_batch=None,missing_in_source=0,missing_in_target=0,mismatch_count=0,error_message=None,layer_type=None,report_pack=None,report_tile=None,test_case=None,summary=None,failure_reason=None):
    summary_dict = {
        "run_id": run_id,
        "run_at": run_at,
        "validation_performed": validation_type,
        "source_table_name": source_table_name,
        "source_type": source_type,
        "target_table_name": target_table_name,
        "target_type": target_type,
        "source_count": source_rows,
        "missing_in_source": missing_in_source,
        "target_count": target_rows,
        "missing_in_target": missing_in_target,
        "mismatch_count":mismatch_count,
        "failure_percentage": (
                        round(
                            (max(int(mismatch_count), int(missing_in_source), int(missing_in_target))/ int(source_rows)) * 100,2) if source_rows is not None and target_rows is not None and source_rows != 0 else None),
        "status": status,
        "failure_reason": failure_reason,   # CHANGE: CDC lag (draft). Why a FAIL failed, e.g. CDC sync lag.
        "output_file_path":output_file_path,
        "batch_start_time": batch_start_time,
        "batch_end_time": batch_end_time,   
        "total_time_taken": diff_batch,
        "error_message": error_message
    }

    if layer_type == 'reports':
        summary_dict = {
            "run_id": run_id,
            "run_at": run_at,
            "report_pack": report_pack,
            "report_tile": report_tile,
            "test_case": test_case,
            "summary": summary,
            "validation_performed": validation_type,
            "source_type": source_type,
            "target_type": target_type,
            "source_count": source_rows,
            "missing_in_source": missing_in_source,
            "target_count": target_rows,
            "missing_in_target": missing_in_target,
            "mismatch_count":mismatch_count,
            "status": status,
            "output_file_path":output_file_path,
            "batch_start_time": batch_start_time,
            "batch_end_time": batch_end_time,
            "total_time_taken": diff_batch,
            "error_message": error_message
        }

    summary_df = pd.DataFrame([summary_dict])

    _write_summary_to_table_result_excel(
    summary_df=summary_df,
    output_path=output_path,
    table_name=source_table_name)


    _write_overall_summary_excel(
            summary_df=summary_df,
            output_path=output_path,
            validation_type=validation_type)

def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    logger.setLevel(logging.DEBUG)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(filename)s:%(lineno)d | %(message)s"
    )

    # Console Handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.DEBUG)
    console_handler.setFormatter(formatter)

    logger.addHandler(console_handler)

    return logger

def add_file_handler(
    logger: logging.Logger,
    log_directory: str,
    log_filename:str ="validation.log") -> logging.Logger:

    log_file = Path(os.path.join(log_directory,log_filename))

    # Every module has its own logger (get_logger(__name__)), so the file handler goes on the root logger;
    # their records propagate to it and all land in the same file.
    root_logger = logging.getLogger()

    # Prevent the same file handler from being added more than once.
    existing_files = {
        Path(handler.baseFilename).resolve()
        for handler in root_logger.handlers
        if isinstance(handler, logging.FileHandler)
    }

    if log_file.resolve() in existing_files:
        return logger

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | "
        "%(filename)s:%(lineno)d | %(message)s"
    )

    file_handler = logging.FileHandler(
        filename=log_file,
        mode="a",
        encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)

    logger.info("Log file location: %s", log_file.resolve())

    return logger

logger = get_logger(__name__)

def parse_arguments():
    parser = argparse.ArgumentParser()

    parser.add_argument(
    "--layer_type",
    nargs=1,
    required = True,
    # CHANGE: YAML generation. The bronze choices come from BRONZE_LAYERS, so a new bronze layer is accepted once it is added there.
    choices=[*BRONZE_LAYERS, "silver", "gold", "reports", "sanity"]
    )

    parser.add_argument(
        "--report_pack",
        nargs=1,
        required=False,
        choices=['emanagement','smanagement','egrowth','sgrowth','eperformance','sperformance']
    )

    parser.add_argument(
        "--tables",
        nargs="+",
        required=True
    )

    parser.add_argument(
        "--count_validation",
        nargs=1,
        required=True,
        choices=['yes','no']
    )

    parser.add_argument(
        "--environment",
        nargs=1,
        required=True,
        choices=['dev','stg','qat','prod','local']
    )

    parser.add_argument(
        "--data_validation",
        nargs=1,
        required=True,
        choices=['yes','no']
    )

    parser.add_argument(
        "--schema_validation",
        nargs=1,
        required=True,
        choices=['yes','no']
    )

    parser.add_argument(
        "--integrity_check",
        nargs=1,
        required=False,
        default=['no'],
        choices=['yes','no']
    )

    # CHANGE: YAML generation. 'yes' checks the YAML for the requested tables against the live source and Snowflake structure
    # before the validators run, and rewrites only a YAML whose content changed (UNCHANGED is left alone). 'no' validates the YAML
    # already in config/, and only creates a missing one. The default is 'yes' for the BRONZE_LAYERS, and 'no'
    # for every other layer (they have no generator); it is filled in after parsing, below.
    parser.add_argument(
        "--yaml_generation",
        nargs=1,
        required=False,
        default=None,
        choices=['yes','no']
    )

    # CHANGE: YAML generation. --source_schema, --target_database and --target_schema were removed. Each table's application,
    # source schema, Snowflake database and Snowflake schema are read from its row in the filter workbook
    # (yaml_generation/master_files/), the one source of truth, so a run needs fewer arguments.

    # CHANGE: YAML generation. 'yes' applies the row filters in the filter workbooks to the generated YAML: the historical column
    # for --run_type historical, the incremental column for --run_type incremental. A filtered table is then a part of the big
    # table, so it fits in memory. 'no' loads every row (the workbook is still read for where each table lives). The default is
    # 'yes' for the two bronze layers and 'no' for the others, like --yaml_generation.
    parser.add_argument(
        "--filter_files",
        nargs=1,
        required=False,
        default=None,
        choices=['yes','no']
    )

    parser.add_argument(
        "--run_type",
        required=False,
        help="Run-type Historical/Incremental",
        default='historical',
        choices=['historical','incremental']
    )

    args = parser.parse_args()

    layer_type = args.layer_type

    if layer_type[0] == "reports":
        if args.count_validation[0] == "yes" or args.schema_validation[0] == "yes":
            parser.error("Only the parameter --data_validation = 'yes' is accepted.")

    # CHANGE: YAML generation. Schema validation reads the master workbook's type mapping sheet, which only the BRONZE_LAYERS have.
    if args.schema_validation[0] == "yes" and layer_type[0] not in BRONZE_LAYERS:
        parser.error(f"--schema_validation 'yes' is only allowed when --layer_type is one of {', '.join(BRONZE_LAYERS)}.")

    if layer_type[0] in ("sanity", "reports"):
        if not args.report_pack:
            parser.error("--report_pack is required when --layer_type is 'sanity' or 'reports'.")
    else:
        if args.report_pack:
            parser.error("--report_pack is only allowed when --layer_type is 'sanity' or 'reports'.")

    if args.integrity_check is True and layer_type[0] not in ("sanity"):
        parser.error("--integrity_check is only allowed when --layer_type is 'sanity'.")

    # CHANGE: YAML generation. The removed rule required --filter_files 'yes' for an incremental run with --yaml_generation 'yes',
    # because the generated YAML had no window. The generated queries now hold the incremental window (:start_time, :end_time),
    # so an incremental run no longer needs the filter workbook.

    # CHANGE: YAML generation. The defaults of --yaml_generation and --filter_files: 'yes' for the two bronze layers, which have a
    # generator and filter workbooks, and 'no' for every other layer, so a silver, reports or sanity run is unchanged. A value
    # given on the command line is kept, so the checks below still refuse an explicit 'yes' on another layer.
    for flag in ("yaml_generation", "filter_files"):
        if getattr(args, flag) is None:
            setattr(args, flag, ['yes' if layer_type[0] in BRONZE_LAYERS else 'no'])

    # CHANGE: YAML generation. The generator reads the source and Snowflake catalogues of the layer's own database. Only the two
    # bronze layers have a generator (yaml_generation/db_rules.py).
    if args.yaml_generation[0] == "yes" and layer_type[0] not in BRONZE_LAYERS:
        parser.error(f"--yaml_generation 'yes' is only allowed when --layer_type is one of {', '.join(BRONZE_LAYERS)}.")

    # CHANGE: YAML generation. The filter workbooks hold rows for the bronze engines only (the source_database column in
    # yaml_generation/filter_files.py). Any other layer would get no filter, so an incremental run would compare whole tables.
    if args.filter_files[0] == "yes" and layer_type[0] not in BRONZE_LAYERS:
        parser.error(f"--filter_files 'yes' is only allowed when --layer_type is one of {', '.join(BRONZE_LAYERS)} (the filter workbooks are for those).")

    # CHANGE: YAML generation. These flags are used whenever a YAML is written: with --yaml_generation 'yes', and without it
    # when a named table has no YAML yet (main.py creates it). So they are accepted with either value of --yaml_generation.

    return args

def data_context():
    @dataclass
    class DataContext:
        run_id: str
        run_at: str
        validation_dirs: list
        layer_type: list
        outputpaths: dict
        configpaths: dict
        BASE_DIR: str
        environment: str
        tables: list
        run_type: str = 'historical'
        report_pack: list | None = None
        # CHANGE: YAML generation (16/11/2026). Moved to the end with a default: as a required field in the middle, every
        # DataContext built without it (the schema validator tests) failed with "missing 1 required positional argument".
        # main.py always passes it, so runs are unchanged; it is only read by the count and data validators.
        masterfilepath: dict = field(default_factory=dict)
    return DataContext

def check_freshness(source_conn,target_conn,source_table_name,target_table_name,control_table_path,layer_type,environment,threshold:float=2):
    freshness_check = 'Fail'
    control_df = pd.read_excel(control_table_path, dtype=str)
    # CHANGE: YAML generation (07/12/2026). Headers matched in lower case, as the generator reads them.
    control_df.columns = control_df.columns.str.strip().str.lower()
    # CHANGE: YAML generation. Layer names renamed (bronze_postgres_edge, bronze_mssql_sitelink); the queries are unchanged.
    filt_df = control_df[
        control_df['target table name'].str.strip().str.lower()
        == target_table_name.strip().lower()
    ]    
    # CHANGE: YAML generation (07/12/2026). {env} filled in every schema and database cell (AWS{env}_DEVT5000_DBO).
    source_schema = fill_env(filt_df['source_schema'].iloc[0], environment)
    source_database = fill_env(filt_df['source_database'].iloc[0], environment)
    target_schema = fill_env(filt_df['target_schema'].iloc[0], environment)
    target_database = fill_env(filt_df['target_database'].iloc[0], environment)
    # CHANGE: YAML generation. incremental_column is split per side in the master workbook: source query uses
    # source_incremental_column, target query uses target_incremental_column.
    source_incremental_column = filt_df['source_incremental_column'].iloc[0]
    target_incremental_column = filt_df['target_incremental_column'].iloc[0]
    
    if pd.isna(source_schema) or str(source_schema).strip().lower() in ('', 'nan'):
        source_table_ref = f"{source_database}.{source_table_name}"
    else:
        source_table_ref = f"{source_database}.{source_schema}.{source_table_name}"

    source_query = f"SELECT max({source_incremental_column}) as max_date from {source_table_ref}"

    target_query = f"""
        SELECT max({target_incremental_column}) as max_date from {target_database}.{target_schema}.{target_table_name}
        """

    # CHANGE: YAML generation (17/11/2026). The bronze_newbook branch was taken out with the layer (now bronze_newbook_<schema>).
    logger.info("Performing Freshness Check")   
    logger.info("Threshold: %s",threshold) 
    logger.info("Source Query: %s",source_query)
    source_df = source_conn.execute_query(source_query)
    logger.info("Target Query: %s",target_query)
    target_df = target_conn.execute_query(target_query)
    logger.info("Source date: %s",source_df['max_date'].iloc[0])
    logger.info("Target date: %s",target_df['MAX_DATE'].iloc[0])
    # CHANGE: YAML generation (21/12/2026). An empty table has no max date and crashed the .dt below (16 SiteLink stg tables).
    # Empty on both sides: no data. Empty on one side only: the freshness check fails.
    source_empty, target_empty = pd.isna(source_df['max_date'].iloc[0]), pd.isna(target_df['MAX_DATE'].iloc[0])
    if source_empty and target_empty:
        raise NoNewDataError(f"No data for {target_table_name.lower()} ({layer_type}): table is empty on both sides")
    if source_empty or target_empty:
        return freshness_check, f"no {'source' if source_empty else 'target'} date", threshold
    hours =(source_df['max_date'] - target_df['MAX_DATE']).dt.total_seconds() / 3600
    value = hours.iloc[0]
    hours_msg = f"{value:.2f}"
    logger.info(f"Hours: {hours_msg}")
    if float(hours_msg) < threshold and value >= 0:
        freshness_check = 'Pass'
    return freshness_check,hours_msg,threshold

def get_dates(validation,table_name,layer,target_conn,target_table_name,control_table_path,environment):


    date_column = f'{environment}_data_validation_last_run_date' if validation == 'data' else f'{environment}_count_validation_last_run_date'
    control_df = pd.read_excel(control_table_path, dtype=str,sheet_name="Sheet1")
    # CHANGE: YAML generation (07/12/2026). Headers matched in lower case, as the generator reads them.
    control_df.columns = control_df.columns.str.strip().str.lower()
    # CHANGE: YAML generation (17/11/2026). Layer names renamed (bronze_postgres_edge, bronze_mssql_sitelink); the queries are unchanged.
    filt_df = control_df[
        control_df['target table name'].str.strip().str.lower()
        == target_table_name.strip().lower()
    ]
    target_schema = fill_env(filt_df['target_schema'].iloc[0], environment)   # CHANGE: YAML generation (07/12/2026). {env} in the schema too
    target_database = fill_env(filt_df['target_database'].iloc[0], environment)
    # CHANGE: YAML generation (25/11/2026). The window is read from the target, so it uses target_incremental_column.
    incremental_column = filt_df['target_incremental_column'].iloc[0]
    target_table =  f"{target_database}.{target_schema}.{target_table_name}"
    
    # control_file = os.path.join(*file)
    # control_df = pd.read_excel(control_file,sheet_name="Sheet1")
    # CHANGE: YAML generation (17/11/2026). Table names compared in lower case on BOTH sides. Before, only table_name was lowered,
    # so a workbook row written with capitals (CRM CenterShiftPromos, Newbook BOOKINGS) never matched and the run failed.
    # CHANGE: YAML generation (07/12/2026). layer compared in lower case on both sides, like the table name.
    rows = (control_df[(control_df['target table name'].astype(str).str.strip().str.lower() == table_name.strip().lower())
                       & (control_df['layer'].astype(str).str.strip().str.lower() == layer.strip().lower())][date_column])

    if rows.empty:
        raise ValueError(f"No {date_column} found for table '{table_name.lower()}' in {control_table_path}; seed a value first")
    previous_sync_date = rows.iloc[0]
    # CHANGE: YAML generation (F2 option A). The window starts where the last passed window ended, so windows touch and a
    # change Fivetran missed between two syncs is still compared. Blank or no column: window starts as before.
    window_column = date_column.replace("_last_run_date", "_last_window_end")
    last_window_end = control_df.loc[rows.index[0], window_column] if window_column in control_df else None
    if str(previous_sync_date) == 'nan':
        raise NoSyncDates(f"No dates found in {date_column} for table '{table_name.lower()}' in {control_table_path}")

    # CHANGE: YAML generation (02/12/2026). The row rule follows the master's fivetran_sync_mode (soft delete and live tables
    # have no _FIVETRAN_ACTIVE, so the hard-coded rule failed there). Same rule as the generated YAML.
    rule = sync_mode_rule(filt_df['fivetran_sync_mode'].fillna('').iloc[0] if 'fivetran_sync_mode' in filt_df else '', table_name)
    target_query_sync = f"""
    SELECT max(_fivetran_synced) as MAX_FIVETRAN_SYNCED
    FROM {target_table}
    {f"WHERE {rule}" if rule else ""}
    """
    logger.info("Target query: %s",target_query_sync)

    target_df = target_conn.execute_query(target_query_sync)
    max_ts = pd.Timestamp(target_df['MAX_FIVETRAN_SYNCED'].iloc[0])

    if pd.isna(max_ts):
        raise NoNewDataError(f"No active rows for {table_name.lower()} ({layer})")

    if pd.notna(previous_sync_date) and max_ts <= pd.Timestamp(previous_sync_date):
        raise NoNewSyncError(f"No new sync for {table_name.lower()} ({layer}): max_fivetran_synced {max_ts} <= previous_sync_date {previous_sync_date}")

    max_fivetran_synced = _format_ts(max_ts)
    logger.info(f"Table '{table_name}' ({layer}): max_fivetran_synced={max_fivetran_synced}, previous_sync_date={previous_sync_date}")

    #Extracting min/max updated column values for the sync window
    target_query_updated = f"""
    SELECT max({incremental_column}) as MAX_UPDATED,min({incremental_column}) as MIN_UPDATED
    FROM {target_table}
    WHERE {f"{rule} AND " if rule else ""}_FIVETRAN_SYNCED > '{previous_sync_date}' and _fivetran_synced <= '{max_fivetran_synced}'
    """
    logger.info("Target query: %s",target_query_updated)
    target_df = target_conn.execute_query(target_query_updated)

    if pd.isna(target_df['MAX_UPDATED'].iloc[0]) or pd.isna(target_df['MIN_UPDATED'].iloc[0]):
        raise NoNewDataError(f"No new data for {table_name.lower()} ({layer}) between {previous_sync_date} and {max_fivetran_synced}")

    max_updated = _format_ts(pd.Timestamp(target_df['MAX_UPDATED'].iloc[0]))
    min_updated = _format_ts(pd.Timestamp(target_df['MIN_UPDATED'].iloc[0]))
    if pd.notna(last_window_end) and str(last_window_end).strip() not in ("", "nan"):
        logger.info(f"Table '{table_name}' ({layer}): window starts at the last window end {last_window_end}, not {min_updated}")
        min_updated = str(last_window_end).strip()
    logger.info(f"Table '{table_name}' ({layer}): max_updated={max_updated}, min_updated={min_updated}")

    return max_updated,min_updated,max_fivetran_synced

def get_max_sync_date(target_conn,target_table_name,control_table_path,layer,environment):
    """Latest _fivetran_synced of the target table (used to record the sync date after a historical run).
    Returns None when the target has no active rows. No freshness or previous-date checks."""
    control_df = pd.read_excel(control_table_path, dtype=str, sheet_name="Sheet1")
    # CHANGE: YAML generation (07/12/2026). Headers matched in lower case, as the generator reads them.
    control_df.columns = control_df.columns.str.strip().str.lower()
    filt_df = control_df[
        (control_df['target table name'].astype(str).str.strip().str.lower() == target_table_name.strip().lower())
        & (control_df['layer'].astype(str).str.strip().str.lower() == layer.strip().lower())  # CHANGE: YAML generation. layer compared in lower case on both sides, like the table name.
    ]
    if filt_df.empty:
        return None
    target_schema = fill_env(filt_df['target_schema'].iloc[0], environment)   # CHANGE: YAML generation (07/12/2026). {env} in the schema too
    target_database = fill_env(filt_df['target_database'].iloc[0], environment)
    # CHANGE: YAML generation (02/12/2026). Rule from fivetran_sync_mode, as in get_dates().
    rule = sync_mode_rule(filt_df['fivetran_sync_mode'].fillna('').iloc[0] if 'fivetran_sync_mode' in filt_df else '', target_table_name)
    query = f"""
    SELECT max(_fivetran_synced) as MAX_FIVETRAN_SYNCED
    FROM {target_database}.{target_schema}.{target_table_name}
    {f"WHERE {rule}" if rule else ""}
    """
    logger.info("Target query: %s", query)
    df = target_conn.execute_query(query)
    max_ts = pd.Timestamp(df['MAX_FIVETRAN_SYNCED'].iloc[0])
    if pd.isna(max_ts):
        return None
    return _format_ts(max_ts)

def _format_ts(ts):
    return (ts.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3] + ' ' + ts.strftime('%z')).strip()

def _update_control_workbook(file_location, table_name, layer, date_column, sync_date):
    # Bronze control tables are the master .xlsx files (Sheet1); edit only the target cells so the other columns,
    # sheets and formatting are left as they are.
    from openpyxl import load_workbook
    wb = load_workbook(file_location)
    ws = wb["Sheet1"]
    headers = {str(cell.value).strip().lower(): cell.column for cell in ws[1]}   # CHANGE: YAML generation (07/12/2026). Any case
    for needed in ('target table name', 'layer'):
        if needed not in headers:
            raise KeyError(f"Column '{needed}' not in {file_location}")
    if date_column not in headers:
        logger.info(f"Column '{date_column}' not in control table; skipped")
        return
    updated = False
    for row in range(2, ws.max_row + 1):
        name = ws.cell(row=row, column=headers['target table name']).value
        if str(name).strip().lower() == table_name.strip().lower() and str(ws.cell(row=row, column=headers['layer']).value).strip().lower() == layer.strip().lower():  # CHANGE: YAML generation. layer compared in lower case on both sides, like the table name.
            ws.cell(row=row, column=headers[date_column]).value = str(sync_date)
            updated = True
    if not updated:
        logger.info(f"No control table row for {table_name.lower()}-{layer}; nothing updated")
        return
    wb.save(file_location)

# def update_control_table(file_location, table_name, layer, validation, sync_date):
#     date_column = (
#         'data_validation_last_run_date'
#         if validation == 'data'
#         else 'count_validation_last_run_date'
#     )
#     if str(file_location).lower().endswith('.xlsx'):
#         _update_control_workbook(file_location, table_name, layer, date_column, sync_date)
#         return
#     control_df = pd.read_csv(file_location, dtype=str)
#     mask = (
#         # CHANGE: YAML generation (17/11/2026). Lower case on both sides, as in get_dates().
#         (control_df['Target Table Name'].astype(str).str.strip().str.lower() == table_name.strip().lower()) &
#         (control_df['layer'] == layer)
#     )

#     if not mask.any():
#         logger.info(f"No control table row for {table_name.lower()}-{layer}; nothing updated")
#         return

#     updates = {date_column: sync_date}
#     for column, value in updates.items():
#         if column not in control_df.columns:
#             logger.info(f"Column '{column}' not in control table; skipped")
#             continue
#         control_df.loc[mask, column] = str(value)
#     control_df.to_csv(file_location, index=False)

def update_control_table(file_location, table_name, layer, validation, sync_date, environment, window_end=None):
    date_column = (
        f'{environment}_data_validation_last_run_date'
        if validation == 'data'
        else f'{environment}_count_validation_last_run_date'
    )
    control_df = pd.read_excel(file_location,dtype=str,sheet_name="Sheet1")
    # CHANGE: YAML generation (07/12/2026). Headers matched in lower case; the file's own headers are written back below.
    headers = list(control_df.columns)
    control_df.columns = control_df.columns.str.strip().str.lower()
    mask = (
        # CHANGE: YAML generation (17/11/2026). Lower case on both sides, as in get_dates().
        (control_df['target table name'].astype(str).str.strip().str.lower() == table_name.strip().lower()) &
        (control_df['layer'].astype(str).str.strip().str.lower() == layer.strip().lower())  # CHANGE: YAML generation (07/12/2026). layer compared in lower case on both sides, like the table name.
    )

    if not mask.any():
        logger.info(f"No control table row for {table_name.lower()}-{layer}; nothing updated")
        return

    updates = {date_column: sync_date}
    # CHANGE: YAML generation (F2 option A). An incremental PASS also stores where its window ended, for the next window.
    if window_end is not None:
        updates[date_column.replace("_last_run_date", "_last_window_end")] = window_end
    for column, value in updates.items():
        if column not in control_df.columns:
            logger.info(f"Column '{column}' not in control table; skipped")
            continue
        control_df.loc[mask, column] = str(value)
    with pd.ExcelWriter(file_location, engine='openpyxl', mode='a', if_sheet_exists='replace') as writer:
        control_df.columns = headers
        control_df.to_excel(writer, sheet_name="Sheet1", index=False)

def get_incremental_dates(base_dir,source_conn,target_conn,source_table_name,target_table_name,control_table_path,layer_type,environment,validation):
    freshness_check,value,threshold = check_freshness(source_conn,target_conn,source_table_name,target_table_name,control_table_path,layer_type,environment)
    if freshness_check == "Fail":
        raise FreshnessCheckError(f"Freshness check failed for table: {target_table_name}|Table value(hours):{value}|Threshold(hours):{threshold}")
    return get_dates(validation,target_table_name,layer_type,target_conn,target_table_name,control_table_path,environment)

def get_api_creds(path, layer):
    with open(path, "r") as f:
        data = yaml.safe_load(f)

    try:
        return data["apikey"], data["secret"], data[layer]
    except KeyError as e:
        raise KeyError(f"Missing key in YAML: {e}")
