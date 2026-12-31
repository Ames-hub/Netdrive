from jinja2 import ChoiceLoader, FileSystemLoader, Environment
from fastapi.templating import Jinja2Templates
from fastapi import APIRouter, Request
from library import drives, machines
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

@router.get("/storage")
async def show_page(request: Request):
    all_drives = drives.get_drives(
        allow_parity_drives=True,
        allow_replication_drives=True,
        allow_untrusted=True
    )
    all_machines = machines.get_machines()

    return templates.TemplateResponse(
        request,
        "storage.html",
        {
            "drives": all_drives,
            "machines": all_machines
        }
    )