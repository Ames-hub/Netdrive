from jinja2 import ChoiceLoader, FileSystemLoader, Environment
from fastapi.templating import Jinja2Templates
from library import drives, storage, machines
from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse
from fastapi import APIRouter, Request
from pydantic import BaseModel
import cachetools
import os

router = APIRouter()
machine_online_cache = cachetools.TTLCache(100, ttl=500)

module_templates_path = os.path.join(os.path.dirname(__file__), "templates")
shared_templates_path = os.path.join("website", "shared", "templates")
ONE_GIGABYTE = 1000000000

env = Environment(
    loader=ChoiceLoader([
        FileSystemLoader(module_templates_path),
        FileSystemLoader(shared_templates_path),
    ])
)
templates = Jinja2Templates(env=env)

@router.get("/drives/v/{drive_id}")
async def show_page(request: Request, drive_id:str):
    all_drives = drives.get_drives(
        allow_parity_drives=True,
        allow_replication_drives=True,
        allow_untrusted=True
    )
    drive = storage.drive(drive_id)

    return templates.TemplateResponse(
        request,
        "drive.html",
        {
            "drives": all_drives,
            "drive_id": drive.uuid,
            "label": drive.label,
            "issues": drive.issues,
            "available_bytes": drive.available_bytes,
            "used_bytes": drive.total_used_bytes,
            "for_parity": drive.data.parity,
            "for_replication": drive.data.replication,
            "folder_path": drive.path,  # Where it can be found on a machine
            "machine_id": drive.machine.identifier,  # what machine the drive is on
        }
    )

@router.delete("/drive/eject/{drive_id}")
async def eject_drive(request: Request, drive_id:str):
    drive = storage.drive(drive_id)
    try:
        evac_success = await drive.evacuate()
    except storage.errors.NoAvailableDrives:
        raise HTTPException(400, "There's nowhere for us to evacuate the stored data.")

    if not evac_success:
        raise HTTPException(500, "Evacuation error, data may have been damaged!")
    del_success = drive.destroy()
    if not del_success:
        raise HTTPException(500, "Data evacuated, but failed to delete drive!")

    return HTMLResponse("Drive ejected", status_code=200)

@router.get("/drives/create")
async def show_make_page(request: Request):
    machines_list = machines.get_machines()
    return templates.TemplateResponse(
        request,
        "create.html",
        {
            "machines": machines_list
        }
    )

class drive_make_data(BaseModel):
    folder_path: str
    for_parity: bool
    for_replication: bool
    label: str
    machine_id: str
    max_usage: int

@router.put("/drives/create")
async def show_page(request: Request, data: drive_make_data):
    if data.for_parity and data.for_replication:
        raise HTTPException(400, "Cannot have a drive be for both parity and replication.")

    success = drives.save_drive(
        drive_path=data.folder_path,
        machine_id=data.machine_id,
        for_replication=data.for_replication,
        for_parity=data.for_parity,
        max_usage=data.max_usage,
        label=data.label
    )

    if success:
        return HTMLResponse("Drive created successfully", 200)
    else:
        return HTMLResponse("Drive was not created", 500)