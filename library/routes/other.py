from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse
from fastapi import APIRouter, Request
from pydantic import BaseModel
from library import storage
import logging
import os

router = APIRouter()

@router.get("/online")
async def app_ping(request: Request):
    return HTMLResponse("Netdrive", status_code=200)

class directory_check(BaseModel):
    path: str

@router.post("/directory-exists")
async def check_dir(request: Request, data: directory_check):
    path_exists = os.path.exists(data.path)
    if path_exists:
        return HTMLResponse("exists", 200)
    else:
        # Note: If you see in the console that the route supposedly can't be found, that's not the case, its just this returning a 404.
        # Don't be fooled twice.
        return HTMLResponse("doesn't exist", 404)

@router.post("/evacuate-drive/{drive_id}")
async def evacuate_drive_route(request: Request, drive_id: str):
    drive = storage.drive(drive_id)
    try:
        success = await drive.evacuate()
    except storage.errors.NoAvailableDrives:
        raise HTTPException(400, "There's nowhere for us to evacuate the stored data.")

    if success:
        return HTMLResponse("evacuated", status_code=200)
    else:
        raise HTTPException(500, "Couldn't evacuate drive")