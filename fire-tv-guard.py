#!/usr/bin/env python3
"""Install, inspect or remove a per-user macOS Fire TV maintenance job."""

import argparse
import hashlib
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time


LABEL = "local.fire-tv-tools.guard"
DOMAIN = f"gui/{os.getuid()}"
SERVICE = f"{DOMAIN}/{LABEL}"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
SUPPORT = Path.home() / "Library" / "Application Support" / "fire-tv-tools"
SCRIPT = Path(__file__).with_name("fire-tv-tcl55f35.sh")
INSTALLED = SUPPORT / SCRIPT.name
HEALTH = Path(__file__).with_name("airplay-health.py")
INSTALLED_HEALTH = SUPPORT / HEALTH.name


def launchctl(*args, check=True):
    return subprocess.run(
        ["/bin/launchctl", *args], check=check, text=True, capture_output=True
    )


def refresh_installed(backup=False):
    SUPPORT.mkdir(parents=True, exist_ok=True, mode=0o700)
    if backup:
        previous = SUPPORT / "backups" / time.strftime("%Y%m%d-%H%M%S")
        previous.mkdir(parents=True, mode=0o700, exist_ok=False)
        for path in (INSTALLED_HEALTH, INSTALLED):
            if path.is_file():
                shutil.copy2(path, previous / path.name)
    # Helper first, entrypoint last, so an existing launch never depends on an
    # absent helper. The loaded LaunchAgent and its device fingerprint remain.
    for source, destination in ((HEALTH, INSTALLED_HEALTH), (SCRIPT, INSTALLED)):
        with tempfile.NamedTemporaryFile(dir=SUPPORT, delete=False) as temporary:
            temporary.write(source.read_bytes())
        Path(temporary.name).replace(destination)


def update():
    if not PLIST.exists() or launchctl("print", SERVICE, check=False).returncode:
        sys.exit("Guard is not loaded; use install instead.")
    with PLIST.open("rb") as stream:
        job = plistlib.load(stream)
    args = job.get("ProgramArguments", [])
    if (job.get("Label") != LABEL or len(args) != 4
            or args[:3] != ["/bin/bash", str(INSTALLED), "guard"]
            or not re.fullmatch(r"[0-9a-f]{64}", job.get("EnvironmentVariables", {}).get("FIRE_TV_SERIAL_SHA256", ""))):
        sys.exit("Unexpected guard registration; refusing to replace it.")
    refresh_installed(backup=True)
    print("Updated installed scripts. Existing device binding, schedule and TV settings preserved.")


def install(address):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*(:[0-9]+)?", address):
        sys.exit("Provide the TV hostname or IP, optionally followed by a port.")
    if ":" not in address:
        address += ":5555"
    adb = shutil.which(os.environ.get("ADB", "adb"))
    if not adb:
        sys.exit("Install adb or set ADB to its executable path.")
    adb = os.path.abspath(adb)
    if PLIST.exists() or launchctl("print", SERVICE, check=False).returncode == 0:
        sys.exit("Guard already installed. Run remove before reinstalling.")

    # Verify the model and ADB authorization before storing a device binding.
    subprocess.run([str(SCRIPT), "status", address], check=True, timeout=55)
    serial = subprocess.check_output(
        [adb, "-s", address, "shell", "-T", "getprop", "ro.serialno"], timeout=10
    ).strip()
    if not serial or serial.lower() in (b"unknown", b"unavailable"):
        sys.exit("Could not identify this TV.")
    fingerprint = hashlib.sha256(serial + b"\n").hexdigest()
    job = {
        "Label": LABEL,
        "ProgramArguments": ["/bin/bash", str(INSTALLED), "guard", address],
        "EnvironmentVariables": {"ADB": adb, "FIRE_TV_SERIAL_SHA256": fingerprint, "FIRE_TV_PYTHON": sys.executable},
        "RunAtLoad": True,
        "StartInterval": 900,
        "ProcessType": "Background",
    }
    SUPPORT.mkdir(parents=True, exist_ok=True, mode=0o700)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    refresh_installed()
    try:
        with PLIST.open("xb") as stream:
            plistlib.dump(job, stream)
        launchctl("bootstrap", DOMAIN, str(PLIST))
    except Exception:
        PLIST.unlink(missing_ok=True)
        raise
    print("Installed. Checks run at login and every 15 minutes.")


def remove():
    if launchctl("print", SERVICE, check=False).returncode == 0:
        launchctl("bootout", SERVICE)
    PLIST.unlink(missing_ok=True)
    INSTALLED.unlink(missing_ok=True)
    INSTALLED_HEALTH.unlink(missing_ok=True)
    print("Removed the guard. TV app settings are preserved.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("install").add_argument("address", metavar="TV_HOST[:PORT]")
    commands.add_parser("status")
    commands.add_parser("remove")
    commands.add_parser("update")
    commands.add_parser("airplay-status")
    commands.add_parser("recover-airplay")
    args = parser.parse_args()
    if args.action == "install":
        install(args.address)
    elif args.action == "remove":
        remove()
    elif args.action == "update":
        update()
    elif args.action in ("airplay-status", "recover-airplay"):
        if not PLIST.exists():
            sys.exit("Install the guard to bind the TV before AirPlay checks.")
        with PLIST.open("rb") as stream:
            job = plistlib.load(stream)
        environment = job["EnvironmentVariables"]
        address = job["ProgramArguments"][-1]
        subprocess.run([sys.executable, str(HEALTH),
                        "status" if args.action == "airplay-status" else "recover",
                        "--adb", environment["ADB"], "--address", address,
                        "--serial-sha", environment["FIRE_TV_SERIAL_SHA256"]],
                       check=True, timeout=120)
    else:
        job = launchctl("print", SERVICE, check=False)
        if job.returncode:
            sys.exit("Guard is not loaded.")
        print("Guard loaded. Check interval: 15 minutes.")
        for line in job.stdout.splitlines():
            if line.startswith(("\tstate =", "\truns =", "\tlast exit code =")):
                print(line.strip())


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.stderr or f"{error.cmd[0]} failed (exit {error.returncode}).")
