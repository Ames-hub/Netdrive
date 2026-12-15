# Netdrive
Netdrive is a drive-sharing over wifi/ethernet service.
In other words, it lets you combine the storage space of multiple computers into one shared file system.

## Disclaimer
Netdrive is not a data protection system like RAID!<br>
Netdrive does not inspect drives for upcoming failures, does not evacuate data from failing drives, and does not warn of any disk errors.

Should a drive fail without preparation on your behalf, it will cause catastrophic data loss of all files stored with Netdrive!<br>

Netdrive is only a system for maximising storage and keeping storage convenient! 

You are responsible for your own hardware!

## How it works
Every machine running Netdrive is a "node". Each node has one or more drives, or rather folders on its own disks that are registered with the system. A PostgreSQL database, shared by all nodes, keeps track of which machines exist, which drives they own, and where every piece of every file lives.

When a file is uploaded, Netdrive splits it into equal-sized chunks and spreads those chunks across the drives that currently have room. When the file is read back, the chunks are fetched from wherever they ended up and stitched together in the right order. Chunks on another machine are fetched over HTTP from that machine's node.

There is no replication. Each chunk exists in exactly one place. That's the trade-off: you get all the space, and none of the safety net. (As said, we're not a RAID array.)

## Setting up a drive
1. Install Netdrive on one or more devices by copying the project files to both devices, and running `backend.py` as a python file after installing requirements.txt.
2. Run `backend.py --cli` (or `backend.py --cli-simple`, whichever works best)
3. Use the CLI To register your device (simply start the CLI)
4. Use the CLI to add a drive *(drives -> add a drive on this machine)*
5. Done!