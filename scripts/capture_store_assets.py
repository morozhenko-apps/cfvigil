#!/usr/bin/env python3
"""Capture actual CFVigil Linux windows using fictional deployment history."""

import argparse
import ctypes
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib
from PIL import ImageGrab


WATCHER = "org.kde.StatusNotifierWatcher"
ITEM = "org.kde.StatusNotifierItem"
APP_ID = "com.morozhenko.cfvigil"


class StatusNotifierWatcher(dbus.service.Object):
    """Provide the normal Linux tray activation seam on a private session bus."""

    def __init__(self, bus):
        self.items = []
        self.name = dbus.service.BusName(WATCHER, bus, do_not_queue=True)
        super().__init__(self.name, "/StatusNotifierWatcher")

    @dbus.service.method(WATCHER, in_signature="s", sender_keyword="sender")
    def RegisterStatusNotifierItem(self, service, sender=None):
        target = (sender, service) if service.startswith("/") else (service, "/StatusNotifierItem")
        self.items.append(target)

    @dbus.service.method(WATCHER, in_signature="s")
    def RegisterStatusNotifierHost(self, _service):
        pass

    @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="ss", out_signature="v")
    def Get(self, interface, name):
        return self.GetAll(interface)[name]

    @dbus.service.method("org.freedesktop.DBus.Properties", in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        if interface != WATCHER:
            raise dbus.exceptions.DBusException("Unrecognized interface")
        return {
            "IsStatusNotifierHostRegistered": dbus.Boolean(True),
            "ProtocolVersion": dbus.Int32(0),
            "RegisteredStatusNotifierItems": dbus.Array(
                [str(service) + str(path) for service, path in self.items], signature="s"
            ),
        }

def await_state(condition, failure, process):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + 16
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if process.poll() is not None:
            raise RuntimeError(f"CFVigil exited with {process.returncode}")
        value = condition()
        if value:
            return value
        time.sleep(0.10)
    raise RuntimeError(failure)


def mapped_window(title):
    result = subprocess.run(["xwininfo", "-name", title], capture_output=True, text=True, check=False)
    if result.returncode or "Map State: IsViewable" not in result.stdout:
        return None
    values = {}
    for key in ("Absolute upper-left X", "Absolute upper-left Y", "Width", "Height"):
        values[key] = int(re.search(rf"{key}:\s*(-?\d+)", result.stdout)[1])
    return values["Absolute upper-left X"], values["Absolute upper-left Y"], values["Width"], values["Height"]


def capture_window(rect):
    x, y, width, height = rect
    return ImageGrab.grab(bbox=(x, y, x + width, y + height))


def focus_window(title, *, position=None, size=None):
    result = subprocess.run(["xwininfo", "-name", title], capture_output=True, text=True, check=True)
    window = int(re.search(r"Window id: (0x[0-9a-f]+)", result.stdout)[1], 16)
    xlib = ctypes.CDLL("libX11.so.6")
    xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    xlib.XOpenDisplay.restype = ctypes.c_void_p
    xlib.XMoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int]
    xlib.XResizeWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_uint]
    xlib.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = xlib.XOpenDisplay(None)
    if not display:
        raise RuntimeError("Cannot access the isolated X11 display")
    try:
        if position:
            xlib.XMoveWindow(display, window, *position)
        if size:
            xlib.XResizeWindow(display, window, *size)
        xlib.XSetInputFocus(display, window, 1, 0)
    finally:
        xlib.XCloseDisplay(display)


def ocr_image(image):
    buffer = BytesIO()
    image.resize((image.width * 2, image.height * 2)).save(buffer, format="PNG")
    return subprocess.check_output(
        ["tesseract", "stdin", "stdout", "--psm", "11"],
        input=buffer.getvalue(), stderr=subprocess.DEVNULL, timeout=5,
    ).decode(errors="replace").lower()



ACCOUNT = "0" * 32
ROSTER = [
    ("worker", "atlas-api"),
    ("pages", "harbor-docs"),
    ("worker", "northstar-jobs"),
    ("pages", "spruce-studio"),
]
TIMELINE = [
    (0, "harbor-docs", "update", "Latest Cloudflare deployment succeeded"),
    (1, "atlas-api", "incident", "Latest Cloudflare build/deployment failed"),
    (1, "atlas-api", "update", "New Cloudflare build/deployment started"),
    (2, "northstar-jobs", "recovery", "Workers runtime error spike cleared"),
    (2, "northstar-jobs", "incident", "Workers runtime error spike detected"),
    (3, "spruce-studio", "update", "Latest Cloudflare deployment succeeded"),
]


def seed(home):
    config = home / "config" / APP_ID
    config.mkdir(parents=True)
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    resources = []
    for kind, name in ROSTER:
        route = f"workers/services/view/{name}/production" if kind == "worker" else f"pages/view/{name}"
        resources.append({
            "key": f"{kind}:{name}", "name": name, "kind": kind, "status": "unknown",
            "changed_at": "", "attempt_id": "", "detail": "",
            "url": f"https://dash.cloudflare.com/{ACCOUNT}/{route}",
        })
    names = {row["name"]: row for row in resources}
    events = []
    for i, (day, name, category, message) in enumerate(TIMELINE):
        resource = names[name]
        at = (now - timedelta(days=day, hours=2, minutes=i * 38)).isoformat()
        if not resource["changed_at"]:
            resource["changed_at"] = at
        events.append({
            "id": f"capture-{i + 1}", "key": resource["key"], "name": name,
            "category": category, "message": message, "url": resource["url"],
            "at": at,
        })
    files = {
        "settings.json": {"account_id": ACCOUNT, "refresh_seconds": 180},
        "resource-catalog.json": {"account_id": ACCOUNT, "resources": resources},
        "events.json": events,
    }
    for name, value in files.items():
        (config / name).write_text(json.dumps(value), encoding="utf-8")


