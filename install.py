#!/usr/bin/python3.14

import subprocess
import sys
import os

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))

# backend.py reads settings.json relative to the working directory,
# so everything below must run from the project root.
os.chdir(ROOT_DIR)

VENV_PYTHON = os.path.join(ROOT_DIR, "venv", "bin", "python")


def run(args, check=True):
    """Run a command, inheriting the terminal so prompts work."""
    result = subprocess.run(args, check=False)
    if check and result.returncode != 0:
        print(f"Command failed: {' '.join(args)}")
        sys.exit(1)
    return result


print("Netdrive node installer")
print("This installation assistant will set up this machine as a Netdrive node.")
print("A terminal with keyboard access is required for installation.")
print("A PostgreSQL database must already exist and be reachable from this machine.")

proceed = input("Proceed with install? (y/n) >>> ").lower()

if proceed != "y":
    print("Cancelling Netdrive installation.")
    sys.exit(0)

# Check the project directory and Python version.
if not os.path.exists("backend.py"):
    print("backend.py could not be found. Run this script from the project root.")
    sys.exit(1)

if not os.path.exists("requirements.txt"):
    print("requirements.txt could not be found.")
    sys.exit(1)

if sys.version_info < (3, 14):
    print("Netdrive requires Python 3.14 or newer.")
    sys.exit(1)

# Step 1: virtual environment and dependencies.
print("\nCreating Python virtual environment...")
if not os.path.exists("venv"):
    run([sys.executable, "-m", "venv", "venv"])

print("\nInstalling system build dependencies...")
run(["sudo", "dnf", "install", "-y", "python3-devel", "gcc"])

print("Installing Python requirements...")
run([VENV_PYTHON, "-m", "pip", "install", "-r", "requirements.txt"])

# Step 2: database login (prompts for user, password, host, port, name).
print("\nConfiguring the database...")
run([VENV_PYTHON, "backend.py", "--setup-db"])

# Lock down settings.json, since it holds the DB password in plain text.
if os.path.exists("settings.json"):
    os.chmod("settings.json", 0o600)

# Step 3: register this machine.
# On first run with a configured DB, backend.py prompts for this machine's
# address, registers it, and exits.
print("\nRegistering this machine...")
run([VENV_PYTHON, "backend.py"])

# Step 4: add drives (each run prompts for one folder path).
while True:
    add = input("\nAdd a drive on this machine? (y/n) >>> ").lower()
    if add != "y":
        break
    run([VENV_PYTHON, "backend.py", "--add-drive"], check=False)

print("\nNetdrive node installed!")
print("Start it from this folder with:")
print("venv/bin/python backend.py")