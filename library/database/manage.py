from sqlalchemy.exc import OperationalError
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from library.database.tables import *
from library import helpers
import logging
import time
import json
import os

ROOT_DIR = helpers.get_root_dir()
config_dir = os.path.join(ROOT_DIR, "settings.json")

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
    db_details = db_login.get()
    if not db_details:
        raise ConnectionAbortedError("No DB Details to connect with! Run `backend.py --setup-db` to fix this!")
    url = postgres_url(db_details)

    if not wait_for_db(url):
        logging.error("PostgreSQL connection failed.")
        return False

    Base.metadata.create_all(bind=engine)
    logging.info("PostgreSQL Database ready and schema upgraded.")
    return True