from jinja2 import ChoiceLoader, FileSystemLoader, Environment
from library import drives, storage, parity, machines
from fastapi.templating import Jinja2Templates
from fastapi import APIRouter, Request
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
        allow_replication_drives=True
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

@router.get("/drives/create")
async def show_page(request: Request):
    return templates.TemplateResponse(
        request,
        "create.html",
    )