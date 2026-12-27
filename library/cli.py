"""
Warning: AI Generated code.
Liable to be buggy, but if its not then great. Because I hate doing frontend work.

Netdrive CLI: a keyboard-driven menu for configuring this node.
"""

import sys
if __name__ == "__main__":
    print("You cannot call this file directly. To run the cli, run it through backend.py with `python backend.py --cli`")
    sys.exit()

from library import helpers, storage
from typing import Callable
import logging
import getpass
import json
import os

# Set to True to force basic text-based menus.
# Set to False to automatically detect terminal capabilities.
FALLBACK_MODE = False

# Everything in the app finds settings.json relative to the current folder, so always work from
# the folder this file lives in. Otherwise running the CLI from somewhere else would quietly
# create a second, empty settings.json.
ROOT_DIR = helpers.get_root_dir()
os.chdir(ROOT_DIR)
SETTINGS_PATH = os.path.join(ROOT_DIR, "settings.json")

# library.instances reads settings.json the moment it is imported, so the file has to exist first.
if not os.path.exists(SETTINGS_PATH) or os.path.getsize(SETTINGS_PATH) == 0:
    with open(SETTINGS_PATH, "w") as f:
        json.dump({}, f, indent=4)

with open(SETTINGS_PATH, "r") as f:
    data = json.load(f)
    FORCE_SQLITE = data['force-sqlite']

# Send the library's log messages to a file so they don't scribble over the menus.
os.makedirs("logs", exist_ok=True)
logging.basicConfig(
    filename=os.path.abspath("logs/cli.log"),
    level=logging.INFO,
    format="{asctime}|{filename}:{lineno}|{levelname}|{message}",
    style="{",
)

import requests
from library.database import manage, tables
from library import drives as drive_conf, helpers


# ---------------------------------------------------------------------------
# Keyboard + menu plumbing (standard library only)
# ---------------------------------------------------------------------------
def supports_keyboard() -> bool:
    """Check whether the terminal supports interactive keyboard menus."""
    if FALLBACK_MODE:
        return False

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return False

    if os.name == "nt":
        return True

    try:
        import termios
        import tty
        termios.tcgetattr(sys.stdin.fileno())
        return True
    except (ImportError, OSError, ValueError):
        return False


def read_key() -> str:
    """Wait for one key press. Returns 'up', 'down', 'enter', 'esc', or the typed character."""
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            return {"H": "up", "P": "down"}.get(msvcrt.getwch(), "other")
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch in ("\r", "\n"):
            return "enter"
        if ch == "\x1b":
            return "esc"
        return ch

    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)

    try:
        tty.setcbreak(fd)
        ch = os.read(fd, 1).decode(errors="ignore")

        if ch == "":
            return "esc"

        if ch == "\x1b":
            # Arrow keys arrive as ESC [ A / ESC [ B.
            # A lone ESC is the Escape key itself.
            rest = ""
            while len(rest) < 2 and select.select([fd], [], [], 0.05)[0]:
                rest += os.read(fd, 1).decode(errors="ignore")

            if rest.endswith("A"):
                return "up"
            if rest.endswith("B"):
                return "down"
            return "esc" if not rest else "other"

        if ch in ("\r", "\n"):
            return "enter"

        return ch

    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def interactive() -> bool:
    return supports_keyboard()


def header(title: str):
    if interactive():
        sys.stdout.write("\x1b[2J\x1b[H")
        sys.stdout.flush()

    print(f"=== {title} ===\n")


def menu(title: str, options: list[str], start: int = 0) -> int | None:
    """Arrow-key menu, or numbered menu when fallback mode is enabled."""
    if not interactive():
        return numbered_menu(title, options)

    index = start
    print(title)
    print("  (Up/Down to move, Enter to select, Esc to go back)\n")

    first_draw = True

    while True:
        if not first_draw:
            sys.stdout.write(f"\x1b[{len(options)}A")

        first_draw = False

        for i, option in enumerate(options):
            line = f"  > {option}" if i == index else f"    {option}"

            if i == index:
                line = f"\x1b[7m{line}\x1b[0m"

            sys.stdout.write(f"\r\x1b[2K{line}\n")

        sys.stdout.flush()

        key = read_key()

        if key in ("up", "k"):
            index = (index - 1) % len(options)
        elif key in ("down", "j"):
            index = (index + 1) % len(options)
        elif key == "enter":
            print()
            return index
        elif key in ("esc", "q"):
            print()
            return None


def numbered_menu(title: str, options: list[str]) -> int | None:
    """Fallback for when input isn't a real terminal or keyboard menus are disabled."""
    print(title)

    for number, option in enumerate(options, 1):
        print(f"  {number}. {option}")

    answer = input("Choose a number (blank to go back) >>> ").strip()

    if answer.isdigit() and 1 <= int(answer) <= len(options):
        return int(answer) - 1

    return None


