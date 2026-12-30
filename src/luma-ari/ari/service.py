# SPDX-License-Identifier: Apache-2.0
"""ari-daemon: org.projectluma.Ari1 on the session bus (brief §4).

One daemon owns conversations, models, policy and the activity log; the overlay,
the dock popover and the `ari` CLI are clients. Replies stream as Event signals
carrying JSON, keyed by the request they belong to.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from collections import deque

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from . import BUS_NAME, OBJECT_PATH, audit, chatgpt, cloud, custom_endpoint, hardware, models, opencode, paths
from .chatgpt_provider import ChatGPTProvider
from .agent import Agent, Tools, Turn
from .policy import APPROVAL_MODES, ACTION_PERMISSIONS, validate_permission, ENABLED_TIERS, TIER_NAMES, ANSWER, OPEN_APPS, PERSONAL_SETTINGS, Policy
from .providers import OpenAICompatible, OwnServer
from .persistence import update_json
from .runtime import LocalRuntime, RuntimeError_, context_size
from .store import Store
from .host_identity import authenticate, Refused
from .host_limits import Admission, Owners, Busy, MAX_INPUT, MAX_OUTPUT

IDLE_UNLOAD_MINUTES = 1
# Ari takes nothing while nobody is using her (ADR-024): the model lets go a
# minute after the last answer, at once when the last window closes or memory
# runs short, and the daemon itself exits after two quiet minutes. D-Bus
# starts it again with the next question.
IDLE_EXIT_SECONDS = 120
LOW_MEMORY_BYTES = 1_500_000_000
TOOL_SERVERS = ("answers", "desktop", "system", "preferences", "applications", "workspace", "accessibility", "processes", "productivity", "media")
SETTINGS_SCHEMA = "org.projectluma.Ari"


def tool_commands(tool_dir, *, managed_app="", token=None):
    commands = {name:[sys.executable,str(tool_dir/f'{name}.py')] for name in TOOL_SERVERS}
    if managed_app:
        # Match the same kernel cgroup identity contract as the SDK inspector.
        # The broker, rather than a caller-supplied application ID, authenticates
        # this scope and labels its access prompts as Ari. No scopes are granted
        # by creating it; grants and risk confirmations remain broker-owned.
        commands['applications'] = ['/usr/bin/systemd-run','--user','--scope','--quiet',
            '--unit=app-gnome-'+managed_app+'-'+(token or uuid.uuid4().hex)+'.scope',
            *commands['applications']]
    return commands


def _session_manager_available():
    try:
        connection=Gio.bus_get_sync(Gio.BusType.SESSION,None)
        return connection.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus',
            'NameHasOwner',GLib.Variant('(s)',('org.freedesktop.systemd1',)),GLib.VariantType.new('(b)'),
            Gio.DBusCallFlags.NONE,2000,None).unpack()[0]
    except GLib.Error:
        return False

INTERFACE = """
<node>
  <interface name="org.projectluma.Ari1">
    <method name="Ask"><arg name="conversation" type="s" direction="in"/><arg name="text" type="s" direction="in"/>
      <arg name="conversation_out" type="s" direction="out"/><arg name="request" type="s" direction="out"/></method>
    <method name="Stop"><arg name="request" type="s" direction="in"/></method>
    <method name="CancelDownload"><arg name="request" type="s" direction="in"/></method>
    <method name="Undo"><arg name="step" type="s" direction="in"/><arg name="ok" type="b" direction="out"/></method>
    <method name="KeepStep"><arg name="step" type="s" direction="in"/><arg name="ok" type="b" direction="out"/></method>
    <method name="NewConversation"><arg name="conversation" type="s" direction="out"/></method>
    <method name="ListConversations"><arg name="json" type="s" direction="out"/></method>
    <method name="GetConversation"><arg name="conversation" type="s" direction="in"/><arg name="json" type="s" direction="out"/></method>
    <method name="DeleteConversation"><arg name="conversation" type="s" direction="in"/></method>
    <method name="Models"><arg name="json" type="s" direction="out"/></method>
    <method name="InstallModel"><arg name="model" type="s" direction="in"/><arg name="request" type="s" direction="out"/></method>
    <method name="SetActiveModel"><arg name="model" type="s" direction="in"/><arg name="ok" type="b" direction="out"/></method>
    <method name="SetLocalThinking"><arg name="model" type="s" direction="in"/><arg name="enabled" type="b" direction="in"/><arg name="ok" type="b" direction="out"/></method>
    <method name="SetTaskModel"><arg name="task" type="s" direction="in"/><arg name="model" type="s" direction="in"/><arg name="ok" type="b" direction="out"/></method>
    <method name="RemoveModel"><arg name="model" type="s" direction="in"/><arg name="ok" type="b" direction="out"/></method>
    <method name="Settings"><arg name="json" type="s" direction="out"/></method>
    <method name="SetEnabled"><arg type="b" direction="in"/><arg type="b" direction="out"/></method>
    <method name="SetApprovalMode"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
    <method name="Cloud"><arg name="refresh" type="b" direction="in"/><arg name="json" type="s" direction="out"/></method>
    <method name="SetCloudKey"><arg name="key" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="ForgetCloudKey"/>
    <method name="ChatGPT"><arg name="refresh" type="b" direction="in"/><arg name="json" type="s" direction="out"/></method>
    <method name="StartChatGPTSignIn"><arg name="account" type="s" direction="in"/><arg name="json" type="s" direction="out"/></method>
    <method name="CancelChatGPTSignIn"><arg name="attempt" type="s" direction="in"/><arg name="ok" type="b" direction="out"/></method>
    <method name="SelectChatGPTAccount"><arg name="account" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetChatGPTModel"><arg name="model" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetChatGPTEffort"><arg name="model" type="s" direction="in"/><arg name="effort" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SignOutChatGPT"><arg name="account" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetCloudModel"><arg name="model" type="s" direction="in"/><arg name="accept_cost" type="b" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetBrain"><arg name="brain" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetCloudOptions"><arg name="json" type="s" direction="in"/><arg name="ok" type="b" direction="out"/></method>
    <method name="SetCustomEndpoint"><arg name="url" type="s" direction="in"/><arg name="key" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetCustomModel"><arg name="model" type="s" direction="in"/><arg name="accept_remote" type="b" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetCustomModelOptions"><arg name="model" type="s" direction="in"/><arg name="context_window" type="u" direction="in"/><arg name="max_output_tokens" type="u" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="OpenCode"><arg name="refresh" type="b" direction="in"/><arg name="json" type="s" direction="out"/></method>
    <method name="SetOpenCodeKey"><arg name="key" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetOpenCodeModel"><arg name="model" type="s" direction="in"/><arg name="accept_cost" type="b" direction="in"/>
      <arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="ForgetOpenCodeKey"><arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="ForgetCustomEndpoint"><arg name="ok" type="b" direction="out"/><arg name="message" type="s" direction="out"/></method>
    <method name="SetPermission"><arg name="tier" type="u" direction="in"/><arg name="allowed" type="b" direction="in"/>
      <arg name="ok" type="b" direction="out"/></method>
    <method name="Approve"><arg name="approval" type="s" direction="in"/><arg name="approved" type="b" direction="in"/>
      <arg name="ok" type="b" direction="out"/></method>
    <method name="ApproveRemembered"><arg name="approval" type="s" direction="in"/><arg name="approved" type="b" direction="in"/>
      <arg name="ok" type="b" direction="out"/></method>
    <method name="SetActionPermission"><arg name="action" type="s" direction="in"/><arg name="choice" type="s" direction="in"/>
      <arg name="ok" type="b" direction="out"/></method>
    <method name="Release"/>
    <method name="Activity"><arg name="limit" type="u" direction="in"/><arg name="json" type="s" direction="out"/></method>
    <signal name="Event"><arg name="request" type="s"/><arg name="json" type="s"/></signal>
  </interface>
