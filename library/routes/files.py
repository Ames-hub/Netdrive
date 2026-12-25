from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi import APIRouter, Request, HTTPException
from library.database.manage import get_session
from starlette.requests import ClientDisconnect
from library.database import tables
from library import files
import mimetypes
import tempfile
import asyncio
import logging

router = APIRouter()

@router.get("/online")
async def app_ping(request: Request):
    return HTMLResponse("Netdrive", status_code=200)

# ------------------------------------------------------------------------------
# Client-facing routes. These use file_record/array and may talk to other nodes.
# ------------------------------------------------------------------------------
@router.get("/give-me-file/{file_id}")
def file_give(request: Request, file_id: str):
    """ Reassemble a file from its parts and send it back to the client. """
    file = files.file_record(file_id)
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
    file = files.file_record(file_id)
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

@router.post("/receive-file/{file_id}/{filename}")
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

@router.delete("/delete-file/{file_id}")
def file_delete(request: Request, file_id: str):
    """ Delete every part of a file, then its record. """
    file = files.file_record(file_id)
    if not file.exists:
        raise HTTPException(404, "No such file.")

    if not file.delete():
        raise HTTPException(400, "Failed to delete file.")

    # All parts are gone, so the file record can go too.
    with get_session() as session:
        session.query(tables.file_record).filter(tables.file_record.identifier == file_id).delete()
        session.commit()

    return HTMLResponse("ok", status_code=200)