def pause():
    if interactive():
        print("\nPress any key to continue...")
        read_key()
    else:
        input("\nPress Enter to continue...")


def ask(question: str, default: str = "") -> str:
    """Prompt for text. Pressing Enter keeps the default."""
    suffix = f" [{default}]" if default else ""
    return input(f"{question}{suffix} >>> ").strip() or default


def confirm(question: str, default_yes: bool = False) -> bool:
    return menu(question, ["Yes", "No"], start=0 if default_yes else 1) == 0


def format_size(num_bytes: int) -> str:
    size = float(num_bytes)

    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024

    return f"{size:.1f} TB"


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
_db_ok = False


def db_ready(force: bool = False) -> bool:
    """Try the saved database login once and make sure the tables exist."""
    global _db_ok

    if _db_ok and not force:
        return True

    _db_ok = False

    try:
        if FORCE_SQLITE:
            url = manage.sqlite_url()
        else:
            details = manage.db_login.get()
            url = manage.postgres_url(details)

        if not manage.wait_for_db(url, retries=1, delay=0):
            return False

        tables.Base.metadata.create_all(bind=manage.engine)

    except ConnectionAbortedError:
        return False
    except Exception as err:
        logging.exception("CLI database check failed")
        print(f"  Database error: {err}")
        return False

    _db_ok = True
    return True


def require_db() -> bool:
    if db_ready():
        return True

    print("The database isn't reachable yet. Set it up under 'Database' first.")
    return False


def show_database():
    try:
        details = manage.db_login.get()
    except ConnectionAbortedError:
        print("No database login saved yet.")
        return

    print(f"  Hostname:  {details['host']}")
    print(f"  Port:      {details['port']}")
    print(f"  Database:  {details['dbname']}")
    print(f"  Username:  {details['user']}")
    print(f"  Password:  {'*' * 8}")


def change_database():
    try:
        current = manage.db_login.get()
    except ConnectionAbortedError:
        current = {}

    print("Enter the PostgreSQL details. Press Enter to keep the value in [brackets].\n")

    host = ask("Hostname (without port)", str(current.get("host", "")))
    port_text = ask("Port", str(current.get("port", "5432")))
    dbname = ask("Database name", str(current.get("dbname", "")))
    user = ask("Username", str(current.get("user", "")))

    password = (
        getpass.getpass("Password (hidden; Enter keeps the current one) >>> ")
        or current.get("password", "")
    )

    if not (host and dbname and user and password):
        print("\nHostname, database, username and password are all required. Nothing was saved.")
        return

    if not port_text.isdigit():
        print("\nThe port must be a number. Nothing was saved.")
        return

    manage.db_login.save(
        username=user,
        password=password,
        host=host,
        port=int(port_text),
        dbname=dbname,
    )

    print("\nSaved. Testing the connection...")

    if db_ready(force=True):
        print("Connected, and the tables are ready.")
    else:
        print("Saved, but I couldn't connect with those details.")


def test_database():
    print("Testing the connection...")

    if db_ready(force=True):
        print("Connected, and the tables are ready.")
    else:
        print("Couldn't connect. Check the details under 'Change login'.")


# ---------------------------------------------------------------------------
# Machines
# ---------------------------------------------------------------------------
def get_machine_host(machine_id: str) -> str | None:
    with manage.get_session() as session:
        record = (
            session.query(tables.machine_record)
            .filter(tables.machine_record.identifier == machine_id)
            .one_or_none()
        )

        return record.host if record else None


def all_machines() -> list[tuple[str, str]]:
    with manage.get_session() as session:
        records = (
            session.query(tables.machine_record)
            .order_by(tables.machine_record.identifier)
            .all()
        )

        return [(r.identifier, r.host) for r in records]


def ping(host: str) -> str:
    try:
        response = requests.get(f"{host}/online", timeout=3)
    except requests.RequestException:
        return "unreachable"

    if response.status_code == 200 and "Netdrive" in response.text:
        return "online"

    return "answered, but doesn't look like Netdrive"


def show_this_machine():
    machine_id = helpers.get_local_machine_id()

    print(f"  Machine ID:  {machine_id}")
    print(f"  Settings:    {SETTINGS_PATH}")

    if not require_db():
        return

    print(f"  Address:     {get_machine_host(machine_id) or 'not registered yet'}")


