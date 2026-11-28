#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The Luma task list: set up beside the Luma calendar, Personal's tasks moved into it.

No Evolution Data Server and no network: the calendar service and the CalDAV
server are in-memory fakes, and the clock is fake.
"""
import sys
import tempfile
import types
from pathlib import Path
from xml.sax.saxutils import escape

import prairie_apps
from prairie_apps import connect_calendar, connect_services, connect_tasks

SCOPE = "https://hub.example|1834aa7c-6ea0-437e-ba62-146b761ca162"
KEY = f"{SCOPE}|tasks"
LUMA = "luma-connect-1834aa7c6ea0-tasks"
HOME = "https://hub.example/dav/u1/"
URL = HOME + "luma-tasks/"


def todo(uid: str, summary: str = "Buy milk") -> str:
    return f"BEGIN:VTODO\r\nUID:{uid}\r\nSUMMARY:{summary}\r\nSTATUS:NEEDS-ACTION\r\nEND:VTODO\r\n"


def wrap(*parts: str) -> str:
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + "".join(parts) + "END:VCALENDAR\r\n"


class World:
    def __init__(self, personal, server=None, uploads=True, lists=("system-task-list",), default="system-task-list"):
        self.personal = dict(personal)                 # uid -> VTODO text
        self.luma = {}                                 # the device's copy of the Luma list
        self.server = server                           # None: no collection yet; else href -> text
        self.uploads = uploads
        self.lists = list(lists)
        self.default = default
        self.created = []
        self.requests = []
        self.removed = []
        self.now = 0.0

    def backend(self):
        world = self
        module = types.ModuleType("prairie_apps.calendar_backend")
        module.CalendarUnavailable = type("CalendarUnavailable", (RuntimeError,), {})
        module.task_lists = lambda: (tuple(world.lists), world.default)

        def create_calendar(name, **kwargs):
            assert kwargs["tasks"] is True and kwargs["url"] == URL and kwargs["kind"] == "luma", kwargs
            world.created.append(kwargs["uid"])
            world.lists.append(kwargs["uid"])
            return kwargs["uid"]

        def export_ics(uid, *, tasks=False):
            assert tasks
            return wrap(*(world.personal if uid == "system-task-list" else world.luma).values())

        def import_ics(uid, text, *, tasks=False):
            assert tasks
            found = connect_calendar._event_uids(text, "VTODO")
            if uid == "system-task-list":
                world.personal.update({u: todo(u) for u in found})
                return len(found)
            assert uid == LUMA, uid
            for task_uid in found:
                world.luma[task_uid] = world.personal[task_uid]
                if world.uploads:
                    world.server[f"{task_uid}.ics"] = wrap(world.personal[task_uid])
            return len(found)

        def delete_task(uid, task_uid):
            assert uid == "system-task-list", uid
            del world.personal[task_uid]

        def set_default_task_list(uid):
            world.default = uid

        def remove_calendar(uid):
            world.removed.append(uid)
            world.lists.remove(uid)

        module.create_calendar = create_calendar
        module.export_ics = export_ics
        module.import_ics = import_ics
        module.delete_task = delete_task
        module.set_default_task_list = set_default_task_list
        module.remove_calendar = remove_calendar
        return module

    def dav(self, method, url, username, password, body=None, headers=None, timeout=20.0):
        assert url == URL, url
        self.requests.append(method)
        if method == "MKCALENDAR":
            assert b'<c:comp name="VTODO"/>' in body, body
            self.server = {}
            return 201, b""
        if self.server is None:
            return 404, b""
        responses = []
        for href, text in self.server.items():
            data = ""
            if method == "REPORT":
                assert b'comp-filter name="VTODO"' in body, body
                data = f"<C:calendar-data>{escape(text)}</C:calendar-data>"
            responses.append(f"<D:response><D:href>/dav/u1/luma-tasks/{href}</D:href><D:propstat><D:prop>"
                             f'<D:getetag>"1"</D:getetag>{data}</D:prop>'
                             "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")
        return 207, ('<?xml version="1.0"?><D:multistatus xmlns:D="DAV:" '
                     'xmlns:C="urn:ietf:params:xml:ns:caldav">'
                     f"<D:response><D:href>/dav/u1/luma-tasks/</D:href></D:response>{''.join(responses)}"
                     "</D:multistatus>").encode()

    def clock(self):
        world = self
        return types.SimpleNamespace(monotonic=lambda: world.now,
                                     sleep=lambda seconds: setattr(world, "now", world.now + seconds))


def install(world: World) -> None:
    sys.modules["prairie_apps.calendar_backend"] = world.backend()
    prairie_apps.calendar_backend = sys.modules["prairie_apps.calendar_backend"]
    dav = types.ModuleType("prairie_apps.connect_dav")
    dav.stored_password = lambda device_id, address: "secret"
    dav.credential = lambda **kwargs: {"username": "u1", "password": "secret", "home": HOME}
    sys.modules["prairie_apps.connect_dav"] = dav
    connect_calendar._dav = world.dav
    connect_tasks.time = world.clock()


def run(world: World, state: dict, data: Path) -> str:
    install(world)
    return connect_tasks.sync_tasks(
        address="https://hub.example", token="t", http=None, state=state, scope=SCOPE,
        environment=None, remote_changed=False, data_directory=data)


failures = 0
ran = 0


def case(name):
    def register(function):
        global failures, ran
        ran += 1
        with tempfile.TemporaryDirectory(prefix="luma-connect-tasks-test-") as directory:
            try:
                function(Path(directory))
                print(f"PASS {name}")
            except Exception as error:  # report every case, then fail
                failures += 1
                print(f"FAIL {name}: {type(error).__name__}: {error}")
        return function
    return register


A, B = "5b0c9d8e-1f6a-4c1e-9d0e-8a7b6c5d4e3f", "0e9d8c7b-6a5f-4e3d-2c1b-0a9f8e7d6c5b"


@case("first run makes the VTODO collection, adds the list, makes it the default and moves Personal")
def first_run(data):
    world = World({A: todo(A), B: todo(B, "Call the plumber")})
    state = {}
    status = run(world, state, data)
    assert world.requests[:2] == ["PROPFIND", "MKCALENDAR"], world.requests
    assert world.created == [LUMA] and world.default == LUMA, (world.created, world.default)
    assert world.personal == {} and sorted(world.luma) == sorted([A, B]), status
    assert "Luma task list added" in status and "moved 2 task(s)" in status, status
    assert state[KEY] == {"source_uid": LUMA, "url": URL, "username": "u1", "migrated": True}, state
    backups = list((data / "calendar-backups").glob("personal-tasks-*.ics"))
    assert len(backups) == 1 and A in backups[0].read_text(), backups


@case("an existing collection is reused and a chosen default list is left alone")
def existing(data):
    world = World({}, server={}, lists=("system-task-list", "work"), default="work")
    state = {}
    run(world, state, data)
    assert "MKCALENDAR" not in world.requests, world.requests
    assert world.default == "work", world.default
    assert state[KEY]["migrated"] is True


@case("an unconfirmed move leaves Personal untouched and retries next pass")
def unconfirmed(data):
    world = World({A: todo(A)}, server={}, uploads=False)
    state = {}
    first = run(world, state, data)
    assert "waiting" in first and world.personal == {A: todo(A)}, first
    assert not state[KEY].get("migrated")
    world.uploads = True
    second = run(world, state, data)
    assert "connected" in second and "moved 1 task(s)" in second, second
    assert world.personal == {} and state[KEY]["migrated"] is True


@case("a later pass is quiet: no setup, no move")
def connected(data):
    world = World({}, server={}, lists=("system-task-list", LUMA), default=LUMA)
    state = {KEY: {"source_uid": LUMA, "url": URL, "username": "u1", "migrated": True}}
    status = run(world, state, data)
    assert status == "tasks: connected" and world.requests == [], (status, world.requests)


@case("turning Calendar off copies the Luma tasks into Personal and removes the list")
def disconnect(data):
    world = World({}, server={}, lists=("system-task-list", LUMA), default=LUMA)
    world.luma = {A: todo(A)}
    world.personal = {}
    install(world)
    calendar_module = sys.modules["prairie_apps.calendar_backend"]
    calendar_module.list_sources = lambda: ()
    state = {KEY: {"source_uid": LUMA, "url": URL, "username": "u1", "migrated": True}}
    status = connect_services.disconnect_calendar(state, SCOPE)
    assert "copied 1 task(s)" in status and world.removed == [LUMA], status
    assert A in world.personal


@case("tasks follow the Calendar switch")
def switch(data):
    assert connect_services.SERVICE_OF["tasks"] == "calendar"
    state = {KEY: {"source_uid": LUMA}, f"{SCOPE}|calendar": {}}
    connect_services.forget_state(state, SCOPE, "calendar")
    assert KEY not in state, state


print(f"connect_tasks_unit: {ran - failures} of {ran} passed")
if failures or ran != 6:  # a case that silently stopped running is a failure too
    sys.exit(1)
