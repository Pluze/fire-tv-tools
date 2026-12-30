#!/usr/bin/env python3
"""Bounded, identity-pinned recovery of the TCL Fire TV native AirPlay service."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

MODEL = "AFTDEC012E"
PACKAGE = "com.apple.airplay.amazon.airplay"
DAEMON = "com.amazon.airplaydaemon"
HOME = "com.amazon.tv.launcher/"
DISPLAY = "Display & Sounds"
AIRPLAY = "Apple AirPlay and HomeKit"
STATE = Path.home() / "Library/Application Support/fire-tv-tools/airplay-health.json"
MIN_BOOT = 300
MIN_IDLE = 120
MIN_BETWEEN = 300
MAX_GAP = 25 * 60
COOLDOWN = 6 * 3600


class TV:
    def __init__(self, adb, address, serial_sha):
        self.adb, self.address, self.serial_sha = adb, address, serial_sha

    def command(self, *args, timeout=15, check=True):
        return subprocess.run(
            [self.adb, "-s", self.address, *args], text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=check
        ).stdout

    def shell(self, cmd, timeout=15, check=True):
        return self.command("shell", "-T", cmd, timeout=timeout, check=check)

    def verify_identity(self):
        if self.command("get-state").strip() != "device":
            raise RuntimeError("ADB unavailable")
        if self.shell("getprop ro.product.model").strip() != MODEL:
            raise RuntimeError("Unexpected TV model")
        serial = self.shell("getprop ro.serialno").strip()
        if not serial or serial.lower() in ("unknown", "unavailable"):
            raise RuntimeError("TV identity unavailable")
        digest = hashlib.sha256((serial + "\n").encode()).hexdigest()
        if digest != self.serial_sha:
            raise RuntimeError("TV identity mismatch")

    def daemon(self):
        return bool(re.fullmatch(r"\d+(?:\s+\d+)*",
                                 self.shell("pidof " + DAEMON + " || true").strip()))

    def probe(self):
        self.verify_identity()
        enabled = "package:" + PACKAGE in self.shell("pm list packages -e --user 0").splitlines()
        booted = self.shell("getprop sys.boot_completed").strip() == "1"
        uptime = float(self.shell("cat /proc/uptime").split()[0])
        power = self.shell("dumpsys power")
        idle = re.search(r"mLastUserActivityTime=\d+ \((\d+) ms ago\)", power)
        activity = self.shell("dumpsys activity activities | grep -E 'mResumedActivity|topResumedActivity' || true")
        media = self.shell("dumpsys media_session")
        states = [int(x) for x in re.findall(r"state=PlaybackState \{state=(\d+)", media)]
        stack = re.search(r"Sessions Stack - have (\d+) sessions", media)
        media_idle = bool(stack and (int(stack[1]) == 0 or states)
                          and all(x in (0, 1, 2, 7) for x in states))
        daemon = self.daemon()
        host = self.address.rsplit(":", 1)[0]
        port = False
        if daemon:
            try:
                with socket.create_connection((host, 7000), timeout=2):
                    port = True
            except OSError:
                pass
        return {
            "enabled": enabled, "booted": booted, "uptime": uptime,
            "daemon": daemon, "airplay_tcp": port,
            "awake": "mWakefulness=Awake" in power and "Display Power: state=ON" in power,
            "home": bool(re.search(r"(?:mResumedActivity|topResumedActivity):[^\n]*" + re.escape(HOME), activity)),
            "idle_seconds": int(idle[1]) / 1000 if idle else None,
            "media_idle": media_idle,
        }

    def press(self, *keys):
        allowed = {"DOWN", "RIGHT", "CENTER", "HOME"}
        if not keys or not set(keys) <= allowed:
            raise RuntimeError("Unexpected remote key")
        self.shell("; ".join("input keyevent KEYCODE_" + ("HOME" if key == "HOME" else "DPAD_" + key) for key in keys))

    def focused(self):
        # Unique temporary file; never persist the UI or print text/credentials.
        path = "/sdcard/fire-tv-airplay-" + uuid.uuid4().hex + ".xml"
        try:
            self.shell("uiautomator dump " + path, timeout=15)
            root = ET.fromstring(self.command("exec-out", "cat", path, timeout=10))
            for node in root.iter("node"):
                if node.get("focused") == "true":
                    names = {v for child in node.iter("node") for v in (child.get("text"), child.get("content-desc")) if v}
                    return names
            return set()
        finally:
            self.shell("rm -f " + path, check=False)

    def recover(self):
        # Only use the documented Fire TV settings UI: direct launch of the
        # protected activity requires an unavailable system permission.
        self.verify_identity()
        started = False
        try:
            self.shell("am start -a android.settings.SETTINGS")
            started = True
            focus = self.focused()
            if DISPLAY not in focus:
                if "Search Your Settings" not in focus:
                    raise RuntimeError("Unexpected settings menu; recovery stopped")
                self.press("DOWN", "RIGHT", "RIGHT", "RIGHT", "RIGHT")
                if DISPLAY not in self.focused():
                    raise RuntimeError("Display & Sounds was not focused")
            self.press("CENTER")
            focus = self.focused()
            if AIRPLAY not in focus:
                if "Picture Settings" not in focus:
                    raise RuntimeError("Unexpected Display & Sounds menu")
                self.press("DOWN", "DOWN", "DOWN")
                if AIRPLAY not in self.focused():
                    raise RuntimeError("AirPlay & HomeKit was not focused")
            self.press("CENTER")
            for _ in range(8):
                if self.daemon():
                    return
                time.sleep(2)
            raise RuntimeError("AirPlay daemon did not start")
        finally:
            if started:
                self.press("HOME")  # restore launcher, never toggle or reset pairing


def safe(probe, automatic=True):
    return (probe["enabled"] and probe["booted"] and probe["uptime"] >= MIN_BOOT
            and probe["awake"] and probe["home"] and probe["media_idle"]
            and (not automatic or (probe["idle_seconds"] is not None
                                   and probe["idle_seconds"] >= MIN_IDLE)))


def evaluate(state, probe, now):
    """Accumulate only distinct consecutive observations, allow one attempt per outage."""
    out = dict(state)
    out["last_check"] = now
    if probe["daemon"]:
        out.update(misses=0, last_miss=0, attempted=False)
        return out, "healthy" if probe["airplay_tcp"] else "daemon_present_tcp_unavailable"
    if not probe["enabled"] or not probe["booted"] or probe["uptime"] < MIN_BOOT:
        out.update(misses=0, last_miss=0)
        return out, "disabled_or_starting"
    last = out.get("last_miss", 0)
    if not last or now < last or now - last > MAX_GAP:
        out.update(misses=1, last_miss=now)
    elif now - last >= MIN_BETWEEN:
        out.update(misses=out.get("misses", 0) + 1, last_miss=now)
    if out.get("misses", 0) < 2:
        return out, "await_confirmation"
    if out.get("attempted") or now - out.get("last_attempt", 0) < COOLDOWN:
        return out, "recovery_limited"
    if not safe(probe):
        return out, "defer_until_idle_home"
    out.update(attempted=True, last_attempt=now)
    return out, "recover"


def save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(state, f, sort_keys=True)
        f.write("\n")
        tmp = Path(f.name)
    tmp.replace(path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("status", "recover", "guard"))
    p.add_argument("--adb", required=True)
    p.add_argument("--address", required=True)
    p.add_argument("--serial-sha", required=True)
    p.add_argument("--state", type=Path, default=STATE)
    a = p.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*:\d+", a.address) or not re.fullmatch(r"[0-9a-f]{64}", a.serial_sha):
        p.error("Expected a TV host:port and pinned serial digest")
    tv = TV(a.adb, a.address, a.serial_sha)
    a.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(str(a.state) + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads(a.state.read_text()) if a.state.exists() else {}
        if state.get("identity") != a.serial_sha:
            state = {"identity": a.serial_sha}
        now = time.time()
        probe = tv.probe()
        if a.action == "status":
            print(json.dumps(probe, sort_keys=True))
            return
        if a.action == "guard":
            state, decision = evaluate(state, probe, now)
        elif probe["daemon"]:
            decision = "already_running"
        elif safe(probe, automatic=False):
            state.update(last_attempt=now, attempted=True)
            decision = "recover"
        else:
            decision = "defer_until_idle_home"
        if decision == "recover":
            # Persist attempt before issuing UI actions; prevent restart loops.
            state.update(last_result="attempt_started")
            save(a.state, state)
            try:
                if not safe(tv.probe(), automatic=a.action == "guard"):
                    raise RuntimeError("TV no longer at idle home; recovery cancelled")
                tv.recover()
                probe = tv.probe()
                if not probe["daemon"]:
                    raise RuntimeError("AirPlay daemon did not stay running")
                decision = "restored" if probe["airplay_tcp"] else "daemon_restored_tcp_unavailable"
            except (RuntimeError, subprocess.SubprocessError, OSError, ET.ParseError):
                decision = "recovery_failed"
        state.update(last_result=decision, last_check=time.time())
        save(a.state, state)
        print(json.dumps({"result": decision, **probe}, sort_keys=True))
        if a.action == "recover" and decision not in ("restored", "already_running"):
            raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.SubprocessError, OSError, ValueError, ET.ParseError) as e:
        # Avoid printing subprocess output, which may contain private TV data.
        raise SystemExit("AirPlay check unavailable: " + type(e).__name__)
