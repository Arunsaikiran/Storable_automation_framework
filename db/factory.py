import yaml
import os
from db.postgres import Postgres
from db.mssqlserver import Mssqlserver
from db.athena import Athena
from db.snowflake import Snowflake
from db.redshift import Redshift
from db.mysql import Mysql  
from db.mongodb import MongoDB  # CHANGE: YAML generation (30/12/2026). Websites MongoDB connector.
#Reading creds yaml
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

_db_instances = {}

def get_database(db_type,BASE_DIR,env):
    cache_key = (db_type, env)
    if cache_key in _db_instances:
        return _db_instances[cache_key]

    creds_path = os.path.join(BASE_DIR,"creds",f"{env}.yaml")
    with open(creds_path) as f:
        file = yaml.safe_load(f)    

    if db_type in  ("postgres","postgres_websites"):
        postgres = file[db_type]
        dbname = postgres['dbname']
        host = postgres['host']
        user = postgres['user']
        password = postgres['password']
        port =  postgres['port']
        db = Postgres(dbname=dbname,host=host,user=user,password=password,port=port)

    # CHANGE: YAML generation (04/12/2026). mssql_molo (Molo, --layer_type bronze_mssql_molo) reuses the SQL Server connector.
    elif db_type in ('mssql', 'mssql_molo'):
        mssqlserver = file[db_type]
        driver = mssqlserver['driver']
        server = mssqlserver['server']
        database = mssqlserver['database']
        uid = mssqlserver['uid']
        pwd = mssqlserver['pwd']
        port = mssqlserver['port']
        db = Mssqlserver(DRIVER=driver,SERVER=server,DATABASE=database,UID=uid,PWD=pwd,PORT=port)

    elif db_type == "athena":
        athena = file['athena']
        profile = athena['profile']
        aws_region = athena['aws_region']
        athena_db = athena['athena_db']
        athena_output = athena['athena_output']
        db = Athena(PROFILE=profile,AWS_REGION=aws_region,ATHENA_DB=athena_db,ATHENA_OUTPUT=athena_output)

    # CHANGE: YAML generation. The Newbook layers (newbook_common, _corporation, _instances, _login) read Newbook's bronze
    # tables in the same Snowflake account as the target, so they reuse the cached 'snowflake' connection: no creds block
    # of their own and one SSO login. Returned here, not cached again, so close_all_databases() closes it once.
    elif db_type in ("newbook_common", "newbook_corporation", "newbook_instances", "newbook_login"):
        return get_database("snowflake", BASE_DIR, env)

    elif db_type == "snowflake":
        snowflake = file['snowflake']
        snowflake_account = snowflake['snowflake_account']
        snowflake_user = snowflake['snowflake_user']
        snowflake_role = snowflake['snowflake_role']
        externalbrowser = snowflake['externalbrowser']
        snowflake_database = snowflake['snowflake_database']
        snowflake_schema = snowflake['snowflake_schema']
        snowflake_warehouse = snowflake['snowflake_warehouse']
        db = Snowflake(SNOWFLAKE_ACCOUNT=snowflake_account,SNOWFLAKE_USER=snowflake_user,SNOWFLAKE_ROLE=snowflake_role,externalbrowser=externalbrowser,SNOWFLAKE_DATABASE=snowflake_database,SNOWFLAKE_SCHEMA=snowflake_schema,SNOWFLAKE_WAREHOUSE=snowflake_warehouse)
    elif db_type == 'redshift':
        redshift = file['redshift']
        redshift_host = redshift['redshift_host']
        redshift_port = redshift['redshift_port']
        redshift_database = redshift['redshift_database']
        redshift_user = redshift['redshift_user']
        redshift_password= redshift['redshift_password']

        db = Redshift(REDSHIFT_HOST=redshift_host,REDSHIFT_PORT=redshift_port,REDSHIFT_DATABASE=redshift_database,REDSHIFT_USER=redshift_user,REDSHIFT_PASSWORD=redshift_password)

    # CHANGE: YAML generation. One MySQL creds block per application, named as its layer key (mysql_crm; mysql_ess later is added
    # to this tuple): host, port, database, user, password (creds/example.yaml lists them).
    # CHANGE: YAML generation. mysql_marketplace (Marketplace, --layer_type bronze_mysql_marketplace) added.
    elif db_type in ("mysql_crm", "mysql_ess", "mysql_marketplace"):
        mysql = file[db_type]
        db = Mysql(host=mysql['host'], port=mysql['port'], database=mysql['database'], user=mysql['user'], password=mysql['password'])

    # CHANGE: YAML generation (30/12/2026). Websites MongoDB (--layer_type bronze_mongo_websites): uri and database (creds/example.yaml).
    elif db_type == "mongo_websites":
        mongo = file[db_type]
        db = MongoDB(uri=mongo['uri'], database=mongo['database'])

    else:
        raise ValueError(f"Unsupported database: {db_type}")

    _db_instances[cache_key] = db
    return db

def close_all_databases():
    for db in _db_instances.values():
        db.close()
    _db_instances.clear()