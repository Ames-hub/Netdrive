import secrets
import socket
import uuid
import json
import os

def get_root_dir():
    # TODO: Figure out how to make this not a relative location read, want absolute paths.
    with open('settings.json', 'r') as f:
        data = json.load(f)
        working_dir = data['working_dir']
    return working_dir

ROOT_DIR = get_root_dir()
config_dir = os.path.join(ROOT_DIR, "settings.json")

def get_drive_data(drive_uuid: str):
    from library.database import tables, manage
    with manage.get_session() as session:
        drive_record = (
            session.query(tables.drive_record)
            .filter(tables.drive_record.identifier == drive_uuid)
            .one_or_none()
        )
    return drive_record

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
    from library.database import tables, manage
    machine_id = get_local_machine_id()
    with manage.get_session() as session:
        record = (
            session.query(tables.machine_record)
            .filter(tables.machine_record.identifier == machine_id)
            .one_or_none()
        )
        if record:
            record.host = host  # Already registered, so just update the address.
        else:
            label = str(secrets.token_hex(4))  # A randomly generated label to be changed by the user.
            session.add(tables.machine_record(identifier=machine_id, host=host, label=label))
        session.commit()
    return True

def check_registered():
    from library.database import tables, manage
    machine_id = get_local_machine_id()
    with manage.get_session() as session:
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

def ensure_json_values():
    with open('settings.json', 'r') as f:
        data: json = json.load(f)
        data['working_dir'] = ROOT_DIR
        force_sqlite = data.get('force-sqlite', None)
        APP_PORT = data.get("app-port", None)
        use_ssl = data.get("use-ssl", None)

    if force_sqlite is None:
        force_sqlite = False
        data['force-sqlite'] = False
    if APP_PORT is None:
        data['app-port'] = 8099
        APP_PORT = 8099
    if use_ssl is None:
        data['use-ssl'] = False
    
    with open('settings.json', 'w') as f:
        json.dump(data, f, indent=4)

    return data
