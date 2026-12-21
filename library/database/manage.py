from sqlalchemy import create_engine, text, inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from library.database.tables import *
from library import helpers
from pathlib import Path
import logging
import time
import json
import os

SQLITE_PATH = Path("./netdrive.sqlite")
ROOT_DIR = helpers.get_root_dir()
config_dir = os.path.join(ROOT_DIR, "settings.json")

with open(config_dir, "r") as f:
    data = json.load(f)

# Ensure the data exists
force_sqlite = data.get('force-sqlite')
if force_sqlite is None:
    with open(config_dir, "w") as f:
        data['force-sqlite'] = False
        json.dump(data, f, indent=4)

engine = None
SessionLocal = None

class db_login:
    @staticmethod
    def get() -> dict:
        with open(config_dir, "r") as f:
            data = json.load(f)
        
        if not data.get('database'):
            return None

        return data.get('database')

    @staticmethod
    def save(username: str, password: str, host: str, port: int, dbname: str) -> bool:
        with open(config_dir, "r") as f:
            data = json.load(f)
        db_data = {
            "user": username, 
            "password": password,
            "host": host,
            "port": port,
            "dbname": dbname,
        }
        data['database'] = db_data
        with open(config_dir, "w") as f:
            json.dump(data, f, indent=4)
        return True

def get_session():
    if SessionLocal is None:
        initialize()
    return SessionLocal()

def postgres_url(details: dict) -> str:
    return (
        f"postgresql+psycopg2://"
        f"{details['user']}:{details['password']}"
        f"@{details['host']}:{details['port']}"
        f"/{details['dbname']}"
    )

def sqlite_url() -> str:
    return f"sqlite:///{SQLITE_PATH.absolute()}"

def wait_for_db(url: str, retries: int = 30, delay: int = 2) -> bool:
    global engine, SessionLocal

    logging.info("DB: Creating engine")

    engine = create_engine(url, echo=False, future=True)
    SessionLocal = sessionmaker(bind=engine, future=True)

    logging.info("DB: Beginning to attempt to connect to database.")
    for i in range(retries):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            logging.info("Database connection successful.")
            return True
        except OperationalError as err:
            logging.debug(f"DB attempt {i+1}/{retries} failed: {err}", exc_info=err)
            time.sleep(delay)

    logging.error("Database never became reachable.")
    return False

def initialize() -> bool:
    if force_sqlite is True:
        url = sqlite_url()
    else:
        db_details = db_login.get()
        if not db_details:
            raise ConnectionAbortedError("No DB Details to connect with! Run `backend.py --setup-db` to fix this!")
        url = postgres_url(db_details)

    if not wait_for_db(url):
        logging.error("Database connection failed.")
        return False

    Base.metadata.create_all(bind=engine)
    logging.info("Database ready and schema upgraded.")
    return True

def modernize() -> None:
    """
    Auto-sync database schema:
    - Creates missing tables
    - Adds missing columns
    - Does NOT remove or modify existing columns
    Safe for SQLite and PostgreSQL.
    """

    global engine

    if engine is None:
        initialize()

    inspector = inspect(engine)

    existing_tables = set(inspector.get_table_names())
    model_tables = Base.metadata.tables

    with engine.begin() as conn:
        for table_name, table in model_tables.items():
            if table_name not in existing_tables:
                logging.info(f"Creating missing table: {table_name}")
                table.create(bind=conn)
                continue

            existing_columns = {col["name"] for col in inspector.get_columns(table_name)}

            for column in table.columns:
                if column.name not in existing_columns:
                    logging.info(f"Adding missing column '{column.name}' to '{table_name}'")

                    # Compile column type for current dialect
                    column_type = column.type.compile(engine.dialect)

                    nullable = "NULL" if column.nullable else "NOT NULL"

                    default_clause = ""
                    if column.default is not None and hasattr(column.default, "arg"):
                        default_value = column.default.arg
                        if isinstance(default_value, str):
                            default_clause = f" DEFAULT '{default_value}'"
                        else:
                            default_clause = f" DEFAULT {default_value}"

                    sql = (
                        f"ALTER TABLE {table_name} "
                        f"ADD COLUMN {column.name} {column_type} "
                        f"{nullable}{default_clause}"
                    )

                    conn.execute(text(sql))

    logging.info("Database schema auto-synchronized.")