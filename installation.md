# Netdrive Installation Guide

This guide walks you through installing and configuring Netdrive from scratch.

## 1. Prerequisites

### 1.1 Python

Netdrive requires **Python 3.14 or newer**

### 1.2 PostgreSQL

Netdrive uses PostgreSQL as its metadata database. You need a running PostgreSQL server reachable from every machine that will be part of the cluster of netdrive machines.

- **PostgreSQL 18** is recommended, but basically any modern version should work.
- You need a database (schema) name, a username, a password, a hostname, and a port.
- The user must have permission to create tables in that database.

If you don't already have PostgreSQL, install it via your OS package manager (e.g. `apt install postgresql` on Debian/Ubuntu) or run it in Docker.

Create a database and user (example):

```sql
CREATE USER netdrive WITH PASSWORD 'choose-a-strong-password';
CREATE DATABASE netdrive OWNER netdrive;
```

### 1.3 Network

- Each machine must be reachable by the others over TCP on the app port (default **8099**).
- The FTP server listens on TCP **2121** (control) and passive ports **30000–30099** (data). Open these if you plan to use FTP.

---

## 2. Get the Code

Place the project in a directory on each machine that will run a Netdrive node. The layout expected by the imports is:

```
netdrive/
├── backend.py
├── settings.json  # created automatically on first run
└── library/
    ├── __init__.py
    ├── cli.py
    ├── drives.py
    ├── files.py
    ├── filesystem.py
    ├── helpers.py
    ├── instances.py
    └── database/
        ├── __init__.py
        ├── manage.py
        └── tables.py
```

> **Important:** The files in this project import each other as `library.xxx` (e.g. `from library.database.manage import get_session`). Make sure `backend.py` and the `library/` package live in the same root folder, and that the folder containing `library/` is the one you run `backend.py` from.

## 3. Install Python Dependencies

Netdrive has some dependencies, to install them, run these commands:

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

These commands should be ran in the root directory of the project.

---

## 4. First Run

On the very first run, `backend.py` creates `settings.json` in the current working directory and writes the absolute path of the project root into it under the key `working_dir`:

Because `library.helpers` reads `settings.json` **relative to the current working directory** at import time (`open('settings.json', 'r')`), you must run `backend.py` from the project root directory:

```bash
cd /path/to/netdrive
python3 backend.py --setup-db
```

Running from any other directory will create a second, empty `settings.json` there and the library will fail to find `working_dir`.

---

## 5. Configure the Database

Netdrive stores its database credentials inside `settings.json` under the `"database"` key. Use the built-in setup flag:

```bash
python3 backend.py --setup-db
```

You will be prompted for:

```
DB Username >>> netdrive
DB Password >>> <your password>
DB Hostname (without port) >>> 192.168.1.10
DB Port >>> 5432
DB Name/Schema >>> netdrive
```

On success it prints `Successfully saved DB details.` and exits with code 0.

The resulting `settings.json` will look like:

```json
{
    "working_dir": "/path/to/netdrive",
    "database": {
        "user": "netdrive",
        "password": "choose-a-strong-password",
        "host": "192.168.1.10",
        "port": 5432,
        "dbname": "netdrive"
    }
}
```

> **Security note:** The password is stored in plain text in `settings.json`. Restrict file permissions (`chmod 600 settings.json`) and do not commit this file to version control.

### 5.1 Alternative: configure via the CLI

If you prefer, you can start the interactive CLI and use **Database -> Change login**:

```bash
python3 backend.py --cli
```

The CLI's asks for the same fields and then tests the connection and creates the data.

---

## 6. Register This Machine

Every machine that participates in the cluster must register itself with a **machine ID** and a **host address** that other machines can use to reach it.

### 6.1 What happens automatically

`helpers.get_local_machine_id()` generates a UUID on first call and persists it in `settings.json` under `"machine_id"`. You don't need to create it manually.

### 6.2 First-run registration prompt

If the machine is not yet registered and the database is configured, `backend.py` will prompt you on startup:

```
Address other machines use to reach this one [http://192.168.1.50:8099] >>> 
```

Press Enter to accept the guessed LAN address, or type the correct one. It must include the scheme and port (e.g. `http://192.168.1.50:8099`). On success it prints `Successfully registered this machine.` and exits; run `backend.py` again to start the server.

### 6.3 Registering via the CLI (recommended)

You can also register from the interactive menu, which validates the scheme and lets you update the address later:

```bash
python3 backend.py --cli
```

Then choose **This machine -> Register or update address**.

> **Why register before adding drives?** The `add_drive()` CLI action refuses to add a drive if `get_machine_host(machine_id)` is `None`, other machines need to know where to find this machine's drives.

