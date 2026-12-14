from library.database.manage import get_session
from library.database import tables
import socket
import uuid
import json
import os

ROOT_DIR = os.getcwd()
config_dir = os.path.join(ROOT_DIR, "settings.json")

# Builds the settings file on start
if not os.path.exists("settings.json"):
    with open("settings.json", "w") as f:
        f.write("{}")

def get_local_machine_id():
    with open(config_dir, "r") as f:
        data = json.load(f)
    local_machine_id = data.get('machine_id', None)
    if not local_machine_id:
        local_machine_id = str(uuid.uuid4())
        with open(config_dir, "w") as f:
            data['machine_id'] = local_machine_id
            json.dump(data, f, indent=4)
    return local_machine_id

def guess_host(port: int = 8099) -> str:
    """ Best guess at this machine's LAN address. Only a suggested default; the user confirms it. """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Nothing is sent. This just asks the OS which network interface it would use.
        sock.connect(("10.255.255.255", 1))
        ip = sock.getsockname()[0]
    except OSError:
        ip = "127.0.0.1"
    finally:
        sock.close()
    return f"http://{ip}:{port}"

def register_machine(host: str) -> bool:
    """ Saves this machine, and the address other machines reach it at, to the database. """
    machine_id = get_local_machine_id()
    with get_session() as session:
        record = (
            session.query(tables.machine_record)
            .filter(tables.machine_record.identifier == machine_id)
            .one_or_none()
        )
        if record:
            record.host = host  # Already registered, so just update the address.
        else:
            session.add(tables.machine_record(identifier=machine_id, host=host))
        session.commit()
    return True

def check_registered():
    machine_id = get_local_machine_id()
    with get_session() as session:
        record = (
            session.query(tables.machine_record)
            .filter(tables.machine_record.identifier == machine_id)
            .one_or_none()
        )
        if record:
            return True
        else:
            return False
    return True