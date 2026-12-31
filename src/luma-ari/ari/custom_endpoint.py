# SPDX-License-Identifier: Apache-2.0
"""A model server the person runs or rents, spoken to with the OpenAI protocol.

Ollama, LM Studio, llama.cpp, vLLM and hosted services all answer it. The
address and the optional key come from the person, so this module owns the
rules for reaching a server nobody vetted:

- plain http only to this computer or a private network address, decided from
  the address of the connection itself, never from the name;
- no redirects and no proxy: the key and the chat go to that server or nowhere;
- a server outside the home network needs the person's agreement first;
- the key is kept in the keyring under the server it was entered for, so a new
  address never receives the old key;
- replies are bounded in size and time, and errors never carry the key.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

CONNECT_TIMEOUT = 10
LIST_TIMEOUT = 20            # between two pieces of the model list
LIST_DEADLINE = 40           # for all of it
CHAT_TIMEOUT = 300           # a large model may load for minutes before its first word
MAX_LIST_BYTES = 4 * 1024 * 1024
MAX_MODELS = 300
MAX_NAME = 200
MAX_TOKENS = 16_777_216
LOCAL_NETWORKS = tuple(ipaddress.ip_network(value) for value in (
    "127.0.0.0/8", "::1/128",                          # this computer
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",   # RFC 1918
    "fc00::/7", "169.254.0.0/16", "fe80::/10"))        # ULA and link-local
SUFFIXES = ("/chat/completions", "/completions", "/models")

PLAIN_REFUSED = ("That address would send your chats and key over the internet without encryption. "
                 "Use an https:// address. http:// works only for this computer and your home network.")
REDIRECTED = "That server sends Ari on to another address. Enter the final address instead, so your key stays with one server."
OUTSIDE = "This server is outside your home network. Open Your own server in Ari's Models and add it again to allow that."
UNREACHABLE = "The server couldn't be reached. Check that it's running, and check its address."
STATUS_MESSAGES = {
    401: "Your server didn't accept the key. Check it in Ari's Models settings.",
    402: "Your server says the account has no credit left.",
    403: "Your server refused this request.",
    404: "Your server doesn't have that model any more. Choose another in Ari's Models settings.",
    408: "The model took too long to answer.",
    429: "Your server is busy. Try again in a moment.",
}


class EndpointError(RuntimeError):
    pass


# ── The address ────────────────────────────────────────────────────────────

def is_local(address: str) -> bool:
    """Whether an IP address is this computer or a private network."""
    try:
        value = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    value = getattr(value, "ipv4_mapped", None) or value
    return any(value.version == network.version and value in network for network in LOCAL_NETWORKS)


def _resolve(host: str, port: int) -> list[tuple]:
    try:
        return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise EndpointError(UNREACHABLE) from error


def _split(value: str):
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError as error:
        raise EndpointError("That doesn't look like a server address.") from error
    if parts.scheme not in ("http", "https"):
        raise EndpointError("Enter an address that starts with http:// or https://.")
    if "@" in parts.netloc:
        raise EndpointError("Leave the name and password out of the address. A key goes in its own field.")
    if not host or not re.fullmatch(r"[\w.\-:%]+", host):
        raise EndpointError("That doesn't look like a server address.")
    return parts, host, port


def normalise_url(value: str) -> str:
    """The API's base address, from whatever form of it the person has at hand."""
    value = value.strip()
    if not value or len(value) > 2000 or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        raise EndpointError("Enter the server's address, like localhost:11434.")
    bare = "://" not in value
    parts, host, port = _split("http://" + value if bare else value)
    scheme = parts.scheme
    if bare and (port == 443 or not all(is_local(info[4][0]) for info in _resolve(host, port or 80))):
        scheme = "https"  # a plain name on the internet means its encrypted address
    if host == "0.0.0.0":  # what servers print when they listen everywhere
        host = "127.0.0.1"
    path = parts.path.rstrip("/")
    whole = next((suffix for suffix in SUFFIXES if path.endswith(suffix)), "")
    path = path[:-len(whole)].rstrip("/") if whole else path
    if not path.endswith("/v1") and not (whole and path):
        path += "/v1"
    netloc = f"[{host}]" if ":" in host else host
    return f"{scheme}://{netloc}{f':{port}' if port else ''}{path}"


