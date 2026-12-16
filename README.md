# Netdrive
Netdrive is a drive-sharing over wifi/ethernet service.
In other words, it lets you combine the storage space of multiple computers into one shared file system.

## Disclaimer
Netdrive is not a data protection system like RAID!<br>
Netdrive does not inspect drives for upcoming failures, does not evacuate data from failing drives, and does not warn of any disk errors.

Should a drive fail without preparation on your behalf, it will cause catastrophic data loss of all files stored with Netdrive!<br>
For now, Netdrive is only a system for maximising storage and keeping storage convenient! 

Data protection features are planned, but are not implemented yet. <br>
For now, You are responsible for your own hardware!

# How do I use it?
If you already know of a netdrive cluster thats been configured, then you simply need to contact the individual running it and ask for the connection details so you can connect to it with an FTP Client, or your file browser's network-attached storage.

## How it works
Every machine running Netdrive is a "node". Each node has one or more drives, or rather folders on its own disks that are registered with the system. A PostgreSQL database, shared by all nodes, keeps track of which machines exist, which drives they own, and where every piece of every file lives.

When a file is uploaded, Netdrive splits it into equal-sized chunks and spreads those chunks across the drives that currently have room. When the file is read back, the chunks are fetched from wherever they ended up and stitched together in the right order. Chunks on another machine are fetched over HTTP from that machine's node.

There is no replication. Each chunk exists in exactly one place. That's the trade-off: you get all the space, and none of the safety net. (As said, we're not a RAID array.)

# Automatic Installation
To run the automatic installation assistant, you'll need the following beforehand:

1. Python3.14 installed on the target machine (Where you plan to install it)
2. A Running Postgres SQL Database
3. The target machine should run Linux, specifically an Ubuntu-based or Fedora-based operating system. Windows and Mac may work, but are untested.
4. An internet connection

To now run the installer once you've confirmed you have all of the above, do the following steps:

1. Copy this repository to a folder on the target machine
2. run this command:
```
cd ~/folder_you_downloaded_netdrive_to
python3.14 install.py
```
3. Answer the questions given by the installer

# Manual Installation
To begin manual installation, see the file "installation.md"

## Run Options
There's a couple run options that backend.py has.
To add a run option, you use this format:
```
python backend.py --run-option-here
```
Replace "--run-option-here" with one of the below options.

- --cli<br>
Provides a Command-line interface for terminal interaction and configuration of the program
- --cli-simple<br>
Same as --cli, but this one makes sure the CLI is much more widely compatible.
- --add-drive<br>
A shortcut from the CLI for adding a drive that netdrive can use.
- **--setup-db**<br>
**An essential command** for setting up the program and hooking together multiple netdrive instances. Lets you provide details for connecting to a database.