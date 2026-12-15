#!/usr/bin/python3
# SPDX-License-Identifier: MPL-2.0
"""Stands in for xdg-desktop-portal, the only caller the Background backend answers.

install.sh runs it in xdg-desktop-portal.service, with the interpreter at
/usr/libexec/xdg-desktop-portal. org.example.BgaFrontend passes NotifyBackground
(Notify) and GetAppState on and answers with the backend's reply.
"""

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

PATH = "/org/example/BgaFrontend"
XML = """<node><interface name="org.example.BgaFrontend"><method name="Notify">
<arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="u" direction="out"/><arg type="a{sv}" direction="out"/></method>
<method name="GetAppState"><arg type="a{sv}" direction="out"/></method></interface></node>"""
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)


def call(_bus, _sender, _path, _interface, method, parameters, invocation):
    request, reply = None, "(a{sv})"
    if method == "Notify":
        method, reply = "NotifyBackground", "(ua{sv})"
        request = GLib.Variant("(oss)", ("/org/freedesktop/portal/desktop/notify/background1", *parameters.unpack()))

    def done(source, result):
        try:
            invocation.return_value(source.call_finish(result))
        except GLib.Error as error:
            invocation.return_gerror(error)
    bus.call("org.freedesktop.impl.portal.desktop.luma.background", "/org/freedesktop/portal/desktop",
             "org.freedesktop.impl.portal.Background", method, request,
             GLib.VariantType.new(reply), Gio.DBusCallFlags.NONE, 10000, None, done)


bus.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], call, None, None)
Gio.bus_own_name_on_connection(bus, "org.freedesktop.portal.Desktop", Gio.BusNameOwnerFlags.NONE, None, None)
GLib.MainLoop().run()