</node>
"""


def _available_memory() -> int:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 1 << 40


def _load_config() -> dict:
    try:
        return json.loads(paths.config_path().read_text())
    except (OSError, ValueError):
        return {}


def _save_config(config: dict, keys=(), *, removed=(), defaults=()) -> None:
    current = update_json(paths.config_path(), {key: config[key] for key in keys},
                          removed=removed, defaults={key: config[key] for key in defaults})
    config.update(current)
    for key in removed:
        config.pop(key, None)


class Daemon:
    def __init__(self) -> None:
        self.admission = Admission()
        self.owners = Owners()
        self._events = deque()
        self._event_source = None
        self._event_lock = threading.Lock()
        self._closed = False
        self._model_lock = threading.RLock()
        self._model_mutation = None
        self._mutation_owner = None
        self.config = _load_config()
        self.chatgpt = chatgpt.Manager()
        self._chatgpt_login_owner = None
        self._chatgpt_login_id = None
        self.hardware = hardware.cached(paths.data_dir() / "hardware.json")
        self.catalogue = models.catalogue()
        self.runtime = LocalRuntime(self.hardware)
        self._runtime_selection_lock = threading.Lock()
        self.store = Store()
        tool_dir = Path(__file__).resolve().parent / "tools"
        self.tools = Tools(tool_commands(tool_dir,managed_app=BUS_NAME.removesuffix('1') if _session_manager_available() else ''))
        self.tools.start()
        self.agent = Agent(self.store, self.tools, Policy(), model_provider=self._model)
        self.agent.on_permission = self._set_action_permission
        self.agent.model_provider_for = self._model_for
        if self.config.get("permissions_version", 1) < 2:
            disabled = {int(tier) for tier in self.config.get("turned_off_tiers", [])}
            if PERSONAL_SETTINGS in disabled:
                disabled.add(OPEN_APPS)  # Preserve a prior refusal that also covered opening apps.
            self.config.update(permissions_version=2, turned_off_tiers=sorted(disabled))
            _save_config(self.config, ("permissions_version", "turned_off_tiers"))
        self.agent.policy.enabled -= {int(t) for t in self.config.get("turned_off_tiers", [])}
        self.agent.describe_model = self._model_label
        self.ledger = cloud.Ledger()
        self.opencode_ledger = cloud.Ledger(paths.data_dir() / "opencode-spending.json")
        self.agent.on_cost = self._spent
        # The switches people and administrators use live in GSettings, so a
        # managed machine can lock them with dconf (ADR-025, the hard cutoff).
        source = Gio.SettingsSchemaSource.get_default()
        self.settings = Gio.Settings.new(SETTINGS_SCHEMA) if source and source.lookup(SETTINGS_SCHEMA, True) else None
        if self.settings is not None:
            self.settings.connect("changed", lambda *_: self._apply_settings())
        self.requests: dict[str, Turn] = {}
        self.downloads: dict[str, threading.Event] = {}
        self.connection: Gio.DBusConnection | None = None
        self._unload_timer: threading.Timer | None = None
        self._unload_lock = threading.Lock()
        self.last_activity = time.monotonic()
        self._apply_settings()

    # ── Switches ─────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self.settings.get_boolean("enabled") if self.settings is not None else True

    def _set_action_permission(self, key, choice):
        validate_permission(key, choice)
        if self.settings is None or not self.settings.is_writable('approval-mode'):
            raise Refused('Your administrator manages these permissions.')
        rules = dict(self.agent.policy.action_rules)
        if choice == 'default': rules.pop(key, None)
        else: rules[key] = choice
        if len(rules)>128:
            raise ValueError('Remove an old remembered permission before adding another.')
        self.config['action_permissions'] = rules
        _save_config(self.config, ('action_permissions',))
        self.agent.policy.action_rules = rules
        audit.record({'tool':'set_action_permission','decision':'changed','action':key,'permission':choice})

    def _apply_settings(self) -> None:
        if self.settings is not None:
            mode = self.settings.get_string("approval-mode")
            self.agent.policy.approval_mode = mode if mode in APPROVAL_MODES else "system"
        rules = {}
        configured = self.config.get('action_permissions', {})
        if self.settings is not None and self.settings.is_writable('approval-mode') and isinstance(configured, dict):
            for key, choice in configured.items():
                try:
                    validate_permission(key, choice)
                    if choice != 'default': rules[key] = choice
                except ValueError:
                    continue
        self.agent.policy.action_rules = rules
        if not self.enabled:
            # Off means off: stop what is running, let the model go, stop the tools.
            for turn in list(self.requests.values()):
                turn.stop.set()
            for waiter in list(self.agent.approvals.values()):
                waiter[0].set()
            self.runtime.stop()
            self.tools.stop()
            self.tools.by_name.clear()
        elif not self.tools.by_name:
            self.tools.start()

    def _model_label(self) -> str:
        if self.brain == "chatgpt":
            state = self.chatgpt.cached
            model = next((m for m in state["models"] if m["id"] == state["model"]), None)
            return f"{model['name']} through your ChatGPT plan" if model else "your ChatGPT plan"
        if self.brain == "openrouter":
            model = self._cloud_model(offline=True)
            return f"{model.name} through OpenRouter" if model else ""
        if self.brain == "custom":
            state = self.own_server()
            return f"{state['name']} on your own server, {state['host']}" if state["name"] else ""
        if self.brain == "opencode":
            row = self._opencode_row()
            return f"{row['name']} through OpenCode" if row else ""
        model = self.active_model()
        return f"{model.name} {model.quantisation} on this machine" if model else ""

    # ── Hosted models (ADR-027) ──────────────────────────────────────────

    @property
    def brain(self) -> str:
        selected = self.config.get("brain")
        return selected if selected in ("openrouter", "opencode", "custom", "chatgpt") else "local"

    def _monthly_limit(self) -> float:
        return max(0.0, float(self.config.get("cloud_monthly_limit", cloud.DEFAULT_MONTHLY_LIMIT)))

    def _spent(self, cost: float) -> None:
        self.ledger.add(cost)

    def _cloud_model(self, *, offline: bool = False) -> cloud.CloudModel | None:
        model_id = self.config.get("cloud_model", "")
        if not model_id:
            return None
        try:
            return cloud.find(model_id, cloud.catalogue(offline=offline))
        except (cloud.CloudError, OSError, ValueError):
            if offline:
                return None
            raise

    def _cloud_provider(self, override=None):
        key = cloud.load_key()
        if not key:
            raise LookupError("I'm set to think through OpenRouter, but there's no key yet. "
                              "Add one in Ari's Models settings.")
        try:
            model = cloud.find(override, cloud.catalogue()) if override else self._cloud_model()
        except cloud.CloudError as error:
            raise LookupError(str(error)) from error
        if model is None:
            raise LookupError("The OpenRouter model I was set to use isn't available any more. "
                              "Choose another in Ari's Models settings.")
        if model.cost_class == "high" and model.id not in self.config.get("cloud_cost_accepted", []):
            raise LookupError(f"{model.name} costs a lot per question, and that hasn't been confirmed. "
                              "Choose it again in Ari's Models settings to confirm.")
        ledger, limit = self.ledger, self._monthly_limit()

        class Budgeted(OpenAICompatible):
            def chat(self, *args, **kwargs):
                # Checked before every call, including each step of one answer.
                if not model.free and ledger.spent() >= limit:
                    yield {"type": "error", "message": f"I've reached this month's OpenRouter limit of "
                                                       f"${limit:.2f}. Raise it in Ari's Models settings, "
                                                       "or switch me back to this computer."}
                    return
                yield from super().chat(*args, **kwargs)

        private = bool(self.config.get("cloud_private", True))
        provider = Budgeted(cloud.API, key, model.id, extra=cloud.request_options(model, private=private),
                            headers=cloud.HEADERS)
        provider.hardware_summary = self.hardware.summary()
        cutoff = model.knowledge_cutoff or "its training date"
        return provider, model.name, "through OpenRouter", cutoff, "large"

    # ── The person's own server ──────────────────────────────────────────

    CUSTOM_SETTINGS = ("custom_endpoint_url", "custom_models", "custom_model", "custom_has_key", "custom_local",
                       "custom_remote_accepted")
    LEAST_CONTEXT = 2048  # Ari's instructions alone take most of this

    def own_server(self) -> dict:
        """What the app shows. From the settings alone: Models answers on the main loop."""
        url, rows = self.config.get("custom_endpoint_url"), self.config.get("custom_models")
        url = url if isinstance(url, str) else ""
        rows = [row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)] if url and isinstance(rows, list) else []
        chosen = self.config.get("custom_model", "")
        name = next((row.get("name") or row["id"] for row in rows if row["id"] == chosen), "")
        return {"connected": bool(rows), "url": url, "host": custom_endpoint.display_host(url) if url else "",
                "local": self.config.get("custom_local") is True, "accepted": self._custom_allowed(url),
                "key_set": bool(url and self.config.get("custom_has_key")), "model": chosen if name else "", "name": name,
                "models": [{"id": row["id"], "name": row.get("name") or row["id"], **self._custom_limits(row)} for row in rows]}

    @staticmethod
    def _custom_limits(row: dict) -> dict:
        """What the server reports about a model, and what the person set instead; 0 is neither."""
        return {key: custom_endpoint.token_limit(row.get(key))
                for key in ("context_window", "max_output_tokens", "own_context_window", "own_max_output_tokens")}

    def _custom_allowed(self, url: str) -> bool:
        """Whether the person agreed that chats may leave the home network for this server."""
        try:
            return bool(url) and self.config.get("custom_remote_accepted") == custom_endpoint.origin(url)
        except custom_endpoint.EndpointError:
            return False

    def _custom_provider(self, override=None):
        state = self.own_server()
        model_id = override or state["model"]
        row = next((row for row in state["models"] if row["id"] == model_id), None)
        if row is None:
            raise LookupError("Connect your own server and choose one of its models in Ari's Models settings.")
        if not state["local"] and not state["accepted"]:
            raise LookupError(custom_endpoint.OUTSIDE)
        key = custom_endpoint.load_key(state["url"])
        if state["key_set"] and not key:
            raise LookupError("I couldn't read your server's key from the keyring. Unlock the keyring, or enter the key again "
                              "in Ari's Models settings.")
        # OpenRouter is the one service with a request field for the privacy choice.
        private = state["host"] == "openrouter.ai" and bool(self.config.get("cloud_private", True))
        provider = OwnServer(state["url"], key, row["id"], allow_remote=state["accepted"],
                             extra={"provider": {"data_collection": "deny"}} if private else None)
        provider.context_window = row["own_context_window"] or row["context_window"]
        provider.max_output_tokens = row["own_max_output_tokens"] or row["max_output_tokens"]
        provider.output_chosen = bool(row["own_max_output_tokens"])
        provider.hardware_summary = self.hardware.summary()
        return provider, row["name"], "through your own server", "its training date", "large"

    def set_custom_endpoint(self, url: str, key: str, cancelled=None) -> tuple[bool, str]:
        try:
            url, key = custom_endpoint.normalise_url(url), custom_endpoint.check_key(key)
            origin = custom_endpoint.origin(url)
            previous = self.own_server()
            same = bool(previous["url"]) and custom_endpoint.origin(previous["url"]) == origin
            # An empty field keeps the saved key, for the server it was entered for only.
            found = custom_endpoint.discover(url, key or (custom_endpoint.load_key(url) if same else ""))
            if cancelled is not None and cancelled.is_set():
                return False, "Cancelled."
            if not same and not custom_endpoint.forget_key() and previous["key_set"]:
                return False, "The old server's key couldn't be removed from the keyring. Unlock the keyring and try again."
            if key:
                custom_endpoint.store_key(url, key)
        except custom_endpoint.EndpointError as error:
            return False, str(error)
        # What the person set stays, for this server only.
        before = {row["id"]: row for row in previous["models"]} if same else {}
        for row in found.models:
            row.update({key: value for key, value in before.get(row["id"], {}).items() if key.startswith("own_") and value})
        identities = [row["id"] for row in found.models]
        self.config.update(custom_endpoint_url=url, custom_models=found.models, custom_local=found.local,
                           custom_model=previous["model"] if same and previous["model"] in identities else identities[0],
                           custom_has_key=bool(key) or same and previous["key_set"],
                           custom_remote_accepted=origin if same and previous["accepted"] else "")
        tasks = self.config.get("task_models", {})
        self.config["task_models"] = {task: value for task, value in tasks.items() if not value.startswith("own:")
                                      or same and value.removeprefix("own:") in identities}
        _save_config(self.config, (*self.CUSTOM_SETTINGS, "task_models"))
        audit.record({"tool": "set_custom_endpoint", "tier": 0, "arguments": {"server": custom_endpoint.display_host(url)},
                      "decision": "person changed", "summary": "Connected your own server"})
        count = len(identities)
        return True, f"Connected. {count} {'model' if count == 1 else 'models'} available."

    def set_custom_model(self, model_id: str, accept_remote: bool) -> tuple[bool, str]:
        state = self.own_server()
        if not any(row["id"] == model_id for row in state["models"]):
            return False, "Your server doesn't list that model."
        if not state["local"] and not state["accepted"]:
            if not accept_remote:
                return False, "confirm-remote"
            self.config["custom_remote_accepted"] = custom_endpoint.origin(state["url"])
        self.config["custom_model"] = model_id
        _save_config(self.config, ("custom_model", *(("custom_remote_accepted",) if self.config.get("custom_remote_accepted") else ())))
        audit.record({"tool": "set_custom_model", "tier": 0, "arguments": {"model": model_id, "server": state["host"]},
                      "decision": "person changed", "summary": "Ari now thinks with a model on your own server"})
        return True, ""

    def set_custom_model_options(self, model_id: str, context_window: int, max_output_tokens: int) -> tuple[bool, str]:
        """The person's own limits for a model; 0 goes back to what the server reports."""
        if max(context_window, max_output_tokens) > custom_endpoint.MAX_TOKENS:
            return False, "That's more tokens than any model has."
        if 0 < context_window < self.LEAST_CONTEXT:
            return False, f"Ari needs a context of at least {self.LEAST_CONTEXT} tokens."
        rows = self.config.get("custom_models")
        row = next((item for item in rows if isinstance(item, dict) and item.get("id") == model_id), None) \
            if isinstance(rows, list) else None
        if row is None:
            return False, "Your server doesn't list that model."
        row.update(own_context_window=context_window, own_max_output_tokens=max_output_tokens)
        _save_config(self.config, ("custom_models",))
        audit.record({"tool": "set_custom_model_options", "tier": 0,
                      "arguments": {"model": model_id, "context_window": context_window,
                                    "max_output_tokens": max_output_tokens},
                      "decision": "person changed", "summary": "Changed the limits of a model on your own server"})
        return True, ""

    def forget_custom_endpoint(self) -> tuple[bool, str]:
        """Disconnect: the key, the address and everything that pointed at it."""
        had_key = self.own_server()["key_set"]
        if not custom_endpoint.forget_key() and had_key:
            return False, "The key couldn't be removed from the keyring. Unlock the keyring and try again."
        if self.brain == "custom":
            self.config["brain"] = "local"
        self.config.setdefault("brain", "local")
        self.config["task_models"] = {task: value for task, value in self.config.get("task_models", {}).items()
                                      if not value.startswith("own:")}
        _save_config(self.config, ("brain", "task_models"), removed=self.CUSTOM_SETTINGS)
        audit.record({"tool": "set_custom_endpoint", "tier": 0, "arguments": {}, "decision": "person changed",
                      "summary": "Disconnected your own server"})
        return True, "Disconnected. The address and key are removed from this computer."

    # ── The person's OpenCode account ────────────────────────────────────

    OPENCODE_SETTINGS = ("opencode_models", "opencode_model", "opencode_workspace", "opencode_checked", "opencode_problem")

    def _opencode_rows(self) -> list[dict]:
        rows = self.config.get("opencode_models")
        return [row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)] if isinstance(rows, list) else []

    def _opencode_row(self, override=None) -> dict | None:
        identity = override or self.config.get("opencode_model", "")
        return next((row for row in self._opencode_rows() if row["id"] == identity), None)

    def opencode_account(self) -> dict:
        """What the app shows. From the settings alone: Models answers on the main loop."""
        rows, row = self._opencode_rows(), self._opencode_row()
        return {"connected": bool(rows), "keys_page": opencode.KEYS_PAGE, "workspace": self.config.get("opencode_workspace", ""),
                "go": any(item["id"].startswith("go/") for item in rows), "problem": self.config.get("opencode_problem", ""),
                "spent": round(self.opencode_ledger.spent(), 4) if rows else 0.0,
                "model": row["id"] if row else "", "name": row["name"] if row else "",
                "accepted": self.config.get("opencode_cost_accepted", []),
                "models": [opencode.describe(item) for item in rows]}

    def _opencode_provider(self, override=None):
        row = self._opencode_row(override)
        if row is None:
            raise LookupError("Connect OpenCode and choose one of its models in Ari's Models.")
        if opencode.describe(row)["expensive"] and row["id"] not in self.config.get("opencode_cost_accepted", []):
            raise LookupError(f"{row['name']} costs a lot per question, and that hasn't been confirmed. "
                              "Choose it again in Ari's Models to confirm.")
        key = opencode.load_key()
        if not key:
            raise LookupError("I couldn't read your OpenCode key from the keyring. Unlock the keyring, or connect OpenCode "
                              "again in Ari's Models.")
        provider = opencode.OpenCode(key, row, self.opencode_ledger.add, self._opencode_refused)
        provider.hardware_summary = self.hardware.summary()
        return provider, row["name"], "through OpenCode", row["knowledge"] or "its training date", "large"

    def _opencode_read(self, key: str, cancelled=None) -> bool:
        """The person's models now. False when a sign-out or another key came first."""
        value = opencode.fetch(key)
        rows = opencode.parse(value)
        if not rows:
            raise opencode.OpenCodeError("Your OpenCode account has no models Ari can use. Add credit or a Go plan there, "
                                         "then try again.")
        if cancelled is not None:
            if cancelled.is_set():
                return False
            opencode.store_key(key)
        elif opencode.load_key() != key:
            return False
        chosen = self.config.get("opencode_model", "")
        identities = {row["id"].split("/", 1)[1]: row["id"] for row in rows}
        # A model stays chosen when the plan that pays for it changes.
        self.config.update(opencode_models=rows, opencode_workspace=opencode.workspace(value), opencode_checked=time.time(),
                           opencode_problem="",
                           opencode_model=identities.get(chosen.partition("/")[2]) or opencode.suggestion(rows))
        _save_config(self.config, self.OPENCODE_SETTINGS)
        return True

    def _opencode_refused(self) -> None:
        self.config["opencode_problem"] = "Your key doesn't work any more. Connect again"
        _save_config(self.config, ("opencode_problem",))

    def opencode_json(self, refresh: bool) -> str:
        checked = self.config.get("opencode_checked", 0)
        stale = not isinstance(checked, (int, float)) or not 0 <= time.time() - checked < opencode.LIST_MAX_AGE
        key = opencode.load_key() if self._opencode_rows() and (refresh or stale) else ""
        if key:
            try:
                self._opencode_read(key)
            except opencode.KeyRefused:
                self._opencode_refused()
            except opencode.OpenCodeError:
                pass  # the list from last time still stands
        return json.dumps(self.opencode_account())

    def set_opencode_key(self, key: str, cancelled=None) -> tuple[bool, str]:
        try:
            if not self._opencode_read(opencode.check_key(key), cancelled or threading.Event()):
                return False, "Cancelled."
        except opencode.OpenCodeError as error:
            return False, str(error)
        audit.record({"tool": "set_opencode_key", "tier": 0, "arguments": {"service": "OpenCode"},
                      "decision": "person changed", "summary": "Connected OpenCode"})
        return True, "Connected."

    def set_opencode_model(self, model_id: str, accept_cost: bool) -> tuple[bool, str]:
        row = self._opencode_row(model_id)
        if row is None:
            return False, "OpenCode doesn't have this model any more. Choose another."
        accepted = set(self.config.get("opencode_cost_accepted", []))
        if opencode.describe(row)["expensive"] and row["id"] not in accepted:
            if not accept_cost:
                return False, "confirm-cost"
            accepted.add(row["id"])
        self.config.update(opencode_model=row["id"], opencode_cost_accepted=sorted(accepted))
        _save_config(self.config, ("opencode_model", "opencode_cost_accepted"))
        audit.record({"tool": "set_opencode_model", "tier": 0, "arguments": {"model": row["id"]},
                      "decision": "person changed", "summary": f"Ari now thinks with {row['name']} through OpenCode"})
        return True, ""

    def forget_opencode_key(self) -> tuple[bool, str]:
        if not opencode.forget_key():
            return False, "The key couldn't be removed from the keyring. Unlock the keyring and try again."
        if self.brain == "opencode":
            self.config["brain"] = "local"
        self.config["task_models"] = {task: identity for task, identity in self.config.get("task_models", {}).items()
                                      if not identity.startswith("opencode:")}
        _save_config(self.config, ("brain", "task_models") if "brain" in self.config else ("task_models",),
                     removed=(*self.OPENCODE_SETTINGS, "opencode_cost_accepted"))
        audit.record({"tool": "set_opencode_key", "tier": 0, "arguments": {"service": "OpenCode"},
                      "decision": "person changed", "summary": "Signed out of OpenCode and removed its key"})
        return True, "Signed out. The key is gone from this computer."

    def cloud_json(self, refresh: bool) -> str:
        key = cloud.load_key()
        value: dict = {"brain": self.brain, "key_set": bool(key), "keys_page": cloud.KEYS_PAGE,
                       "model": self.config.get("cloud_model", ""), "monthly_limit": self._monthly_limit(),
                       "spent": round(self.ledger.spent(), 4), "private": bool(self.config.get("cloud_private", True)),
                       "accepted": self.config.get("cloud_cost_accepted", []), "error": ""}
        try:
            models_now = cloud.catalogue(refresh=refresh)
            value["recommended"] = cloud.recommendations(models_now)
            value["models"] = sorted((m.as_dict() for m in models_now), key=lambda m: m["name"].lower())
        except (cloud.CloudError, OSError, ValueError) as error:
            value["recommended"], value["models"], value["error"] = [], [], str(error)
        if key:
            try:
                value["key"] = cloud.key_status(key)
            except cloud.CloudError as error:
                value["key"], value["error"] = None, value["error"] or str(error)
        return json.dumps(value)

    def set_cloud_key(self, key: str, cancelled=None) -> tuple[bool, str]:
        key = key.strip()
        if not key.startswith("sk-or-"):
            return False, "That doesn't look like an OpenRouter key. They start with sk-or-."
        try:
            status = cloud.key_status(key)
            if cancelled is not None and cancelled.is_set(): return False, "Cancelled."
            cloud.store_key(key)
        except cloud.CloudError as error:
            return False, str(error)
        audit.record({"tool": "set_cloud_key", "tier": 0, "arguments": {"service": "OpenRouter"},
                      "decision": "person changed", "summary": "Connected an OpenRouter key"})
        if status.get("limit") is None:
            return True, ("Connected. This key has no credit limit on OpenRouter; set one there so a mistake "
                          "can never cost more than you choose.")
        return True, "Connected."

    def set_cloud_model(self, model_id: str, accept_cost: bool, cancelled=None) -> tuple[bool, str]:
        try:
            model = cloud.find(model_id.strip(), cloud.catalogue())
        except cloud.CloudError as error:
            return False, str(error)
        if cancelled is not None and cancelled.is_set(): return False, "Cancelled."
        if model is None:
            return False, "OpenRouter doesn't list a model with that ID that can use Ari's tools."
        accepted = set(self.config.get("cloud_cost_accepted", []))
        if model.cost_class == "high":
            if not accept_cost and model.id not in accepted:
                return False, "confirm-cost"
            accepted.add(model.id)
        self.config["cloud_cost_accepted"] = sorted(accepted)
        self.config["cloud_model"] = model.id
        _save_config(self.config, ("cloud_cost_accepted", "cloud_model"))
        audit.record({"tool": "set_cloud_model", "tier": 0, "arguments": {"model": model.id},
                      "decision": "person changed", "summary": f"Ari now thinks with {model.name} through OpenRouter"})
        return True, ""

    def set_brain(self, brain: str) -> tuple[bool, str]:
        if brain not in ("local", "openrouter", "opencode", "custom", "chatgpt"):
            return False, "Unknown choice."
        if brain == "chatgpt":
            state = self.chatgpt.cached
            account = next((item for item in state["accounts"] if item["id"] == state["active"]), {})
            if not account.get("signed_in") or not account.get("plan_enabled") or not state["model"]:
                return False, "Connect ChatGPT, allow plan usage and choose an available model first."
        if brain == "custom" and not self.own_server()["model"]:
            return False, "Connect your own server and choose a model first."
        if brain == "opencode" and self._opencode_row() is None:
            return False, "Connect OpenCode and choose a model first."
        self.config["brain"] = brain
        _save_config(self.config, ("brain",))
        if brain != "local":
            self.runtime.stop()  # the local model isn't needed while Ari thinks elsewhere
        audit.record({"tool": "set_brain", "tier": 0, "arguments": {"brain": brain}, "decision": "person changed",
                      "summary": "Ari uses your ChatGPT plan" if brain == "chatgpt" else "Ari thinks through OpenRouter" if brain == "openrouter"
                      else "Ari thinks through your own server" if brain == "custom"
                      else "Ari thinks through OpenCode" if brain == "opencode"
                      else "Ari thinks on this computer"})
        return True, ""

    def set_cloud_options(self, options: dict) -> bool:
        if "monthly_limit" in options:
            self.config["cloud_monthly_limit"] = max(0.0, min(10000.0, float(options["monthly_limit"])))
        if "private" in options:
            self.config["cloud_private"] = bool(options["private"])
        _save_config(self.config, tuple("cloud_" + key for key in ("monthly_limit", "private") if key in options))
        return True

    # ── Models ───────────────────────────────────────────────────────────

    def active_model(self) -> models.CatalogModel | None:
        installed = models.installed(self.catalogue)
        chosen = models.find(self.config.get("active_model", ""), self.catalogue)
        if chosen in installed:
            return chosen
        return installed[0] if installed else None

    def _model_for(self, text):
        task = ("code" if re.search(r'\b(code|python|javascript|typescript|debug|programming|function|compile|sql)\b', text, re.I)
                else "hard" if re.search(r'\b(prove|proof|reason through|hard problem|think carefully)\b', text, re.I)
                else "long" if len(text) > 6000
                else "writing" if re.search(r'\b(write|rewrite|draft|edit|summarize|summarise)\b', text, re.I) else "")
        override = self.config.get("task_models", {}).get(task)
        return self._model(override)

    def _model(self, override=None):
        brain = ("chatgpt" if override.startswith("chatgpt:") else "custom" if override.startswith("own:") else "opencode" if override.startswith("opencode:") else "local" if models.find(override, self.catalogue) else "openrouter") if override else self.brain
        if brain == "chatgpt":
            state = self.chatgpt.status()
            identity = override.removeprefix("chatgpt:") if override else state["model"]
            model = next((m for m in state["models"] if m["id"] == identity), None)
            if not model:
                raise LookupError(state["error"] or "Connect your ChatGPT account in Models and choose a model.")
            provider = ChatGPTProvider(self.chatgpt, state["active"], model["id"], reasoning=self.chatgpt.effort(model["id"]),
                                       allow_search=ANSWER in self.agent.policy.enabled)
            provider.default_reasoning = model.get("default_reasoning_level")
            provider.hardware_summary = self.hardware.summary()
            return provider, model["name"], "through your ChatGPT plan", "its training date", "large"
        if brain == "openrouter":
            return self._cloud_provider(override)
        if brain == "custom":
            return self._custom_provider(override.removeprefix("own:") if override else None)
        if brain == "opencode":
            return self._opencode_provider(override.removeprefix("opencode:") if override else None)
        model = models.find(override, self.catalogue) if override else self.active_model()
        if override and model not in models.installed(self.catalogue):
            raise LookupError("The model assigned to this task is not installed. Change the assignment in Models.")
        if model is None:
            recommended = models.default_for_tier(self.hardware.tier, self.catalogue)
            size = f"{recommended.size / 1e9:.1f} GB"
            raise LookupError(f"I need a model on this machine to answer that. {recommended.name} ({size}) "
                              "runs entirely here. Want me to download it?")
        try:
            with self._runtime_selection_lock:
                if len(self.requests) > 1 and self.runtime.running() and self.runtime.model != model:
                    raise LookupError("Ari can load only one local model at a time. Finish the other request before switching models.")
                self.runtime.ensure(model)
        except RuntimeError_ as error:
            raise LookupError(str(error)) from error
        thinking = bool(self.config.get("thinking", {}).get(model.id, False)) if model.thinking else False
        provider = OpenAICompatible(self.runtime.base_url, self.runtime.key, model.id,
                                    extra={"chat_template_kwargs": {"enable_thinking": thinking}} if model.thinking else {})
        provider.reasoning = "high" if thinking else None
        provider.default_reasoning = None
        provider.hardware_summary = self.hardware.summary()
        return provider, f"{model.name} {model.quantisation}", "on this machine", model.knowledge_cutoff, model.profile

    def models_json(self) -> str:
        installed = {m.id for m in models.installed(self.catalogue)}
        active = self.active_model()
        recommended = models.default_for_tier(self.hardware.tier, self.catalogue)
        suites = models.suite_results()
        cloud_model = self._cloud_model(offline=True) if self.brain == "openrouter" else None
        hosted = {"id": cloud_model.id, "name": cloud_model.name, "cost_label": cloud.cost_label(cloud_model),
                  "provider": "openrouter"} if cloud_model else None
        if self.brain == "chatgpt":
            state = self.chatgpt.cached
            model = next((m for m in state["models"] if m["id"] == state["model"]), None)
            if model:
                hosted = {"id": "chatgpt:" + model["id"], "name": model["name"], "provider": "chatgpt",
                          "cost_label": "Using ChatGPT plan"}
        if self.brain == "custom":
            state = self.own_server()
            if state["model"]:
                hosted = {"id": "own:" + state["model"], "name": state["name"], "provider": "own",
                          "cost_label": "On your server"}
        if self.brain == "opencode" and (row := self._opencode_row()):
            hosted = {"id": "opencode:" + row["id"], "name": row["name"], "provider": "opencode",
                      "cost_label": opencode.describe(row)["note"]}
        return json.dumps({
            "brain": self.brain,
            "task_models": self.config.get("task_models", {}),
            "cloud_model": hosted,
            "own_server": self.own_server(),
            "opencode": self.opencode_account(),
            "hardware": self.hardware.as_dict(), "summary": self.hardware.summary(),
            "active": active.id if active else "", "recommended": recommended.id,
            "runtime_installed": paths.runtime_binary() is not None,
            "models": [{"suite": suites.get(m.id), "id": m.id, "name": m.name, "family": m.family, "parameters": m.parameters,
                        "quantisation": m.quantisation, "licence": m.licence, "size": m.size,
                        "context": context_size(m, self.hardware), "model_context": m.context, "ram": round(m.size / 1e9 + 1.5, 1),
                        "thinking": m.thinking, "thinking_enabled": bool(self.config.get("thinking", {}).get(m.id, False)),
                        "source": m.source, "installed": m.id in installed, "where": "This machine",
                        "badge": "Private", "downloading": any(getattr(event, "model_id", None) == m.id for event in self.downloads.values())} for m in self.catalogue],
        })

    # A loaded model holds gigabytes that the rest of the machine shares. Let
    # it go once Ari has been quiet for a while; the next question reloads it.
    def _schedule_unload(self) -> None:
        minutes = float(self.config.get("keep_model_loaded_minutes", IDLE_UNLOAD_MINUTES))
        minutes = min(minutes, IDLE_UNLOAD_MINUTES) if _available_memory() < 2 * LOW_MEMORY_BYTES else minutes
        with self._unload_lock:
            if self._unload_timer:
                self._unload_timer.cancel()
            self._unload_timer = threading.Timer(minutes * 60, self._unload_if_idle)
            self._unload_timer.daemon = True
            self._unload_timer.start()

    def _cancel_unload(self) -> None:
        with self._unload_lock:
            if self._unload_timer:
                self._unload_timer.cancel()
                self._unload_timer = None

    def _unload_if_idle(self) -> None:
        if not self.requests:
            self.runtime.stop()

    def _busy(self) -> bool:
        return bool(self.requests or self.downloads or self.agent.revert_timers or self.agent.approvals
                    or self.chatgpt.signing_in or self._model_mutation)

    def _watch(self, loop: GLib.MainLoop) -> bool:
        """Every few seconds: give memory back when it runs short, and exit when idle."""
        if self.runtime.running() and not self.requests and _available_memory() < LOW_MEMORY_BYTES:
            self.runtime.stop()
        idle = time.monotonic() - self.last_activity
        if not self._busy() and not self.runtime.running() and idle > IDLE_EXIT_SECONDS:
            loop.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def settings_json(self) -> str:
        enabled = self.agent.policy.enabled
        descriptions = {0: "Answer questions, look things up and do sums.",
                        1: "Change your settings, sound, media, displays, time zone and connections.",
                        2: "Read Ari projects and application data through granted broker access or visible controls.",
                        3: "Work in applications and control exact processes owned by you, using your autonomy choices.",
                        4: "Create and edit apps in Projects/Ari, and run isolated project checks and builds.",
                        5: "Install reviewed application packages and uninstall apps while keeping personal data.",
                        6: "Open an application you ask for, without changing its contents."}
        return json.dumps({
            "tiers": [{"tier": tier, "name": TIER_NAMES[tier], "description": descriptions[tier],
                       "available": tier in ENABLED_TIERS, "enabled": tier in enabled,
                       "adjustable": tier in ENABLED_TIERS and tier != 0} for tier in sorted(TIER_NAMES)],
            "keep_model_loaded_minutes": float(self.config.get("keep_model_loaded_minutes", IDLE_UNLOAD_MINUTES)),
            "enabled": self.enabled, "approval_mode": self.agent.policy.approval_mode,
            'action_permissions':self.agent.policy.action_rules,
            'action_permission_catalogue':ACTION_PERMISSIONS,
            "locked": self.settings is not None and not (self.settings.is_writable("enabled")
                                                         and self.settings.is_writable("approval-mode")),
            "schema": self.settings is not None,
            "enabled_writable": self.settings is not None and self.settings.is_writable("enabled"),
            "approval_mode_writable": self.settings is not None and self.settings.is_writable("approval-mode"),
        })

    def activity_json(self, limit: int) -> str:
        entries = audit.recent(limit or 200)
        for entry in entries:
            if entry.get("step"):
                step = self.store.step(entry["step"])
                entry["step_state"] = step["state"] if step else "gone"
        return json.dumps(entries)

    # ── D-Bus ────────────────────────────────────────────────────────────

    def _bounded_reply(self, value):
        if value is not None and value.get_size() > MAX_OUTPUT:
            raise ValueError("The result is too large. Choose a smaller conversation.")
        return value

    def _name_changed(self, _connection, _sender, _path, _interface, _signal, parameters):
        name, old, new = parameters.unpack()
        if name.startswith(":") and old and not new:
            if getattr(self, "_chatgpt_login_owner", None) == name:
                self.chatgpt.cancel(self._chatgpt_login_id)
            with self._model_lock:
                if self._mutation_owner == name and self._model_mutation is not None:
                    self._model_mutation.set()
            for request in self.owners.vanished(name):
                turn = self.requests.get(request)
                if turn: turn.stop.set()
                download = self.downloads.get(request)
                if download: download.set()
            with self._event_lock:
                self._events = deque(e for e in self._events if e[0] != name)

    def _drain_events(self):
        with self._event_lock:
            batch = [self._events.popleft() for _ in range(min(32, len(self._events)))]
        for sender, request, encoded in batch:
            if self.connection and not self._closed:
                self.connection.emit_signal(sender, OBJECT_PATH, "org.projectluma.Ari1", "Event",
                                            GLib.Variant("(ss)", (request, encoded)))
        with self._event_lock:
            if self._events: return GLib.SOURCE_CONTINUE
            self._event_source = None
        return GLib.SOURCE_REMOVE

    def emit(self, request: str, event: dict) -> None:
        sender = self.owners.event(request, event)
        if not sender or self._closed: return
        encoded = json.dumps(event)
        if len(encoded.encode("utf-8")) > 65536:
            turn = self.requests.get(request)
            if turn: turn.stop.set()
            encoded = json.dumps({"type": "error", "message": "The answer exceeded Ari's limit."})
        with self._event_lock:
            # Streaming text and download progress are coalesced; no token can
            # create another GLib source or an unbounded pending signal queue.
            if self._events and event.get("type") in ("text", "download"):
                previous_sender, previous_request, previous = self._events[-1]
                decoded = json.loads(previous)
                if (previous_sender == sender and previous_request == request
                        and decoded.get("type") == event.get("type")):
                    if event["type"] == "text":
                        decoded["text"] += event.get("text", "")
                        merged = json.dumps(decoded)
                        if len(merged.encode("utf-8")) <= 65536:
                            self._events[-1] = (sender, request, merged)
                            return
                    else:
                        self._events[-1] = (sender, request, encoded)
                        return
            if len(self._events) >= 128 or sum(len(e[2].encode("utf-8")) for e in self._events) + len(encoded.encode("utf-8")) > 512 * 1024:
                turn = self.requests.get(request)
                if turn: turn.stop.set()
                download = self.downloads.get(request)
                if download: download.set()
                self._events = deque(e for e in self._events if e[1] != request)
                self._events.append((sender, request, json.dumps({"type": "error", "message": "Ari could not deliver this answer. Try again."})))
                return
            self._events.append((sender, request, encoded))
            if self._event_source is None:
                self._event_source = GLib.idle_add(self._drain_events)

    def handle(self, _connection, _sender, _path, _interface, method, parameters, invocation) -> None:
        reserved = False
        mutation = None
        mutation_submitted = False
        try:
            authenticate(_connection, _sender)
            if self._closed: raise Refused("Ari is closing.")
            if parameters.get_size() > MAX_INPUT:
                raise ValueError("This request is too large.")
            args = parameters.unpack()
            opencode_mutations = ("SetOpenCodeKey", "SetOpenCodeModel", "ForgetOpenCodeKey")
            chatgpt_mutations = ("StartChatGPTSignIn", "SelectChatGPTAccount", "SetChatGPTModel", "SetChatGPTEffort", "SignOutChatGPT")
            if method in ("Ask", "InstallModel", "Cloud", "SetCloudKey", "SetCloudModel", "SetCustomEndpoint", "SetCustomModel", "SetCustomModelOptions", "ForgetCustomEndpoint", "ChatGPT", "OpenCode", *opencode_mutations, *chatgpt_mutations):
                self.admission.reserve()
                reserved = True
            self.last_activity = time.monotonic()
            mutations = ("SetActiveModel", "SetLocalThinking", "SetTaskModel", "RemoveModel", "SetBrain", "SetCloudModel", "ForgetCloudKey", "SetCloudKey", "SetCustomEndpoint", "SetCustomModel", "SetCustomModelOptions", "ForgetCustomEndpoint", *opencode_mutations, *chatgpt_mutations)
            with self._model_lock:
                if method in (*mutations, "Ask", "InstallModel") and self._model_mutation is not None:
                    raise Busy("A model change is still in progress.")
                if method in mutations and (self.requests or self.downloads):
                    raise Busy("Finish the current answer or download before changing its model.")
                if method in (*mutations, "Ask", "InstallModel") and getattr(self, "chatgpt", None) and self.chatgpt.signing_in:
                    raise Busy("Finish or cancel ChatGPT sign-in before continuing.")
                if method in ("SetCloudKey", "SetCloudModel", "SetCustomEndpoint", "SetCustomModel", "SetCustomModelOptions", "ForgetCustomEndpoint", *opencode_mutations, *chatgpt_mutations):
                    mutation = threading.Event()
                    self._model_mutation, self._mutation_owner = mutation, _sender
            if method in ("Ask", "InstallModel") and not self.enabled:
                invocation.return_dbus_error("org.projectluma.Ari1.Error.Disabled",
                                             "Ari is turned off in Settings.")
                return
            if method == "Ask":
                if self.requests or self.downloads: raise Busy("Ari is already answering or downloading a model.")
                conversation, text = args
                if len(text.encode("utf-8")) > 8000 or len(conversation) > 64:
                    raise ValueError("The question is too long.")
                if not conversation or not self.store.exists(conversation):
                    conversation = self.store.new_conversation(model=getattr(self.active_model(), "id", ""))
                request = uuid.uuid4().hex
                self.owners.add(request, _sender)
                turn = Turn(conversation, text, lambda event, r=request: self.emit(r, event))
                self.requests[request] = turn

                def work() -> None:
                    self._cancel_unload()
                    try:
                        self.agent.answer(turn)
                    finally:
                        self.requests.pop(request, None)
                        with self.owners.lock: self.owners.requests.pop(request, None)
                        self.last_activity = time.monotonic()
                        self._schedule_unload()
                reserved = False
                try:
                    self.admission.submit_reserved(work)
                except BaseException:
                    self.requests.pop(request, None)
                    with self.owners.lock: self.owners.requests.pop(request, None)
                    raise
                invocation.return_value(self._bounded_reply(GLib.Variant("(ss)", (conversation, request))))
            elif method in ("Stop", "CancelDownload"):
                if not self.owners.owns("requests", args[0], _sender):
                    raise Refused("This request belongs to another connection.")
                download = self.downloads.get(args[0])
                if method == "CancelDownload" and download is None:
                    raise Refused("This request is not an active model download.")
                if method == "Stop":
                    turn = self.requests.get(args[0])
                    if turn:
                        turn.stop.set()
                if download:
                    if method == "CancelDownload":
                        download.remove_partial = True
                    download.set()
                invocation.return_value(None)
            elif method == "Undo":
                with self.owners.lock:
                    owner = self.owners.steps.get(args[0])
                if owner is not None and owner != _sender:
                    raise Refused("This change belongs to another active connection.")
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (self.agent.undo(args[0]),))))
            elif method == "KeepStep":
                if not self.owners.owns("steps", args[0], _sender):
                    raise Refused("This change belongs to another connection.")
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (self.agent.confirm(args[0]),))))
            elif method == "NewConversation":
                identity = self.store.new_conversation(model=getattr(self.active_model(), "id", ""))
                invocation.return_value(self._bounded_reply(GLib.Variant("(s)", (identity,))))
            elif method == "ListConversations":
                invocation.return_value(self._bounded_reply(GLib.Variant("(s)", (json.dumps(self.store.conversations()),))))
            elif method == "GetConversation":
                value = {"messages": self.store.messages(args[0]), "steps": self.store.steps(args[0])}
                invocation.return_value(self._bounded_reply(GLib.Variant("(s)", (json.dumps(value),))))
            elif method == "DeleteConversation":
                if any(turn.conversation == args[0] for turn in self.requests.values()):
                    raise Busy("Finish the current answer before deleting this conversation.")
                self.store.delete_conversation(args[0])
                invocation.return_value(None)
            elif method == "Models":
                invocation.return_value(self._bounded_reply(GLib.Variant("(s)", (self.models_json(),))))
            elif method == "InstallModel":
                if self.requests: raise Busy("Finish the current answer before downloading a model.")
                reserved = False
                request = self.install(args[0], _sender)
                invocation.return_value(self._bounded_reply(GLib.Variant("(s)", (request,))))
            elif method == "SetActiveModel":
                ok = models.find(args[0], self.catalogue) in models.installed(self.catalogue)
                if ok:
                    self.config["active_model"] = args[0]
                    _save_config(self.config, ("active_model",))
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (ok,))))
            elif method == "Activity":
                invocation.return_value(self._bounded_reply(GLib.Variant("(s)", (self.activity_json(min(500, int(args[0]))),))))
            elif method == "Release":
                # The last Ari window closed: nothing is waiting for an answer.
                if not self.requests:
                    self._cancel_unload()
                    self.runtime.stop()
                invocation.return_value(None)
            elif method in ("Approve", "ApproveRemembered"):
                if not self.owners.owns("approvals", args[0], _sender):
                    raise Refused("This approval belongs to another connection.")
                accepted = (self.agent.approve(args[0],bool(args[1]),remember=True) if method=='ApproveRemembered'
                            else self.agent.approve(args[0],bool(args[1])))
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (accepted,))))
            elif method == 'SetActionPermission':
                self._set_action_permission(*args)
                invocation.return_value(GLib.Variant('(b)',(True,)))
            elif method == "SetEnabled":
                if self.settings is None or not self.settings.is_writable("enabled"):
                    raise Refused("Your administrator manages this setting.")
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (self.settings.set_boolean("enabled", args[0]),))))
            elif method == "SetApprovalMode":
                if args[0] not in APPROVAL_MODES: raise ValueError("Unknown approval mode.")
                if self.settings is None or not self.settings.is_writable("approval-mode"):
                    raise Refused("Your administrator manages this setting.")
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (self.settings.set_string("approval-mode", args[0]),))))
            elif method == "Settings":
                invocation.return_value(self._bounded_reply(GLib.Variant("(s)", (self.settings_json(),))))
            elif method == "CancelChatGPTSignIn":
                if self._chatgpt_login_owner != _sender or self._chatgpt_login_id != args[0]:
                    raise Refused("This sign-in belongs to another connection.")
                self.chatgpt.cancel(args[0])
                invocation.return_value(GLib.Variant("(b)", (True,)))
            elif method in ("ChatGPT", *chatgpt_mutations):
                def work(method=method, args=args):
                    try:
                        if mutation is not None and mutation.is_set():
                            raise chatgpt.ChatGPTError("Cancelled.")
                        if method == "ChatGPT":
                            result = GLib.Variant("(s)", (json.dumps({**self.chatgpt.status(bool(args[0])), "brain": self.brain}),))
                        elif method == "StartChatGPTSignIn":
                            self._chatgpt_login_owner = _sender
                            value = self.chatgpt.start(args[0], mutation)
                            self._chatgpt_login_id = value["id"]
                            result = GLib.Variant("(s)", (json.dumps(value),))
                        else:
                            if mutation.is_set():
                                raise chatgpt.ChatGPTError("Cancelled.")
                            if method == "SelectChatGPTAccount":
                                self.chatgpt.select(args[0])
                                message = ""
                            elif method == "SetChatGPTModel":
                                self.chatgpt.select_model(args[0])
                                message = ""
                            elif method == "SetChatGPTEffort":
                                self.chatgpt.set_effort(args[0], args[1])
                                message = ""
                            else:
                                message = self.chatgpt.sign_out(args[0])
                            audit.record({"tool": method, "tier": 0, "arguments": {}, "decision": "person changed",
                                          "summary": "Updated Ari's ChatGPT account settings"})
                            result = GLib.Variant("(bs)", (True, message))
                        GLib.idle_add(lambda result=self._bounded_reply(result): invocation.return_value(result) and False)
                    except chatgpt.ChatGPTError as error:
                        GLib.idle_add(lambda message=str(error): invocation.return_dbus_error("org.projectluma.Ari1.Error", message) and False)
                    except Exception:
                        GLib.idle_add(lambda: invocation.return_dbus_error("org.projectluma.Ari1.Error", "Ari could not update ChatGPT. Try again.") and False)
                    finally:
                        if mutation is not None:
                            with self._model_lock:
                                if self._model_mutation is mutation:
                                    self._model_mutation = self._mutation_owner = None
                reserved = False
                self.admission.submit_reserved(work)
                mutation_submitted = True
            elif method in ("Cloud", "SetCloudKey", "SetCloudModel", "SetCustomEndpoint", "SetCustomModel", "SetCustomModelOptions", "ForgetCustomEndpoint", "OpenCode", *opencode_mutations):
                # These reach OpenRouter, OpenCode, the person's server or the keyring; answer from a worker so the bus stays responsive.
                def work(method=method, args=args) -> None:
                    try:
                        if method == "Cloud":
                            result = GLib.Variant("(s)", (self.cloud_json(bool(args[0])),))
                        elif method == "SetCloudKey":
                            result = GLib.Variant("(bs)", self.set_cloud_key(args[0], mutation))
                        elif method == "SetCustomEndpoint":
                            result = GLib.Variant("(bs)", self.set_custom_endpoint(args[0], args[1], mutation))
                        elif method == "SetCustomModel":
                            result = GLib.Variant("(bs)", self.set_custom_model(args[0], bool(args[1])))
                        elif method == "SetCustomModelOptions":
                            result = GLib.Variant("(bs)", self.set_custom_model_options(args[0], int(args[1]), int(args[2])))
                        elif method == "ForgetCustomEndpoint":
                            result = GLib.Variant("(bs)", self.forget_custom_endpoint())
                        elif method == "OpenCode":
                            result = GLib.Variant("(s)", (self.opencode_json(bool(args[0])),))
                        elif method == "SetOpenCodeKey":
                            result = GLib.Variant("(bs)", self.set_opencode_key(args[0], mutation))
                        elif method == "SetOpenCodeModel":
                            result = GLib.Variant("(bs)", self.set_opencode_model(args[0], bool(args[1])))
                        elif method == "ForgetOpenCodeKey":
                            result = GLib.Variant("(bs)", self.forget_opencode_key())
                        else:
                            result = GLib.Variant("(bs)", self.set_cloud_model(args[0], bool(args[1]), mutation))
                        result = self._bounded_reply(result)
                        GLib.idle_add(lambda result=result: invocation.return_value(result) and False)
                    except Exception as error:  # noqa: BLE001 - reported to the caller
                        GLib.idle_add(lambda message=str(error): invocation.return_dbus_error(
                            "org.projectluma.Ari1.Error", message) and False)
                    finally:
                        if mutation is not None:
                            with self._model_lock:
                                if self._model_mutation is mutation:
                                    self._model_mutation = self._mutation_owner = None
                reserved = False
                self.admission.submit_reserved(work)
                mutation_submitted = True
            elif method == "ForgetCloudKey":
                cloud.forget_key()
                audit.record({"tool": "set_cloud_key", "tier": 0, "arguments": {"service": "OpenRouter"},
                              "decision": "person changed", "summary": "Removed the OpenRouter key"})
                invocation.return_value(None)
            elif method == "SetBrain":
                invocation.return_value(self._bounded_reply(GLib.Variant("(bs)", self.set_brain(args[0]))))
            elif method == "SetCloudOptions":
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (self.set_cloud_options(json.loads(args[0])),))))
            elif method == "SetPermission":
                tier, allowed = int(args[0]), bool(args[1])
                ok = tier in ENABLED_TIERS and tier != 0
                if ok:
                    policy = self.agent.policy
                    policy.enabled = policy.enabled | {tier} if allowed else policy.enabled - {tier}
                    self.config["turned_off_tiers"] = sorted(ENABLED_TIERS - policy.enabled)
                    _save_config(self.config, ("turned_off_tiers",))
                    audit.record({"tool": "set_permission", "tier": tier,
                                  "arguments": {"tier": TIER_NAMES[tier], "allowed": allowed},
                                  "decision": "person changed", "summary":
                                  f"{TIER_NAMES[tier]} turned {'on' if allowed else 'off'}"})
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (ok,))))
            elif method == "SetTaskModel":
                task, identity = args
                if task not in ("code", "hard", "long", "writing"):
                    raise ValueError("Unknown task")
                valid = not identity or any(m.id == identity for m in models.installed(self.catalogue))
                if identity.startswith("chatgpt:"):
                    state = self.chatgpt.cached
                    account = next((item for item in state["accounts"] if item["id"] == state["active"]), {})
                    valid = account.get("signed_in") and account.get("plan_enabled") and any("chatgpt:" + row["id"] == identity for row in state["models"])
                elif identity.startswith("own:"):
                    state = self.own_server()
                    valid = (state["local"] or state["accepted"]) and any("own:" + row["id"] == identity for row in state["models"])
                elif identity.startswith("opencode:"):
                    row = self._opencode_row(identity.removeprefix("opencode:"))
                    valid = bool(row and (not opencode.describe(row)["expensive"] or row["id"] in self.config.get("opencode_cost_accepted", [])))
                elif identity and not valid:
                    row = cloud.find(identity, cloud.catalogue(offline=True))
                    valid = bool(row and cloud.load_key() and (row.cost_class != "high" or identity in self.config.get("cloud_cost_accepted", [])))
                if valid:
                    if identity:
                        self.config.setdefault("task_models", {})[task] = identity
                    else:
                        self.config.setdefault("task_models", {}).pop(task, None)
                    _save_config(self.config, ("task_models",))
                invocation.return_value(GLib.Variant("(b)", (bool(valid),)))
            elif method == "SetLocalThinking":
                model = models.find(args[0], self.catalogue)
                ok = bool(model and model.thinking)
                if ok:
                    self.config.setdefault("thinking", {})[model.id] = bool(args[1])
                    _save_config(self.config, ("thinking",))
                invocation.return_value(GLib.Variant("(b)", (ok,)))
            elif method == "RemoveModel":
                model = models.find(args[0], self.catalogue)
                ok = model is not None and not (self.runtime.model == model and self.requests)
                if ok:
                    if self.runtime.model == model:
                        self.runtime.stop()
                    models.remove(model)
                    tasks = self.config.get("task_models", {})
                    if any(value == model.id for value in tasks.values()):
                        self.config["task_models"] = {task: value for task, value in tasks.items() if value != model.id}
                        _save_config(self.config, ("task_models",))
                    if self.config.get("active_model") == model.id:
                        self.config.pop("active_model")
                        _save_config(self.config, removed=("active_model",))
                    audit.record({"tool": "remove_model", "tier": 0, "arguments": {"model": model.id},
                                  "decision": "person agreed", "summary": f"Removed {model.name}"})
                invocation.return_value(self._bounded_reply(GLib.Variant("(b)", (ok,))))
            else:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
        except (Refused, PermissionError, FileNotFoundError) as error:
            invocation.return_dbus_error("org.projectluma.Ari1.Refused", "This application is not authorized for Ari.")
        except Busy as error:
            invocation.return_dbus_error("org.projectluma.Ari1.Busy", str(error))
        except Exception as error:
            invocation.return_dbus_error("org.projectluma.Ari1.Error", str(error))
        finally:
            if reserved: self.admission.slots.release()
            if mutation is not None and not mutation_submitted:
                with self._model_lock:
                    if self._model_mutation is mutation:
                        self._model_mutation = self._mutation_owner = None

    def install(self, model_id: str, sender: str) -> str:
        request = None
        try:
            model = models.find(model_id, self.catalogue)
            if model is None: raise ValueError("Unknown model")
            if self.downloads: raise Busy("A model download is already running.")
            request = uuid.uuid4().hex
            self.owners.add(request, sender)
            cancelled = threading.Event()
            cancelled.model_id = model.id
            self.downloads[request] = cancelled
            audit.record({"tool": "install_model", "tier": 0, "arguments": {"model": model.id, "source": model.url},
                          "decision": "person agreed"})
        except BaseException:
            if request is not None:
                self.downloads.pop(request, None)
                with self.owners.lock: self.owners.requests.pop(request, None)
            self.admission.slots.release()
            raise

        def work() -> None:
            last = [0.0]

            def progress(done: int, total: int) -> None:
                fraction = done / total
                if fraction - last[0] >= 0.005 or done == total:
                    last[0] = fraction
                    self.emit(request, {"type": "download", "model": model.id, "done": done, "total": total})
            try:
                models.download(model, progress=progress, cancelled=cancelled)
                self.config.setdefault("active_model", model.id)
                _save_config(self.config, defaults=("active_model",))
                self.emit(request, {"type": "installed", "model": model.id})
            except models.DownloadError as error:
                if cancelled.is_set():
                    remove = getattr(cancelled, "remove_partial", False)
                    if remove:
                        models.discard_partial(model)
                    self.emit(request, {"type": "download_cancelled" if remove else "download_paused", "model": model.id})
                else:
                    self.emit(request, {"type": "error", "message": str(error)})
            finally:
                self.downloads.pop(request, None)
                with self.owners.lock: self.owners.requests.pop(request, None)
        try:
            self.admission.submit_reserved(work)
        except BaseException:
            self.downloads.pop(request, None)
            with self.owners.lock: self.owners.requests.pop(request, None)
            raise
        return request

    def run(self) -> None:
        node = Gio.DBusNodeInfo.new_for_xml(INTERFACE)
        loop = GLib.MainLoop()

        def acquired(connection, _name) -> None:
            self.connection = connection
            connection.register_object(OBJECT_PATH, node.interfaces[0], self.handle, None, None)
            connection.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                "/org/freedesktop/DBus", None, Gio.DBusSignalFlags.NONE, self._name_changed)

        def lost(_connection, _name) -> None:
            loop.quit()
        # Export the interface before claiming the name. D-Bus delivers queued
        # activation calls as soon as ownership is granted.
        Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.NONE, acquired, None, lost)
        GLib.timeout_add_seconds(5, self._watch, loop)
        try:
            loop.run()
        finally:
            self._closed = True
            if self.chatgpt.login:
                self.chatgpt.cancel(self.chatgpt.login.id)
            with self._model_lock:
                if self._model_mutation is not None: self._model_mutation.set()
            for turn in list(self.requests.values()): turn.stop.set()
            for cancelled in list(self.downloads.values()): cancelled.set()
            self.admission.close()
            if self._event_source is not None: GLib.source_remove(self._event_source)
            self.runtime.stop()
            self.tools.stop()


def main() -> int:
    Daemon().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