def origin(url: str) -> str:
    """What a key belongs to: scheme, name and port."""
    parts, host, port = _split(url)
    return f"{parts.scheme}://{host}:{port or (443 if parts.scheme == 'https' else 80)}"


def display_host(url: str) -> str:
    try:
        return _split(url)[1]
    except EndpointError:
        return ""


# ── The key ────────────────────────────────────────────────────────────────

def _secret():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret
    schema = Secret.Schema.new("org.projectluma.Ari.OpenAIEndpoint", Secret.SchemaFlags.NONE,
                               {"service": Secret.SchemaAttributeType.STRING,
                                "origin": Secret.SchemaAttributeType.STRING})
    return Secret, schema


def load_key(url: str) -> str:
    """The key entered for this server; nothing for any other address."""
    try:
        Secret, schema = _secret()
        return Secret.password_lookup_sync(schema, {"service": "custom", "origin": origin(url)}, None) or ""
    except Exception:  # no keyring, or it is locked
        return ""


def store_key(url: str, key: str) -> None:
    try:
        Secret, schema = _secret()
        stored = Secret.password_store_sync(schema, {"service": "custom", "origin": origin(url)},
                                            Secret.COLLECTION_DEFAULT, "Key for your own server in Ari", key, None)
    except Exception:
        stored = False
    if not stored:
        raise EndpointError("The keyring didn't accept the key.")


def forget_key() -> bool:
    """Remove the key of every address. False when the keyring couldn't be asked."""
    try:
        Secret, schema = _secret()
        Secret.password_clear_sync(schema, {"service": "custom"}, None)
        return True
    except Exception:
        return False


def check_key(key: str) -> str:
    key = key.strip()
    # http.client names the header it refuses, key and all: refuse it here first.
    if len(key) > 4096 or not re.fullmatch(r"[\x21-\x7e]*", key):
        raise EndpointError("That key has a space or a character keys can't have. Copy it again.")
    return key


# ── The connection ─────────────────────────────────────────────────────────

def _dial(host: str, port: int, *, encrypted: bool, allow_remote: bool, timeout: float) -> socket.socket:
    """Connect only where the rules allow, and check the peer once connected."""
    found = _resolve(host, port)
    usable = [info for info in found if encrypted and allow_remote or is_local(info[4][0])]
    if not usable:
        raise EndpointError(OUTSIDE if encrypted else PLAIN_REFUSED)
    failure = None
    for family, kind, protocol, _name, address in usable:
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(CONNECT_TIMEOUT)
            sock.connect(address)
            if not is_local(sock.getpeername()[0]) and not (encrypted and allow_remote):
                raise EndpointError(OUTSIDE if encrypted else PLAIN_REFUSED)
            sock.settimeout(timeout)
            return sock
        except BaseException as error:
            sock.close()
            if not isinstance(error, OSError):
                raise
            failure = error
    raise failure


class _Plain(http.client.HTTPConnection):
    allow_remote = False

    def connect(self) -> None:
        self.sock = _dial(self.host, self.port, encrypted=False, allow_remote=False, timeout=self.timeout)


class _Encrypted(http.client.HTTPSConnection):
    allow_remote = False

    def connect(self) -> None:
        sock = _dial(self.host, self.port, encrypted=True, allow_remote=self.allow_remote, timeout=self.timeout)
        try:
            self.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


class Reply:
    """An open answer and where it came from."""

    def __init__(self, connection, response, local: bool) -> None:
        self.connection, self.response, self.local = connection, response, local
        self.status = response.status

    def readline(self, limit: int) -> bytes:
        return self.response.readline(limit)

    def body(self, limit: int, seconds: float) -> bytes:
        """The whole answer, refusing one that is too large or never ends."""
        deadline, pieces, size = time.monotonic() + seconds, [], 0
        while piece := self.response.read1(65536):
            size += len(piece)
            if size > limit:
                raise EndpointError("The server's answer is too large.")
            if time.monotonic() > deadline:
                raise EndpointError("The server took too long to answer.")
            pieces.append(piece)
        return b"".join(pieces)

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self.response.close()
        self.connection.close()


