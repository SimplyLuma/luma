# SPDX-License-Identifier: Apache-2.0
"""A user-configured OpenAI-compatible model endpoint."""
from __future__ import annotations

import json
import urllib.error
import urllib.request


class EndpointError(RuntimeError):
    pass


def _secret():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret
    schema = Secret.Schema.new("org.projectluma.Ari.OpenAIEndpoint", Secret.SchemaFlags.NONE,
                               {"service": Secret.SchemaAttributeType.STRING})
    return Secret, schema


def load_key() -> str:
    try:
        Secret, schema = _secret()
        return Secret.password_lookup_sync(schema, {"service": "custom"}, None) or ""
    except Exception:
        return ""


def store_key(key: str) -> None:
    Secret, schema = _secret()
    if not Secret.password_store_sync(schema, {"service": "custom"}, Secret.COLLECTION_DEFAULT,
                                      "Custom OpenAI-compatible endpoint key for Ari", key, None):
        raise EndpointError("The keyring didn't accept the key.")


def forget_key() -> None:
    try:
        Secret, schema = _secret()
        Secret.password_clear_sync(schema, {"service": "custom"}, None)
    except Exception:
        pass


def _request(base_url: str, path: str, key: str) -> dict:
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(base_url.rstrip("/") + path, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise EndpointError("That endpoint didn't accept the API key.") from error
        raise EndpointError(f"The endpoint answered with an error ({error.code}).") from error
    except (OSError, ValueError) as error:
        raise EndpointError("The custom endpoint couldn't be reached. Check its address and connection.") from error


def normalise_url(value: str) -> str:
    value = value.strip().rstrip("/")
    if value.endswith("/chat/completions"):
        value = value[:-len("/chat/completions")].rstrip("/")
    if value.endswith("/v1"):
        return value
    return value + "/v1"


def catalogue(base_url: str, key: str) -> list[dict]:
    rows = _request(normalise_url(base_url), "/models", key).get("data") or []
    return [{"id": row["id"], "name": row.get("name") or row["id"]}
            for row in rows if isinstance(row, dict) and row.get("id")]


def check(base_url: str, key: str) -> list[dict]:
    models = catalogue(base_url, key)
    if not models:
        raise EndpointError("The endpoint returned no models.")
    return models
