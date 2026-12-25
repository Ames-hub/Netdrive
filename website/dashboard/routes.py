from jinja2 import ChoiceLoader, FileSystemLoader, Environment
from fastapi.templating import Jinja2Templates
from fastapi import APIRouter, Request
from library import drives
import os

router = APIRouter()

module_templates_path = os.path.join(os.path.dirname(__file__), "templates")
shared_templates_path = os.path.join("website", "shared", "templates")

env = Environment(
    loader=ChoiceLoader([
        FileSystemLoader(module_templates_path),
        FileSystemLoader(shared_templates_path),
    ])
)
templates = Jinja2Templates(env=env)

@router.get("/dash")
async def show_page(request: Request):
    all_drives = drives.get_drives(
        allow_parity_drives=True,
        allow_replication_drives=True
    )
    
    return templates.TemplateResponse(
        request,
        "dash.html",
        {
            "drives": all_drives
        }
    )