def send(url: str, path: str, key: str, body: bytes | None = None, *, allow_remote: bool,
         timeout: float = LIST_TIMEOUT) -> Reply:
    """One request to the person's server. Raises EndpointError in plain words."""
    parts, host, port = _split(url)
    connection = (_Encrypted if parts.scheme == "https" else _Plain)(host, port, timeout=timeout)
    connection.allow_remote = allow_remote
    headers = {"Accept": "application/json" if body is None else "text/event-stream"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if key:
        headers["Authorization"] = f"Bearer {check_key(key)}"
    try:
        connection.request("POST" if body is not None else "GET", parts.path + path, body, headers)
        local = is_local(connection.sock.getpeername()[0])
        response = connection.getresponse()
        if 300 <= response.status < 400:
            raise EndpointError(REDIRECTED)
        return Reply(connection, response, local)
    except ssl.SSLCertVerificationError as error:
        connection.close()
        raise EndpointError("The server's certificate can't be trusted, so Ari didn't connect.") from error
    except TimeoutError as error:
        connection.close()
        raise EndpointError("The server took too long to answer.") from error
    except (OSError, ValueError, http.client.HTTPException) as error:
        connection.close()
        raise EndpointError(UNREACHABLE) from error
    except BaseException:
        connection.close()
        raise


# ── Its models ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Found:
    models: list[dict]
    local: bool


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def token_limit(value) -> int:
    """A number of tokens from a server or the settings; 0 when it isn't one."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) < 10:
        value = int(value)
    return value if type(value) is int and 0 < value <= MAX_TOKENS else 0


def first_limit(*values) -> int:
    return next((limit for limit in map(token_limit, values) if limit), 0)


def parse_models(value) -> list[dict]:
    rows = value if isinstance(value, list) else (value.get("data") or value.get("models")) if isinstance(value, dict) else None
    found, seen = [], set()
    for row in rows if isinstance(rows, list) else []:
        identity = (row.get("id") or row.get("model")) if isinstance(row, dict) else None
        if (not isinstance(identity, str) or not identity.strip() or len(identity) > MAX_NAME
                or not identity.isprintable() or identity in seen):
            continue
        name = row.get("name")
        name = name.strip()[:MAX_NAME] if isinstance(name, str) and name.strip() and name.isprintable() else identity
        seen.add(identity)
        meta, top = _dict(row.get("meta")), _dict(row.get("top_provider"))
        # The context the server runs with, before the one the model could have: LM Studio's loaded length
        # and llama.cpp's n_ctx. llama.cpp's n_ctx_train is only what the model was trained for.
        context = first_limit(row.get("loaded_context_length"), meta.get("n_ctx"), top.get("context_length"),
                              *map(row.get, ("context_length", "max_context_length", "max_model_len", "context_window",
                                             "context")))
        output = first_limit(top.get("max_completion_tokens"),
                             *map(row.get, ("max_output_tokens", "max_completion_tokens", "max_tokens")))
        found.append({"id": identity, "name": name, "context_window": context, "max_output_tokens": output})
        if len(found) == MAX_MODELS:
            break
    # Models that only index text can't chat; list them after the ones that can.
    return sorted(found, key=lambda model: "embed" in model["id"].lower())


def discover(url: str, key: str) -> Found:
    """The server's models, and whether it is on this computer or home network."""
    with send(url, "/models", key, allow_remote=True) as reply:
        if reply.status in (401, 403):
            raise EndpointError("The server didn't accept that key. Check it and try again." if key else
                                "This server needs a key. Enter it and try again.")
        if reply.status == 404:
            raise EndpointError("There's a server at that address, but it doesn't list any models there.")
        if reply.status != 200:
            raise EndpointError(f"The server answered with an error ({reply.status}).")
        try:
            value = json.loads(reply.body(MAX_LIST_BYTES, LIST_DEADLINE))
        except (ValueError, RecursionError) as error:
            raise EndpointError("The server answered, but not in a way Ari understands.") from error
        except (OSError, http.client.HTTPException) as error:
            raise EndpointError(UNREACHABLE) from error
        found = parse_models(value)
        if not found:
            raise EndpointError("The server has no models yet. Add one there, then connect again.")
        return Found(found, reply.local)