---

## 7. Add Drives

A **drive** is a folder on a specific machine where Netdrive stores file chunks. Each drive is recorded in the `drive_records` table with a UUID, the owning machine ID, and the directory path.

### 7 Method 1 Via the CLI (recommended)

```bash
python3 backend.py --cli
```

Choose **Drives -> Add a drive on this machine**. The CLI will:

1. Show the current working directory.
2. Ask for a folder path (supports `~` expansion; converted to an absolute path).
3. Refuse duplicates (same machine + same path).
4. Offer to create the folder if it doesn't exist.
5. Write a probe file (`.netdrive_write_test`) to confirm the folder is writable.
6. Call `drives.save_drive(path, machine_id)` and print the new drive's short ID.

### 7 Method 2 Via the flag

```bash
python3 backend.py --add-drive
```

This prompts for a full filesystem path, verifies it exists (it will **not** create it for you here), and saves the drive. On success it exits 0.

### 7.3 What a drive looks like in the database

```
drive_records
  identifier  = <drive uuid>
  machine_id  = <this machine's uuid>
  directory   = /absolute/path/to/folder
```

The folder itself is left untouched when a drive is removed via the CLI, only the database row is deleted.

### 7.4 Adding drives on other machines

Drives are always added **locally** on the machine that owns the folder. To add a drive on machine B, run the CLI (or `--add-drive`) on machine B. The database is shared, so all machines see all drives.

---

## 8. Start the Node

With the database configured, the machine registered, and at least one drive added, start the node:

```bash
cd /path/to/netdrive
python3.14 backend.py
```

You should see:

```
Netdrive is running; do note that netdrive is not a RAID array. There is no data protection.
```

The process starts:

- **FastAPI/uvicorn** on `0.0.0.0:8099` (HTTP API for chunk storage, file upload/download, and node-to-node calls).
- **The FTP server** in a daemon thread on `0.0.0.0:2121` (virtual filesystem view).

### 8.1 Health check

From any machine:

```bash
curl http://<this-machine>:8099/online
# => Netdrive
```

The CLI's **Status overview** and **Other machines -> List machines** use this endpoint to check reachability.

---

## 9. Verify the Cluster

Run the CLI on any machine that has database access:

```bash
python3 backend.py --cli
```

- **Status overview** checks the database, whether this machine is registered, how many other machines are reachable, and how many drives are online with total free space.
- **Drives -> List drives** pings each drive (locally via `shutil.disk_usage`, remotely via `GET /chunk-usage/{drive_id}`) and reports online/offline status and free space.
- **Other machines -> List machines** pings each registered machine's `/online` endpoint.

A healthy single-node setup reports something like:

```
Database:        connected
This machine:    http://192.168.1.50:8099
Other machines:  0 of 0 reachable
Drives:          1 of 1 online, 120.3 GB free in total

Everything needed to run main.py on this machine is in place.
```

---

## 10. Using Netdrive

Once at least one node is running with at least one drive:

### 10.1 HTTP API (default port 8099)

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/online` | Health check, returns `Netdrive` |
| `POST` | `/receive-file/{file_id}/{filename}` | Upload a whole file (body = raw bytes). The node splits it across all online drives. |
| `GET` | `/give-me-file/{file_id}` | Reassemble and download a file. |
| `DELETE` | `/delete-file/{file_id}` | Delete all chunks and the file record. |
| `POST` | `/chunk/{drive_id}/{file_id}` | Node-to-node: write one chunk to a local drive. |
| `GET` | `/chunk/{drive_id}/{file_id}` | Node-to-node: read one chunk. |
| `DELETE` | `/chunk/{drive_id}/{file_id}` | Node-to-node: delete one chunk. |
| `GET` | `/chunk-usage/{drive_id}` | Node-to-node: report `{total, used, free}` for a local drive. |

Upload example:

```bash
curl -X POST \
  --data-binary @myfile.bin \
  http://192.168.1.50:8099/receive-file/$(uuidgen)/myfile.bin
