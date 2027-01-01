from datetime import datetime
from library import helpers
import logging
import os

# Builds the settings file on start
if not os.path.exists("settings.json"):
    with open("settings.json", "w") as f:
        f.write("{}")

# Save where the root directory is
os.makedirs("logs", exist_ok=True)
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
settings = helpers.ensure_json_values()

day = datetime.now().strftime("%Y-%m-%d")
logging.basicConfig(
    filename=os.path.abspath(f"logs/{day}.log"),
    level=logging.INFO,
    format="{asctime}|{filename}:{lineno}|{levelname}|{message}",
    style="{",
)

from library import parity, integrity, ftp
from library.database import manage
from datetime import datetime
from fastapi import FastAPI
from library import drives
from library import cli
import threading
import asyncio
import uvicorn
import sys

integrity.check_files()
manage.initialize()
manage.modernize()

if "--setup-db" in sys.argv:
    username = input("DB Username >>> ")
    password = input("DB Password >>> ")
    host = input("DB Hostname (without port) >>> ")
    port = input("DB Port >>> ")
    dbname = input("DB Name/Schema >>> ")

    success = manage.db_login.save(
        username=username,
        password=password,
        host=host,
        port=port,
        dbname=dbname
    )

    if success:
        print("Successfully saved DB details.")
        sys.exit(0)
    else:
        print("Failed to save DB Details :(")
        # TODO: Check if exit code is right
        sys.exit(1)

is_registered = helpers.check_registered()

if not is_registered:
    if not manage.db_login.get() and not settings['force-sqlite']:
        print("Must have set up the database with `backend.py --setup-db` to begin registering this device")
        # TODO: Check if exit code correct
        sys.exit(1)

    suggested = helpers.guess_host()
    host = input(f"Address other machines use to reach this one [{suggested}] >>> ").strip() or suggested

    if helpers.register_machine(host.rstrip("/")):
        print("Successfully registered this machine.")
        sys.exit(0)
    else:
        print("Failed to register this machine :(")
        # TODO: Check if exit code correct
        sys.exit(1)

if "--add-drive" in sys.argv:
    print("Enter the full file system path (Linux Only) to where you want us to save files to for this drive.")
    print("Directory MUST be present on this device, not another device.")
    path = input(">>> ")
    if not os.path.exists(path):
        print("Netdrive cannot see that file directory, please ensure it does exist.")
        # TODO: Check if exit code correct
        sys.exit(1)

    success = drives.save_drive(drive_path=path, machine_id=helpers.get_local_machine_id())
    if not success:
        print("Failed to save drive!")
        # TODO: Check if exit code correct
        sys.exit(1)
    else:
        print("Drive saved successfully.")
        sys.exit(0)
elif "--cli" in sys.argv:
    cli.main()
    sys.exit(0)
elif "--cli-simple" in sys.argv:
    cli.main(simple_mode=True)
    sys.exit(0)

os.makedirs("logs", exist_ok=True)
date = datetime.now()

logging.basicConfig(
    filename=os.path.abspath(
        f"logs/{date.strftime('%Y-%m-%d')}.log"
    ),
    level=logging.INFO,
    format=(
        "{asctime}|{filename}:{lineno}|{levelname}|{message}"
    ),
    style="{",
)

fastapp = FastAPI()
APP_PORT = settings['app-port']

# Import all of the app backend routes
from library.routes.chunks import router as chunks_router
from library.routes.files import router as files_router
from library.routes.other import router as other_router

fastapp.include_router(chunks_router)
fastapp.include_router(files_router)
fastapp.include_router(other_router)

# Start the FTP server in a separate thread.
ftp_thread = threading.Thread(
    target=ftp.start_server,
    name="Netdrive FTP",
    daemon=True
)

ftp_thread.start()

# Start the parity worker in its own thread.
parity_thread = threading.Thread(
    target=lambda: asyncio.run(parity.parity_worker()),
    name="Netdrive parity",
    daemon=True
)

parity_thread.start()

# TODO: Add a setting to turn on SSL for the API. Must also make the FTP server FTPS.
config = uvicorn.Config(
    fastapp,
    host="0.0.0.0",
    port=APP_PORT,
    loop="asyncio",
    lifespan="on",
    reload=False,
)
server = uvicorn.Server(config)

# Include the webui if the args say to
if "--webui" in sys.argv:
    import frontend
    webui_thread = threading.Thread(
        target=lambda: asyncio.run(frontend.run_website()),
        name="Netdrive webui",
        daemon=True
    )
    webui_thread.start()

try:
    print("Netdrive is running; do note that netdrive is not a RAID array. There is no data protection.")
    logging.info("Netdrive is running; do note that netdrive is not a RAID array. There is no data protection.")
    asyncio.run(server.serve())
except KeyboardInterrupt:
    print("Shutdown signal detected, ending process.")
finally:
    ftp.stop_server()
    ftp_thread.join(timeout=5)