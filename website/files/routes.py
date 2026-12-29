from jinja2 import ChoiceLoader, FileSystemLoader, Environment
from fastapi.templating import Jinja2Templates
from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse
from fastapi import APIRouter, Request
from library import filesystem
from pydantic import BaseModel
import cachetools
import os

router = APIRouter()
machine_online_cache = cachetools.TTLCache(100, ttl=500)

module_templates_path = os.path.join(os.path.dirname(__file__), "templates")
shared_templates_path = os.path.join("website", "shared", "templates")

env = Environment(
    loader=ChoiceLoader([
        FileSystemLoader(module_templates_path),
        FileSystemLoader(shared_templates_path),
    ])
)
templates = Jinja2Templates(env=env)

@router.get("/ftp")
async def show_page(request: Request):
    return templates.TemplateResponse(
        request,
        "ftp.html",
    )

@router.post("/ftp/dir")
async def show_page(request: Request):
    data: dict = await request.json()
    path = data.get("path", None)
    if path is None:
        raise HTTPException(400, "Must provide a path.")

    directory = filesystem.get_directory(path)

    return JSONResponse(
        directory,
        status_code=200
    )