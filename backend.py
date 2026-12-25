from datetime import datetime
import logging
import json
import os

# Builds the settings file on start
if not os.path.exists("settings.json"):
    with open("settings.json", "w") as f:
        f.write("{}")

# Save where the root directory is
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
with open('settings.json', 'r') as f:
    data = json.load(f)
    data['working_dir'] = ROOT_DIR
    force_sqlite = data.get('force-sqlite', None)

with open('settings.json', 'w') as f:
    if force_sqlite is None:
        force_sqlite = False
        data['force-sqlite'] = False
    json.dump(data, f, indent=4)

day = datetime.now().strftime("%Y-%m-%d")
logging.basicConfig(
    filename=os.path.abspath(f"logs/{day}.log"),
    level=logging.INFO,
    format="{asctime}|{filename}:{lineno}|{levelname}|{message}",
    style="{",
)

from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi import FastAPI, Request, HTTPException
from library import filesystem, parity, integrity
from library.database.manage import get_session
from starlette.requests import ClientDisconnect
from library import helpers, drives, storage
from library.database import tables, manage
from library.files import file_record
from datetime import datetime
from library import cli
import mimetypes
import threading
import tempfile
import asyncio
import uvicorn
import shutil
import queue
import sys

manage.initialize()
manage.modernize()
integrity.check_files()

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
    if not manage.db_login.get() and not force_sqlite:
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
APP_PORT = 8099

@fastapp.get("/online")
async def app_ping(request: Request):
    return HTMLResponse("Netdrive", status_code=200)

# ---------------------------------------------------------------------------
# Node-to-node helpers. These only ever touch THIS machine's drives.
# ---------------------------------------------------------------------------
def local_drive_path(drive_id: str) -> str:
    """ Look up a drive's folder and make sure the drive lives on THIS machine. """
    with get_session() as session:
        record = (
            session.query(tables.drive_record)
            .filter(tables.drive_record.identifier == drive_id)
            .one_or_none()
        )
        if record is None:
            raise HTTPException(404, "Unknown drive.")
        machine_id = record.machine_id
        directory = record.directory

    if machine_id != storage.local_machine_id:
        raise HTTPException(400, "That drive is not on this machine.")

    return directory

def get_local_drive(drive_id: str) -> storage.drive:
    """
    Find a drive belonging to this machine and return its drive object.
    """
    with get_session() as session:
        record = (
            session.query(tables.drive_record)
            .filter(tables.drive_record.identifier == drive_id)
            .one_or_none()
        )

        if record is None:
            raise HTTPException(404, "Unknown drive.")

        machine_id = record.machine_id

    if machine_id != storage.local_machine_id:
        raise HTTPException(400, "That drive is not on this machine.")

    return storage.drive(drive_id)

def chunk_path(drive_id: str, file_id: str) -> str:
    """ Full path of one chunk on a local drive. """
    # file_id becomes a file name, so refuse anything that could point outside the drive folder.
    if file_id in ("", ".", "..") or os.path.basename(file_id) != file_id:
        raise HTTPException(400, "Invalid file id.")
    return os.path.join(local_drive_path(drive_id), file_id)

# ---------------------------------------------------------------------------------------
# Node-to-node routes. That's one chunk, one local drive, and no calls to other machines.
# ---------------------------------------------------------------------------------------
@fastapp.post("/chunk/{drive_id}/{file_id}/{sequence_id}")
async def chunk_write(request: Request, drive_id: str, file_id: str, sequence_id: int):
    """Store ONE part of a file using the drive class."""
    target_drive = get_local_drive(drive_id)

    blocks = queue.Queue(maxsize=8)
    finished = object()

    def block_generator():
        while True:
            block = blocks.get()

            if block is finished:
                break

            if isinstance(block, Exception):
                raise OSError("Incoming chunk stream failed.") from block

            yield block

    # Run the synchronous drive.write() in a background thread.
    writer = asyncio.create_task(
        asyncio.to_thread(
            target_drive.write,
            block_generator(),
            file_id,
            sequence_id
        )
    )

    try:
        async for block in request.stream():
            await asyncio.to_thread(blocks.put, block)

    except Exception as err:
        logging.error(f"Chunk upload failed: {err!r}")
        await asyncio.to_thread(blocks.put, err)
        await writer
        raise HTTPException(500, "Failed to receive chunk.")

    await asyncio.to_thread(blocks.put, finished)

    if not await writer:
        raise HTTPException(500, "Failed to write chunk.")

    return HTMLResponse("ok", status_code=200)

@fastapp.get("/chunk/{drive_id}/{file_id}/{sequence_id}")
def chunk_read(request: Request, drive_id: str, file_id: str, sequence_id: int):
    """Return ONE part of a file using the drive class."""
    target_drive = get_local_drive(drive_id)

    try:
        return StreamingResponse(
            target_drive.iter_read(file_id, sequence_id),
            media_type="application/octet-stream"
        )
    except OSError as err:
        logging.error("Chunk read failed.", exc_info=err)
        raise HTTPException(404, "Chunk not found.")

