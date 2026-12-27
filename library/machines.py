from library.database import manage, tables
from library import helpers
import requests
import logging

local_machine_id = helpers.get_local_machine_id()

def get_machines():
    with manage.get_session() as session:
        records = (
            session.query(tables.machine_record)
            .all()
        )
    return records

def get_machine(machine_id:str):
    with manage.get_session() as session:
        record = (
            session.query(tables.machine_record)
            .filter(tables.machine_record.identifier == machine_id)
            .one_or_none()
        )
    return record

async def check_reachable(machine_id:str):
    machine = get_machine(machine_id)
    if machine_id == local_machine_id:
        return True
    
    try:
        response = requests.get(f"{machine.host}/online", timeout=2)
    except requests.RequestException as err:
        logging.warning(f"Device {machine.identifier} reported offline by machine {local_machine_id}! error: {err}")

        # TODO: Have it check if other machines can reach that device
        return False

    if response.status_code == 200 and "Netdrive" in response.text:
        return True