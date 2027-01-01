from db.base import Database
import pandas as pd
import pyodbc

class Mssqlserver(Database):
    def __init__(self,DRIVER,SERVER,DATABASE,UID,PWD,PORT):
        self.DRIVER = DRIVER
        self.SERVER = SERVER
        self.DATABASE = DATABASE
        self.UID = UID
        self.PWD = PWD
        self._conn = None
        self.port = PORT
    def connect(self):
        if self._conn is not None:
            return self._conn

        if self.UID and self.PWD:
            self._conn = pyodbc.connect(
                    f"DRIVER={{{self.DRIVER}}};"
                    # CHANGE: YAML generation (04/12/2026). A server written as host,port keeps its port (Molo: 1433); else 1400 (SiteLink).
                    f"SERVER=tcp:{self.SERVER if ',' in self.SERVER else self.SERVER +','+str(self.port)};"#,1400 add for storable mssqlserver
                    f"DATABASE={self.DATABASE};"
                    f"UID={self.UID};"
                    f"PWD={self.PWD};"
                    "TrustServerCertificate=yes;"
                )
        else:
            self._conn = pyodbc.connect(
                        f"DRIVER={{{self.DRIVER}}};"
                        f"SERVER={self.SERVER};"
                        f"DATABASE={self.DATABASE};"
                        "Trusted_Connection=yes;"
                        "Encrypt=yes;"
                        "TrustServerCertificate=yes;"
                        )
        return self._conn

    def execute_query(self,query):

        conn = self.connect()
        try:
            return pd.read_sql(query, conn)
        except Exception:
            conn.rollback()
            raise

    def close(self):
        if self._conn is not None:
            self._conn.close()
        self._conn = None 