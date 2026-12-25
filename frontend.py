from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from datetime import datetime, timezone, timedelta
from fastapi.staticfiles import StaticFiles
from cryptography.x509.oid import NameOID
from library.database import manage
from cryptography import x509
from datetime import datetime
from library import helpers
from fastapi import FastAPI
from pathlib import Path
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

def generate_self_signed_cert(
    key_path: str = "certs/private.key",
    cert_path: str = "certs/public.pem",
):
    # Generate private key
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    # Certificate identity
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "AU"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "WebApp"),
        x509.NameAttribute(NameOID.COMMON_NAME, "localhost"),
    ])

    # Create self-signed certificate
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=365))
        .add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1")),
            ]),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )

    # Save private key
    Path(key_path).write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )

    # Save certificate
    Path(cert_path).write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
    )

    return key_path, cert_path

def run_website():
    app_port = settings["app-port"]
    if settings["use-ssl"]:
        private_key_path = "certs/private.key"
        public_key_path = "certs/public.pem"
        if not os.path.exists(private_key_path) or not os.path.exists(public_key_path):
            generate_self_signed_cert(key_path=private_key_path, cert_path=public_key_path)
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