def register_this_machine():
    if not require_db():
        return

    machine_id = helpers.get_local_machine_id()
    suggested = get_machine_host(machine_id) or helpers.guess_host()

    print("Other machines use this address to reach this one.")
    print("It needs the scheme and port, e.g. http://192.168.1.50:8099\n")

    host = ask("Address", suggested).rstrip("/")

    if not host.startswith(("http://", "https://")):
        print("\nThe address must start with http:// or https://. Nothing was saved.")
        return

    helpers.register_machine(host)

    print(f"\nSaved. This machine is reachable at {host}")

    if "localhost" in host or "127.0.0.1" in host:
        print("Note: other machines can't reach 'localhost'. That's fine if this is your only machine.")


def list_machines():
    if not require_db():
        return

    local_id = helpers.get_local_machine_id()
    rows = all_machines()

    if not rows:
        print("No machines registered yet.")
        return

    print("Checking each machine...\n")

    for machine_id, host in rows:
        state = "this machine" if machine_id == local_id else ping(host)
        print(f"  {machine_id[:8]}  {host:<34} {state}")


def remove_machine():
    if not require_db():
        return

    local_id = helpers.get_local_machine_id()
    others = [(i, h) for i, h in all_machines() if i != local_id]

    if not others:
        print("There are no other machines to remove.")
        return

    choice = menu(
        "Which machine do you want to remove?",
        [f"{i[:8]}  {h}" for i, h in others],
    )

    if choice is None:
        return

    machine_id, host = others[choice]

    with manage.get_session() as session:
        drive_count = (
            session.query(tables.drive_record)
            .filter_by(machine_id=machine_id)
            .count()
        )

    if drive_count:
        print(f"{host} still has {drive_count} drive(s) registered. Remove those drives first.")
        return

    if not confirm(f"Remove {host}?"):
        return

    with manage.get_session() as session:
        session.query(tables.machine_record).filter_by(identifier=machine_id).delete()
        session.commit()

    print("Removed.")


# ---------------------------------------------------------------------------
# Drives
# ---------------------------------------------------------------------------
def all_drive_rows() -> list[tuple[str, str, str]]:
    """Returns (drive id, machine id, folder) for every registered drive."""
    with manage.get_session() as session:
        records = (
            session.query(tables.drive_record)
            .order_by(tables.drive_record.machine_id, tables.drive_record.directory)
            .all()
        )

        return [(r.identifier, r.machine_id, r.directory) for r in records]


def machine_names() -> dict[str, str]:
    names = dict(all_machines())
    names[helpers.get_local_machine_id()] = "this machine"
    return names


def check_drive(drive_id: str) -> tuple[bool, int]:
    """Returns (is it online, bytes free). Remote drives are asked over the network."""
    try:
        drive = storage.drive(drive_id)
    except Exception:
        logging.exception("Couldn't check drive %s", drive_id)
        return False, 0

    return drive.online, drive.available_bytes


def list_drives():
    if not require_db():
        return

    rows = all_drive_rows()

    if not rows:
        print("No drives registered yet.")
        return

    names = machine_names()
    print("Checking each drive...\n")

    for drive_id, machine_id, path in rows:
        online, free = check_drive(drive_id)
        status = f"online, {format_size(free)} free" if online else "offline"

        print(f"  {names.get(machine_id, machine_id[:8])}: {path}")
        print(f"      id {drive_id[:8]}   {status}")


def add_drive():
    if not require_db():
        return

    machine_id = helpers.get_local_machine_id()

    if get_machine_host(machine_id) is None:
        print("Register this machine first (This machine > Register or update address),")
        print("so other machines know where to find its drives.")
        return

    print(f"Current working directory: {os.getcwd()}")
    print("Enter the folder on THIS machine where Netdrive should store file pieces.")
    print("To add a drive on another machine, run this CLI on that machine.\n")

    raw = ask("Folder path")

    if not raw:
        print("\nNo path entered. Nothing was added.")
        return

    path = os.path.abspath(os.path.expanduser(raw))

    if any(m == machine_id and p == path for _, m, p in all_drive_rows()):
        print("\nThat folder is already registered as a drive.")
        return

    if not os.path.isdir(path):
        if not confirm(f"{path} doesn't exist. Create it?", default_yes=True):
            return

        os.makedirs(path, exist_ok=True)

    # Prove Netdrive can actually write there before registering it.
    probe = os.path.join(path, ".netdrive_write_test")

    try:
        with open(probe, "wb") as f:
            f.write(b"ok")

        os.remove(probe)

    except OSError as err:
        print(f"\nCan't write to that folder: {err}")
        return

    print()
    role = menu("What is this drive for?", ["Data", "Replication", "Parity"])

    if role is None:
        print("\nCancelled. Nothing was added.")
        return

    usage_text = ask("Max usage percentage (1-100)", "100").rstrip("%")

    if not (usage_text.isdecimal() and 1 <= int(usage_text) <= 100):
        print("\nMax usage must be a whole number from 1 to 100. Nothing was added.")
        return

    drive_id = drive_conf.save_drive(
        path,
        machine_id,
        for_replication=role == 1,
        for_parity=role == 2,
        max_usage=int(usage_text),
    )

    print(f"\nDrive added (id {drive_id[:8]}). New uploads will be split across it too.")


