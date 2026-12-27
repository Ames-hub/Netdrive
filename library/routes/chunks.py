from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi import APIRouter, Request, HTTPException
from library.database.manage import get_session
from library.database import tables
from library import storage
import asyncio
import logging
import shutil
import queue
import os

router = APIRouter()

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
@router.post("/chunk/{drive_id}/{file_id}/{sequence_id}")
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

@router.get("/chunk/{drive_id}/{file_id}/{sequence_id}")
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

@router.delete("/chunk/{drive_id}/{file_id}")
def chunk_delete(request: Request, drive_id: str, file_id: str):
    """Delete ALL parts of a file using the drive class."""
    if file_id in ("", ".", "..") or os.path.basename(file_id) != file_id:
        raise HTTPException(400, "Invalid file id.")

    target_drive = get_local_drive(drive_id)

    if not target_drive.delete(file_id):
        raise HTTPException(500, "Failed to delete chunks.")

    return HTMLResponse("ok", status_code=200)

@router.get("/chunk-usage/{drive_id}")
def chunk_usage(request: Request, drive_id: str):
    """Report disk space for one of this machine's drives."""
    target_drive = get_local_drive(drive_id)

    if not os.path.isdir(target_drive.path):
        logging.warning(f"Cannot find the folder location of drive {drive_id} on local machine")
        raise HTTPException(404, "Drive folder is missing on this machine.")

    return JSONResponse({
        "total": target_drive.total_bytes,
        "used": target_drive.total_used_bytes,
        "free": target_drive.unwritten_bytes,
        "available": target_drive.available_bytes
    })