from fastapi.responses import HTMLResponse
from fastapi import APIRouter, Request
from pydantic import BaseModel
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
    if not path_exists:
        return HTMLResponse("exists", 200)
    else:
        return HTMLResponse("doesn't exist", 404)