```

> **Note:** `store_file()` sets `size_bytes` on the `file_record` row, but the HTTP upload handler does **not** set a `directory`, so uploaded files default to `/` in the virtual filesystem. The FTP layer is where directory structure is managed.

### 10.2 FTP (default port 2121)

Connect with any FTP client:

- **Host:** the node's address
- **Port:** `2121`
- **Username:** `netdrive`
- **Password:** `netdrive`

The FTP server exposes a **virtual filesystem** backed by the database. Files uploaded via FTP are buffered in memory (up to 512 MB per file, `MAX_UPLOAD_BYTES`) and committed through `save_file()` only after a complete transfer. Directories are tracked in memory (`NetdriveFilesystem.directories`) until persistence is added.

> **Warning:** The FTP credentials are hardcoded and shared by all users. Do not expose port 2121 to untrusted networks.

### 10.3 CLI modes

| Command | Purpose |
|---|---|
| `python3 backend.py --cli` | Full arrow-key menu (falls back to numbered menus if the terminal doesn't support raw keys). |
| `python3 backend.py --cli-simple` | Force numbered-menu fallback mode. |
| `python3 backend.py --setup-db` | Save database credentials. |
| `python3 backend.py --add-drive` | Register a local drive folder. |

---

## 11. Multi-Machine Setup (Summary)

Repeat on **every** machine that will hold drives:

1. Install Python deps and place the code (Section 2–3).
2. Point it at the **same** PostgreSQL database: `python3 backend.py --setup-db`.
3. Register the machine with an address other machines can reach: `python3 backend.py --cli` -> **This machine -> Register or update address** (or accept the first-run prompt).
4. Add at least one local drive: `python3 backend.py --cli` -> **Drives -> Add a drive on this machine**.
5. Start the node: `python3 backend.py`.
6. Confirm from another machine: **Other machines -> List machines** and **Drives -> List drives** should show it online.

Files uploaded to any node are split across **all online drives in the cluster** (local and remote) by `instances.array.write_file()`. Chunks are addressed by `file_id` on each drive, and `part_records` stores the sequence and drive UUID for reassembly.

---

## 12. Troubleshooting

| Symptom | Cause / Fix |
|---|---|
| `Must have set up the database with 'backend.py --setup-db' to begin registering this device` | No `database` key in `settings.json`. Run `--setup-db` or configure via CLI. |
| `No DB Details to connect with! Run 'backend.py --setup-db' to fix this!` | `manage.initialize()` was called with no saved login. Configure the database first. |
| `FileNotFoundError: 'settings.json'` from `helpers.py` at import time | You ran `backend.py` (or imported the library) from a directory other than the project root, so a different `settings.json` is being read. `cd` to the project root first. |
| `The database isn't reachable yet.` in the CLI | Wrong host/port/credentials, PostgreSQL not running, or firewall blocking. Use **Database -> Test connection**. |
| `That drive is not on this machine.` (HTTP 400) | A chunk request hit the wrong node, the `drive_id` belongs to another machine. Check `machine_id` in `drive_records` and that the requesting node used the owner's host. |
| `Chunk not found.` (HTTP 404) on download | The drive holding that part is offline or the chunk was deleted. Check **Drives -> List drives**. (There is no parity/replication, see the warning below.) |
| `Failed to save file.` (HTTP 400) on upload | `array.write_file()` failed, often no drives have enough free space for the computed chunk size (`file_size / number_of_accepting_drives`). Add drives or free space. |
| `There are no accepting drives for a file write!` (logged) | Every drive is offline or below the required chunk size. |
| FTP uploads fail with `File too large` | Exceeds `MAX_UPLOAD_BYTES` (512 MB) in `filesystem.py`. |
| CLI arrow keys don't work | Terminal isn't a TTY or doesn't support termios. Use `--cli-simple` for numbered menus. |
| `You cannot call this file directly` | `cli.py` must be run via `python3 backend.py --cli`, not directly. |

### 12.1 Data protection warning

As the startup message says: **Netdrive is not a RAID array. There is no data protection.** Files are split across drives with no replication or parity. If a drive (or machine) goes offline, every file with a chunk on it becomes unreadable until that drive returns. `array.read_file()` returns `None` if any part can't be read. Back up important data independently.

---

## 13. Uninstall / Reset

- **Remove a drive:** CLI -> **Drives -> Remove a drive**. Refuses if the drive still holds part records; delete those files first. The folder and its contents are left on disk.
- **Remove a machine:** CLI -> **Other machines -> Remove a machine**. Refuses if the machine still has drives registered.
- **Reset everything:** stop the node, drop the PostgreSQL tables (or the database), and delete `settings.json` and the `logs/` directory. All chunk files on drive folders are left behind and must be cleaned up manually.

## 14. Quick Reference

```bash
# 1. Create venv
python3.14 -m venv venv

# 2. Activate Venv
source venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. From the project root, save DB credentials
python3 backend.py --setup-db

# 5. Register this machine and add a drive (interactive)
python3 backend.py --cli
#    -> This machine -> Register or update address
#    -> Drives -> Add a drive on this machine

# 6. Start the node (HTTP :8099, FTP :2121)
python3 backend.py

# 7. Health check
curl http://<host>:8099/online
```