def process_environment(home):
    runtime = home / "runtime"
    runtime.mkdir(mode=0o700)
    env = {key: os.environ[key] for key in ("PATH", "DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")}
    env.update({
        "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_CACHE_HOME": str(home / "cache"), "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"), "XDG_RUNTIME_DIR": str(runtime),
        "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={runtime / 'no-system-bus'}",
        "XDG_SESSION_TYPE": "x11", "GDK_BACKEND": "x11", "GTK_THEME": "Adwaita",
        "LC_ALL": "C.UTF-8", "TZ": "UTC", "XDG_CURRENT_DESKTOP": "KDE",
        "WEBKIT_DISABLE_DMABUF_RENDERER": "1", "WEBKIT_DISABLE_COMPOSITING_MODE": "1",
        "NO_AT_BRIDGE": "1", "GTK_USE_PORTAL": "0",
    })
    return env


def show_history(bus, service, tray):
    path = tray.Get(ITEM, "Menu", dbus_interface="org.freedesktop.DBus.Properties")
    menu = bus.get_object(service, path, introspect=False)
    interface = "com.canonical.dbusmenu"
    _, layout = menu.GetLayout(
        dbus.Int32(0), dbus.Int32(1), dbus.Array(["label"], signature="s"),
        dbus_interface=interface,
    )
    for item in layout[2]:
        if item[1].get("label") == "Event History":
            menu.Event(item[0], "clicked", dbus.Int32(0, variant_level=1), dbus.UInt32(0),
                       dbus_interface=interface)
            return
    raise RuntimeError("The tray did not offer Event History")


def click(ui, rect, x, y):
    ui.click(rect[0] + x, rect[1] + y)
    ui.moveTo(rect[0] - 25, max(10, rect[1] - 25))


def await_image(process, title, *, required=(), absent=(), height=1):
    def match():
        rect = mapped_window(title)
        if not rect or min(rect[:2]) < 0 or rect[3] < height:
            return None
        image = capture_window(rect)
        content = ocr_image(image)
        if all(word in content for word in required) and not any(word in content for word in absent):
            return rect, image
        return None

    return await_state(match, f"{title} did not render the expected text {required!r}", process)


def save(output, image, name):
    with (output / f"{name}.png").open("xb") as file:
        image.save(file, format="PNG")
    print(name, flush=True)


def capture(binary, output):
    import pyautogui as ui

    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    watcher = StatusNotifierWatcher(bus)
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="cfvigil-capture-") as directory:
        home = Path(directory)
        seed(home)
        with subprocess.Popen([str(binary)], env=process_environment(home)) as process:
            try:
                service, path = await_state(
                    lambda: watcher.items[0] if watcher.items else None,
                    "No tray item registered", process,
                )
                tray = bus.get_object(service, path, introspect=False)
                tray.get_dbus_method("Activate", ITEM)(dbus.Int32(800), dbus.Int32(900))
                await_state(lambda: mapped_window("CFVigil"), "No native card mapped", process)
                focus_window("CFVigil", position=(590, 445))
                card, _ = await_image(process, "CFVigil", required=("successful", "resources"))
                click(ui, card, 280, card[3] - 45)
                catalog, image = await_image(
                    process, "CFVigil", required=("atlas-api", "harbor-docs", "northstar-jobs")
                )
                save(output, image, "02-resource-roster")
                focus_window("CFVigil")
                ui.click(catalog[0] + 124, catalog[1] + catalog[3] - 110)
                ui.write("harbor", interval=0.07)
                _, image = await_image(
                    process, "CFVigil", required=("harbor-docs", "harbor"), absent=("atlas-api", "northstar-jobs")
                )
                save(output, image, "04-resource-search")
                tray.get_dbus_method("Activate", ITEM)(dbus.Int32(800), dbus.Int32(900))
                show_history(bus, service, tray)
                await_state(lambda: mapped_window("Event History"), "No native history window mapped", process)
                focus_window("Event History", position=(448, 182), size=(650, 575))
                history, image = await_image(
                    process, "Event History", required=("harbor-docs", "atlas-api", "spruce-studio"), height=575
                )
                save(output, image, "01-deployment-history")
                ui.click(history[0] + 510, history[1] + 109)
                ui.press("home")
                ui.press("down")
                ui.press("enter")
                _, image = await_image(
                    process, "Event History",
                    required=("atlas-api", "build/deployment failed", "northstar-jobs", "spike detected"),
                    absent=("harbor-docs", "spike cleared"),
                )
                save(output, image, "03-incident-filter")
            except RuntimeError:
                ImageGrab.grab().save(output / "capture-failure.png")
                raise
            finally:
                process.terminate()
                process.wait(timeout=8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    capture(args.binary.resolve(strict=True), args.output.resolve())


if __name__ == "__main__":
    main()
