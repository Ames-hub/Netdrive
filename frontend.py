from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi import FastAPI, Request
from library.database import manage
from datetime import datetime
from datetime import datetime
from library import helpers
import importlib
import logging
import asyncio
import uvicorn
import sys
import os

manage.initialize()
manage.modernize()

os.makedirs("logs", exist_ok=True)
date = datetime.now()
fastapp = FastAPI()
settings = helpers.ensure_json_values()

logging.basicConfig(
    filename=os.path.abspath(
        f"logs/{date.strftime('%Y-%m-%d')}.log"
    ),
    level=logging.INFO,
    format=(
        "{asctime}|{filename}:{lineno}|{levelname}|{message}"
    ),
    style="{",
)

modules_dir = "website"
disabled_modules = []
loaded_routers = set()
mounted_statics = set()
checked_route_modules = set()
loaded_middlewares = set()

@fastapp.get("/")
async def root_route(request: Request):
    # TODO: Make this send you to login if you're not logged in
    return RedirectResponse("/dash")

for root, dirs, files in os.walk(modules_dir):
    rel_path = os.path.relpath(root, modules_dir)
    if rel_path == ".":
        continue

    module_parts = rel_path.split(os.sep)
    top_level_module = module_parts[0]

    if top_level_module in disabled_modules:
        logging.info(f"[!] Skipping disabled module: {top_level_module}")
        dirs[:] = []
        continue

    if "__pycache__" in module_parts:
        continue

    # Static Mounting
    static_path = os.path.join(root, "static")
    if os.path.isdir(static_path):
        mount_key = rel_path.replace(os.sep, "/")
        if mount_key not in mounted_statics:
            mount_path = f"/static/{mount_key}"
            fastapp.mount(
                mount_path,
                StaticFiles(directory=static_path),
                name=f"{mount_key}_static"
            )
            mounted_statics.add(mount_key)
            logging.info(f"[✓] Mounted static files for {mount_key} at {mount_path}")

    # Router Handling
    if "routes.py" in files:
        module_import_path = f"{modules_dir}." + ".".join(module_parts) + ".routes"

        if module_import_path in checked_route_modules:
            continue

        checked_route_modules.add(module_import_path)

        try:
            module = importlib.import_module(module_import_path)
            if hasattr(module, "router"):
                fastapp.include_router(module.router)
                loaded_routers.add(module_import_path)
                logging.info(f"[✓] Loaded router from {module_import_path}")
            else:
                logging.info(f"[!] No 'router' found in {module_import_path}")
        except Exception as err:
            logging.error(
                f"[✗] Failed to load {module_import_path}: {err}",
                exc_info=err
            )

def run_website():
    app_port = settings["app-port"]
    if settings["use-ssl"]:
        private_key_path = "certs/private.key"
        public_key_path = "certs/public.pem"
        if not os.path.exists(private_key_path) or not os.path.exists(public_key_path):
            helpers.generate_self_signed_cert(key_path=private_key_path, cert_path=public_key_path)
            logging.info("Generated self-signed certificates")

        config = uvicorn.Config(
            fastapp,
            host="0.0.0.0",
            port=app_port,
            loop="asyncio",
            lifespan="on",
            reload=False,
            ssl_keyfile=private_key_path,
            ssl_certfile=public_key_path,
        )
    else:
        config = uvicorn.Config(
            fastapp,
            host="0.0.0.0",
            port=app_port,
            loop="asyncio",
            lifespan="on",
            reload=True,
        )
    server = uvicorn.Server(config)

    try:
        logging.info("Web server now being served")
        asyncio.run(server.serve())
    except KeyboardInterrupt:
        print("Shutdown signal detected, ending process.")
        sys.exit(0)

run_website()