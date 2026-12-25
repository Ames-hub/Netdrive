from fastapi.responses import HTMLResponse
from fastapi import APIRouter, Request

router = APIRouter()

@router.get("/online")
async def app_ping(request: Request):
    return HTMLResponse("Netdrive", status_code=200)