def remove_drive():
    if not require_db():
        return

    rows = all_drive_rows()

    if not rows:
        print("No drives registered.")
        return

    names = machine_names()
    labels = [f"{names.get(m, m[:8])}: {p}  ({d[:8]})" for d, m, p in rows]

    choice = menu("Which drive do you want to remove?", labels)

    if choice is None:
        return

    drive_id, _, path = rows[choice]

    with manage.get_session() as session:
        parts = (
            session.query(tables.part_record)
            .filter_by(location=drive_id)
            .count()
        )

    if parts:
        print(f"This drive holds {parts} file piece(s). Removing it would make those files unreadable,")
        print("and Netdrive can't move pieces to another drive yet. Delete those files first.")
        return

    if not confirm(f"Remove {path} from Netdrive?"):
        return

    with manage.get_session() as session:
        session.query(tables.drive_record).filter(tables.drive_record.identifier == drive_id).delete()
        session.commit()

    print("Removed. The folder itself and anything in it were left alone.")

# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------
def show_status():
    machine_id = helpers.get_local_machine_id()

    print(f"  Settings file:   {SETTINGS_PATH}")
    print(f"  Machine ID:      {machine_id}")

    connected = db_ready(force=True)

    print(
        f"  Database:        "
        f"{'connected' if connected else 'NOT connected (see Database in the main menu)'}"
    )

    if not connected:
        return

    host = get_machine_host(machine_id)

    print(
        f"  This machine:    "
        f"{host or 'NOT registered yet (see This machine in the main menu)'}"
    )

    print("\n  Checking other machines and drives...")

    others = [(i, h) for i, h in all_machines() if i != machine_id]
    reachable = sum(1 for _, h in others if ping(h) == "online")

    print(f"  Other machines:  {reachable} of {len(others)} reachable")

    drive_rows = all_drive_rows()
    checks = [check_drive(drive_id) for drive_id, _, _ in drive_rows]
    free_space = [free for online, free in checks if online]

    print(
        f"  Drives:          {len(free_space)} of {len(drive_rows)} online, "
        f"{format_size(sum(free_space))} free in total"
    )

    if not drive_rows:
        print("\n  No drives yet. Add one under Drives.")
    elif host and free_space:
        print("\n  Everything needed to run main.py on this machine is in place.")


# ---------------------------------------------------------------------------
# Menu screens
# ---------------------------------------------------------------------------
Item = tuple[str, Callable[[], None], bool]


def run(action: Callable[[], None]):
    """Run one action. A bug or a network error shouldn't kill the whole menu."""
    try:
        action()
    except Exception as err:
        logging.exception("CLI action failed")
        print(f"\nSomething went wrong: {err}")

    pause()


def menu_screen(title: str, items: list[Item], back_label: str = "Back"):
    labels = [label for label, _, _ in items] + [back_label]
    last = 0

    while True:
        header(title)

        choice = menu("What would you like to do?", labels, start=last)

        if choice is None or choice == len(items):
            return

        last = choice

        label, action, wait = items[choice]

        if wait:
            header(f"{title} > {label}")
            run(action)
        else:
            action()


def main(simple_mode:bool=False):
    if os.name == "nt":
        os.system("")

    global FALLBACK_MODE
    FALLBACK_MODE = simple_mode

    database_items: list[Item] = [
        ("Show current settings", show_database, True),
        ("Change login", change_database, True),
        ("Test connection", test_database, True),
    ]

    this_machine_items: list[Item] = [
        ("Show ID and address", show_this_machine, True),
        ("Register or update address", register_this_machine, True),
    ]

    machine_items: list[Item] = [
        ("List machines", list_machines, True),
        ("Remove a machine", remove_machine, True),
    ]

    drive_items: list[Item] = [
        ("List drives", list_drives, True),
        ("Add a drive on this machine", add_drive, True),
        ("Remove a drive", remove_drive, True),
    ]

    main_items: list[Item] = [
        ("Status overview", show_status, True),
        ("Database", lambda: menu_screen("Database", database_items), False),
        ("This machine", lambda: menu_screen("This machine", this_machine_items), False),
        ("Other machines", lambda: menu_screen("Other machines", machine_items), False),
        ("Drives", lambda: menu_screen("Drives", drive_items), False),
    ]

    try:
        menu_screen("Netdrive setup", main_items, back_label="Quit")
    except (KeyboardInterrupt, EOFError):
        pass

    print("\nBye!")


if __name__ == "__main__":
    main()