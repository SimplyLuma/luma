# SPDX-License-Identifier: Apache-2.0
"""Connecting, choosing, restarting and disconnecting the person's own server."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ari import audit, custom_endpoint, service
from ari.providers import OwnServer as Provider

from own_server import OwnServer

KEY = "fake-test-key-123456"


class Keyring:
    COLLECTION_DEFAULT = "default"

    def __init__(self):
        self.items = {}

    def password_store_sync(self, _schema, attributes, _collection, _label, key, _cancel):
        self.items[tuple(sorted(attributes.items()))] = key
        return True

    def password_lookup_sync(self, _schema, attributes, _cancel):
        return next((key for saved, key in self.items.items() if attributes.items() <= dict(saved).items()), None)

    def password_clear_sync(self, _schema, attributes, _cancel):
        self.items = {saved: key for saved, key in self.items.items() if not attributes.items() <= dict(saved).items()}
        return True


class OwnServerService(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.keyring = Keyring()
        for patcher in (patch.object(service.paths, "config_path", return_value=self.folder / "config.json"),
                        patch.object(audit.paths, "audit_path", return_value=self.folder / "audit.jsonl"),
                        patch.object(custom_endpoint, "_secret", return_value=(self.keyring, None)),
                        patch.object(service.cloud, "load_key", return_value="")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.daemon = self.start()

    def start(self):
        daemon = service.Daemon.__new__(service.Daemon)
        daemon.config = service._load_config()
        daemon.catalogue, daemon.runtime, daemon.downloads, daemon.requests = [], Mock(), {}, {}
        daemon.hardware = SimpleNamespace(summary=lambda: "test computer", tier="small", as_dict=dict)
        return daemon

    def connect(self, server, key=""):
        ok, message = self.daemon.set_custom_endpoint(server.address, key)
        self.assertTrue(ok, message)
        return message

    def written(self):
        return "".join(path.read_text() for path in self.folder.iterdir())

    def test_connect_choose_and_route_without_a_key(self):
        with OwnServer() as server:
            self.assertEqual(self.connect(server), "Connected. 3 models available.")
            self.assertEqual(self.daemon.set_custom_model_options("test-small", 32768, 2048), (True, ""))
            self.assertEqual(self.connect(server), "Connected. 3 models available.")
            saved = next(row for row in self.daemon.own_server()["models"] if row["id"] == "test-small")
            self.assertEqual((saved["own_context_window"], saved["own_max_output_tokens"]), (32768, 2048))
            self.assertEqual(self.daemon.set_custom_model("test-small", False), (True, ""))
            self.assertTrue(self.daemon.set_brain("custom")[0])
            provider, name, where, _cutoff, profile = self.daemon._model()
            self.assertIsInstance(provider, Provider)
            self.assertEqual((provider.model, name, where, profile), ("test-small", "test-small", "through your own server", "large"))
            self.assertEqual((provider.context_window, provider.max_output_tokens), (32768, 2048))
            self.assertEqual("".join(event.get("text", "") for event in provider.chat([])), "Hello")
        self.assertEqual({request["key"] for request in server.seen}, {None})
        self.assertEqual(self.keyring.items, {})

    def test_the_choice_survives_a_restart(self):
        with OwnServer(key=KEY) as server:
            self.connect(server, KEY)
            self.daemon.set_custom_model("test-small", False)
            self.daemon.set_brain("custom")
            self.daemon = self.start()
            self.assertEqual(self.daemon.brain, "custom")
            self.assertEqual(self.daemon._model()[0].api_key, KEY)
            hosted = self.daemon.own_server()
        self.assertEqual((hosted["connected"], hosted["model"], hosted["key_set"], hosted["local"]), (True, "test-small", True, True))
        self.assertIn("test-small on your own server", self.daemon._model_label())
        with patch.object(service.models, "default_for_tier", return_value=SimpleNamespace(id="none")):
            shown = json.loads(self.daemon.models_json())
        self.assertEqual(shown["cloud_model"]["id"], "own:test-small")
        self.assertNotIn(KEY, json.dumps(shown))

    def test_the_key_stays_out_of_settings_and_the_audit_log(self):
        with OwnServer(key=KEY) as server:
            self.connect(server, KEY)
            self.assertFalse(self.daemon.set_custom_endpoint(server.address, "wrong-" + KEY)[0])
        self.assertNotIn(KEY, self.written())
        self.assertEqual(list(self.keyring.items.values()), [KEY])

    def test_a_new_address_never_gets_the_old_key(self):
        with OwnServer(key=KEY) as old, OwnServer() as new:
            self.connect(old, KEY)
            self.connect(old)  # the same server keeps its key when the field is left empty
            self.assertEqual(self.daemon._custom_provider()[0].api_key, KEY)
            self.connect(new)
            self.assertEqual({request["key"] for request in new.seen}, {None})
            self.assertEqual(self.daemon._custom_provider()[0].api_key, "")
            self.assertEqual(self.keyring.items, {})

    def test_an_edited_address_in_the_settings_file_does_not_get_the_key_either(self):
        with OwnServer(key=KEY) as server:
            self.connect(server, KEY)
        self.daemon.config["custom_endpoint_url"] = "https://elsewhere.example.test/v1"
        with self.assertRaisesRegex(LookupError, "keyring"):
            self.daemon._custom_provider()

    def remote(self, url="https://ai.example.test/v1", local=False):
        with patch.object(custom_endpoint, "discover", return_value=custom_endpoint.Found([{"id": "m", "name": "M"}], local)):
            self.assertTrue(self.daemon.set_custom_endpoint(url, "")[0])

    def test_a_server_outside_home_needs_agreement_once_per_server(self):
        self.remote()
        self.assertEqual(self.daemon.set_custom_model("m", False), (False, "confirm-remote"))
        with self.assertRaisesRegex(LookupError, "outside your home network"):
            self.daemon._custom_provider()
        self.assertTrue(self.daemon.set_custom_model("m", True)[0])
        self.assertTrue(self.daemon._custom_provider()[0].allow_remote)
        self.remote("https://other.example.test/v1")
        self.assertEqual(self.daemon.set_custom_model("m", False), (False, "confirm-remote"))

    def test_the_openrouter_privacy_choice_reaches_openrouter_by_this_way_too(self):
        self.remote("https://openrouter.ai/api/v1")
        self.daemon.set_custom_model("m", True)
        self.assertEqual(self.daemon._custom_provider()[0].extra, {"provider": {"data_collection": "deny"}})
        self.daemon.set_cloud_options({"private": False})
        self.assertEqual(self.daemon._custom_provider()[0].extra, {})

    def test_a_task_goes_to_this_server_and_not_to_another_service(self):
        with OwnServer() as server:
            self.connect(server)
            self.daemon.config["task_models"] = {"code": "own:test-small"}
            self.assertEqual(self.daemon._model_for("debug this python")[0].base_url, server.url + "/v1")

    def test_disconnect_removes_the_key_and_the_settings(self):
        with OwnServer(key=KEY) as server:
            self.connect(server, KEY)
            self.daemon.set_brain("custom")
            self.daemon.config["task_models"] = {"code": "own:test-chat", "long": "local-model"}
            self.assertTrue(self.daemon.forget_custom_endpoint()[0])
            address = server.address
        self.assertEqual((self.daemon.brain, self.keyring.items), ("local", {}))
        saved = json.loads((self.folder / "config.json").read_text())
        self.assertEqual(saved, {"brain": "local", "task_models": {"long": "local-model"}})
        self.assertNotIn(address, json.dumps(self.start().own_server()))
        self.assertFalse(self.daemon.set_brain("custom")[0])

    def test_disconnect_says_so_when_the_keyring_keeps_the_key(self):
        with OwnServer(key=KEY) as server:
            self.connect(server, KEY)
        with patch.object(custom_endpoint, "_secret", side_effect=RuntimeError("locked")):
            self.assertFalse(self.daemon.forget_custom_endpoint()[0])
        self.assertTrue(self.daemon.own_server()["connected"])

    def test_broken_settings_are_no_server(self):
        self.daemon.config.update(custom_endpoint_url=7, custom_models="x", custom_model=[])
        self.assertFalse(self.daemon.own_server()["connected"])
        self.daemon.config.update(custom_endpoint_url="gopher://x", custom_models=[None, {"id": 3}])
        self.assertFalse(self.daemon.own_server()["connected"])

    def test_the_persons_limits_win_until_they_are_cleared(self):
        reports = {"data": [{"id": "m", "max_model_len": 8192, "max_tokens": 1024}]}
        listing = lambda _r: (200, {}, json.dumps(reports).encode())
        with OwnServer(models=listing) as server, OwnServer(models=listing) as other:
            self.connect(server)
            limits = lambda: (lambda model: (model.context_window, model.max_output_tokens, model.output_chosen))(self.daemon._custom_provider()[0])
            self.assertEqual(limits(), (8192, 1024, False))
            self.assertTrue(self.daemon.set_custom_model_options("m", 4096, 6000)[0])
            reports["data"][0]["max_model_len"] = 16384
            self.connect(server)
            self.daemon = self.start()  # after a restart too
            self.assertEqual(limits(), (4096, 6000, True))
            self.assertTrue(self.daemon.set_custom_model_options("m", 0, 0)[0])
            self.assertEqual(limits(), (16384, 1024, False))
            self.daemon.set_custom_model_options("m", 4096, 6000)
            self.connect(other)  # another server's model of that name is another model
            self.assertEqual(limits(), (16384, 1024, False))

    def test_limits_that_cannot_work_are_refused(self):
        with OwnServer() as server:
            self.connect(server)
            for context, answer, said in ((1, 0, "at least 2048"), (2**32 - 1, 0, "more tokens"), (0, 2**32 - 1, "more tokens")):
                ok, message = self.daemon.set_custom_model_options("test-chat", context, answer)
                self.assertEqual((ok, said in message), (False, True), message)
            self.assertFalse(self.daemon.set_custom_model_options("gone", 4096, 0)[0])
            self.daemon.config["custom_models"][0].update(context_window="odd", own_context_window=[], own_max_output_tokens=-1)
            row = self.daemon.own_server()["models"][0]
            self.assertEqual((row["context_window"], row["own_context_window"], row["own_max_output_tokens"]), (0, 0, 0))

    def test_tools_are_as_strict_as_for_other_hosted_models(self):
        """The agent treats only "on this machine" as local, whatever the server's address."""
        with OwnServer() as server:
            self.connect(server)
            self.assertNotEqual(self.daemon._custom_provider()[2], "on this machine")
            self.assertFalse(hasattr(self.daemon._custom_provider()[0], "hosted_search"))


if __name__ == "__main__":
    unittest.main()