@fastapp.delete("/chunk/{drive_id}/{file_id}")
def chunk_delete(request: Request, drive_id: str, file_id: str):
    """Delete ALL parts of a file using the drive class."""
    if file_id in ("", ".", "..") or os.path.basename(file_id) != file_id:
        raise HTTPException(400, "Invalid file id.")

    target_drive = get_local_drive(drive_id)

    if not target_drive.delete(file_id):
        raise HTTPException(500, "Failed to delete chunks.")

    return HTMLResponse("ok", status_code=200)

@fastapp.get("/chunk-usage/{drive_id}")
def chunk_usage(request: Request, drive_id: str):
    """Report disk space for one of this machine's drives."""
    target_drive = get_local_drive(drive_id)

    if not os.path.isdir(target_drive.path):
        logging.warning(f"Cannot find the folder location of drive {drive_id} on local machine")
        raise HTTPException(404, "Drive folder is missing on this machine.")

    usage = shutil.disk_usage(target_drive.path)

    return JSONResponse({
        "total": usage.total,
        "used": usage.used,
        "free": usage.free
    })

# ------------------------------------------------------------------------------
# Client-facing routes. These use file_record/array and may talk to other nodes.
# ------------------------------------------------------------------------------
@fastapp.get("/give-me-file/{file_id}")
def file_give(request: Request, file_id: str):
    """ Reassemble a file from its parts and send it back to the client. """
    file = file_record(file_id)
    if not file.exists:
        raise HTTPException(404, "No such file.")

    blocks = file.stream()
    if blocks is None:
        raise HTTPException(500, "Could not read every part of the file.")

    return StreamingResponse(
        blocks,
        status_code=200,
        media_type=file.mime_type,
        headers={"Content-Length": str(file.record.size_bytes)}
    )

def store_file(file_id: str, filename: str, source, size: int):
    """ Blocking half of an upload. Runs in a worker thread so the event loop stays free. """
    file = file_record(file_id)
    if file.exists:
        raise HTTPException(409, "A file with that ID already exists.")

    # part_records point at this row, so it has to exist before any parts are written.
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    with get_session() as session:
        session.add(
            tables.file_record(
                identifier=file_id,
                filename=filename,
                mime_type=mime_type,
                size_bytes=size,
            )
        )
        session.commit()

    try:
        success = file.write_stream(source, size)
    except Exception:
        logging.exception(f"Upload of {file_id} raised while writing parts.")
        success = False

    if not success:
        # Don't leave a file record behind for a file that was never stored.
        with get_session() as session:
            session.query(tables.file_record).filter_by(identifier=file_id).delete()
            session.commit()
        raise HTTPException(400, "Failed to save file.")

    return HTMLResponse("ok", status_code=200)

@fastapp.post("/receive-file/{file_id}/{filename}")
async def file_receive(request: Request, file_id: str, filename: str):
    """ Receive a whole file from a client, split it across the drives and record it. """
    upload = tempfile.TemporaryFile()
    size = 0

    try:
        async for block in request.stream():
            size += len(block)
            await asyncio.to_thread(upload.write, block)

        if size == 0:
            raise HTTPException(400, "No file bytes found in request body.")

        return await asyncio.to_thread(store_file, file_id, filename, upload, size)
    except ClientDisconnect:
        raise HTTPException(400, "Client disconnected during upload.")
    finally:
        upload.close()

@fastapp.delete("/delete-file/{file_id}")
def file_delete(request: Request, file_id: str):
    """ Delete every part of a file, then its record. """
    file = file_record(file_id)
    if not file.exists:
        raise HTTPException(404, "No such file.")

    if not file.delete():
        raise HTTPException(400, "Failed to delete file.")

    # All parts are gone, so the file record can go too.
    with get_session() as session:
        session.query(tables.file_record).filter(tables.file_record.identifier == file_id).delete()
        session.commit()

    return HTMLResponse("ok", status_code=200)

# Start the FTP server in a separate thread.
ftp_thread = threading.Thread(
    target=filesystem.start_server,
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

config = uvicorn.Config(
    fastapp,
    host="0.0.0.0",
    port=APP_PORT,
    loop="asyncio",
    lifespan="on",
    reload=False,
)
server = uvicorn.Server(config)

try:
    print("Netdrive is running; do note that netdrive is not a RAID array. There is no data protection.")
    logging.info("Netdrive is running; do note that netdrive is not a RAID array. There is no data protection.")
    asyncio.run(server.serve())
except KeyboardInterrupt:
    print("Shutdown signal detected, ending process.")
    sys.exit(0)