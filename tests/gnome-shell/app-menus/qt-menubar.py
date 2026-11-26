#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
# A Qt application with a QMenuBar. With the AppMenu Registrar owned, Qt
# exports it over com.canonical.dbusmenu (Wayland: org_kde_kwin_appmenu; X11:
# RegisterWindow) and hides it. Every activation is appended to --log; the
# menubar's visibility is logged once shown.
import argparse
import os
import sys

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import QApplication, QLabel, QMainWindow

parser = argparse.ArgumentParser()
parser.add_argument("--app-id", default="org.example.QtMenus")
parser.add_argument("--title", default="Tessera")
parser.add_argument("--log", default=os.environ.get("APPMENU_LOG", "/tmp/appmenu.log"))
parser.add_argument("--mockup", action="store_true", help="the Design Center reference's menus (conform captures)")
args = parser.parse_args()


def log(text):
    with open(args.log, "a", encoding="utf-8") as handle:
        handle.write(f"{args.app_id} {text}\n")


app = QApplication(sys.argv)
app.setDesktopFileName(args.app_id)
window = QMainWindow()
window.setWindowTitle(args.title)
window.setCentralWidget(QLabel(args.title))
bar = window.menuBar()


def mockup():
    # mockups/app-menus/menus.js: ROOTMENU and EDIT.
    for name in ("File", "Edit", "View", "Object", "Layer", "Window", "Help"):
        menu = bar.addMenu(name)
        if name != "Edit":
            menu.addAction("Placeholder")
            continue
        for entry in (("Undo Move object", "Ctrl+Z"), ("Redo", "Ctrl+Shift+Z", "off"), "-", ("Cut", "Ctrl+X"),
                      ("Copy", "Ctrl+C"), ("Paste", "Ctrl+V"), ("Paste in place", "Ctrl+Alt+V", "off"), "-",
                      ("Select all", "Ctrl+A"), ("Transform", "", "sub"), "-", ("Snap to grid", "", "check"),
                      ("Preferences…", "Ctrl+,")):
            if entry == "-":
                menu.addSeparator()
            elif entry[2:] == ("sub",):
                menu.addMenu(entry[0]).addAction("Rotate")
            else:
                action = menu.addAction(entry[0])
                if entry[1]:
                    action.setShortcut(QKeySequence(entry[1]))
                action.setEnabled(entry[2:] != ("off",))
                if entry[2:] == ("check",):
                    action.setCheckable(True)
                    action.setChecked(True)


# The window's frame margins (Qt's own title bar on Wayland, the window
# manager's frame on X11), logged when they change: whether a title bar
# shows, from the client's side.
def watch_frame():
    last = [None]

    def poll():
        handle = window.windowHandle()
        if handle is None:
            return
        m = handle.frameMargins()
        now = (m.top(), m.left(), m.right(), m.bottom())
        if now != last[0]:
            last[0] = now
            log("frame-margins %d %d %d %d" % now)
    timer = QTimer(window)
    timer.timeout.connect(poll)
    timer.start(200)


if args.mockup:
    mockup()
    window.setCentralWidget(QLabel(""))
    window.resize(640, 480)
    window.show()
    watch_frame()
    sys.exit(app.exec())
file_menu = bar.addMenu("&File")
file_menu.addAction("&Open…", QKeySequence("Ctrl+O"), lambda: log("open"))
edit = bar.addMenu("&Edit")
edit.addAction("&Undo", QKeySequence("Ctrl+Z"), lambda: log("undo"))
redo = edit.addAction("&Redo", QKeySequence("Ctrl+Shift+Z"), lambda: log("redo"))
redo.setEnabled(False)
edit.addSeparator()
snap = QAction("Snap to grid", window, checkable=True, checked=True)
snap.toggled.connect(lambda on: log(f"snap {on}"))
edit.addAction(snap)
window.resize(640, 480)
window.show()
watch_frame()
QTimer.singleShot(1500, lambda: log(f"menubar-native {bar.isNativeMenuBar()} visible {bar.isVisible()}"))
sys.exit(app.exec())
