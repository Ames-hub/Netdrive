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

@router.get("/dash")
async def show_page(request: Request):
    all_drives = drives.get_drives(
        allow_parity_drives=True,
        allow_replication_drives=True,
        allow_untrusted=True
    )
    # All drives that are used for storage, and not for replication or parity.
    array = storage.array(all_drives)
    devices = machines.get_machines()

    machine_count = 0
    machine_online_count = 0
    machine_offline_count = 0

    for device in devices:
        reachable = machine_online_cache.get(device.identifier, None)
        if reachable == None:
            # TODO: Make this so that it doesn't need to explicitly check, and can check based on past write behavior.
            reachable = await machines.check_reachable(device.identifier)
            machine_online_cache[device.identifier] = reachable
        machine_count += 1

        if reachable:
            machine_online_count += 1
        else:
            machine_offline_count += 1

    # Checks if parity is okay
    parity_warning = not parity.check_okay()    

    return templates.TemplateResponse(
        request,
        "dash.html",
        {
            "drives": all_drives,
            # TODO: Have these check configs and the drives to see if something might be wrong with either
            "parity_warning": parity_warning,
            "replication_warning": False,  #  Replication is not implemented yet. Its always ok.
            "low_storage_warning": array.low_storage,
            "no_drives_added": len(all_drives) == 0,
            "storage_usage": {
                "capacity": array.capacity,  # total free bytes across entire array
                "free": array.capacity - array.capacity_used,
                "used": array.total_used_bytes,  # "used" as in used for file storage, not replication or otherwise.
                "parity": array.total_parity_used,
                "replication": array.total_replication_used,
            },
            "drive_types": {
                "total": array.storage_drive_count + array.parity_drive_count + array.replication_drive_count,
                "storage": array.storage_drive_count,
                "parity": array.parity_drive_count,
                "replication": array.replication_drive_count,
            },
            "net_machines": {
                "total": machine_count,
                "online": machine_online_count,
                "offline": machine_offline_count,
            }
        }
    )