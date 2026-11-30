"""Delegate a public HTTP(S) link to the desktop, not the isolated HOME."""

import secrets
import sys
from urllib.parse import urlsplit


def open_uri(uri):
    from gi.repository import Gio, GLib

    url = urlsplit(uri)
    if len(uri) > 8192 or url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
        return "unavailable"
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    portal, desktop = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop"
    interface = "org.freedesktop.portal.Request"
    loop = GLib.MainLoop()
    result = "unavailable"
    token = "arkscope_" + secrets.token_hex(16)
    handle = desktop + "/request/" + bus.get_unique_name()[1:].replace(".", "_") + "/" + token

    def response(_bus, _sender, path, _interface, _signal, params):
        nonlocal result
        if path == handle:
            result = {0:"opened", 1:"cancelled"}.get(params.unpack()[0], "unavailable")
            loop.quit()

    # Subscribe before OpenURI: a desktop that already knows the default
    # handler can signal success as soon as it returns the request handle.
    sub = bus.signal_subscribe(portal, interface, "Response", None, None, Gio.DBusSignalFlags.NONE, response)
    try:
        reply = bus.call_sync(portal, desktop, "org.freedesktop.portal.OpenURI", "OpenURI",
            GLib.Variant("(ssa{sv})", ("", uri, {"handle_token": GLib.Variant("s", token)})),
            GLib.VariantType.new("(o)"), Gio.DBusCallFlags.NONE, 5000, None)
        handle, = reply.unpack()
        def timeout():
            loop.quit()
            return False
        GLib.timeout_add_seconds(55, timeout)
        loop.run()
        return result
    finally:
        bus.signal_unsubscribe(sub)


if __name__ == "__main__":
    try:
        print(open_uri(sys.stdin.read(8193)))
    except Exception:
        print("unavailable")
