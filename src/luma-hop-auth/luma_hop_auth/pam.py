# SPDX-License-Identifier: Apache-2.0
"""Check a password with PAM without ever holding it in a Python str.

The password lives in a caller-owned bytearray. The conversation copies it into
memory from calloc, which libpam overwrites and frees (_pam_drop_reply); the
caller wipes the bytearray. Only PAM_PROMPT_ECHO_OFF is answered, once.
"""

from __future__ import annotations

import ctypes
import ctypes.util

PAM_SUCCESS = 0
PAM_CONV_ERR = 19
PAM_PROMPT_ECHO_OFF = 1
PAM_PROMPT_ECHO_ON = 2
PAM_ERROR_MSG = 3
PAM_TEXT_INFO = 4
PAM_TTY = 3
PAM_RHOST = 4
PAM_DISALLOW_NULL_AUTHTOK = 0x0001


class PamMessage(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class PamResponse(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_void_p), ("resp_retcode", ctypes.c_int)]


CONV_FUNC = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.POINTER(PamMessage)),
    ctypes.POINTER(ctypes.POINTER(PamResponse)), ctypes.c_void_p)


class PamConv(ctypes.Structure):
    _fields_ = [("conv", CONV_FUNC), ("appdata_ptr", ctypes.c_void_p)]


_libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
_libc.calloc.restype = ctypes.c_void_p
_libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
_libc.free.argtypes = [ctypes.c_void_p]
_libpam = None


def _pam():
    global _libpam
    if _libpam is None:
        lib = ctypes.CDLL(ctypes.util.find_library("pam") or "libpam.so.0")
        lib.pam_start.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(PamConv),
                                  ctypes.POINTER(ctypes.c_void_p)]
        lib.pam_set_item.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        lib.pam_authenticate.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.pam_acct_mgmt.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.pam_end.argtypes = [ctypes.c_void_p, ctypes.c_int]
        _libpam = lib
    return _libpam


def check_password(service: str, user: str, password: bytearray | memoryview) -> bool:
    """True when PAM ``service`` accepts ``password`` for ``user`` (auth + account)."""
    secret = memoryview(password)
    if len(secret) == 0 or b"\0" in secret:
        return False
    answered = [False]

    def conversation(count, messages, responses, _data):
        if count <= 0 or count > 32:
            return PAM_CONV_ERR
        replies = _libc.calloc(count, ctypes.sizeof(PamResponse))
        if not replies:
            return PAM_CONV_ERR
        array = ctypes.cast(replies, ctypes.POINTER(PamResponse))
        for i in range(count):
            style = messages[i].contents.msg_style
            if style == PAM_PROMPT_ECHO_OFF and not answered[0]:
                buffer = _libc.calloc(len(secret) + 1, 1)
                if not buffer:
                    _libc.free(replies)
                    return PAM_CONV_ERR
                ctypes.memmove(buffer, (ctypes.c_char * len(secret)).from_buffer(secret), len(secret))
                array[i].resp = buffer
                answered[0] = True
            elif style in (PAM_ERROR_MSG, PAM_TEXT_INFO):
                continue
            else:
                # A second password prompt, or anything visible, is refused.
                for j in range(i):
                    if array[j].resp:
                        ctypes.memset(array[j].resp, 0, len(secret))
                        _libc.free(array[j].resp)
                _libc.free(replies)
                return PAM_CONV_ERR
        responses[0] = array
        return PAM_SUCCESS

    callback = CONV_FUNC(conversation)
    conv = PamConv(callback, None)
    handle = ctypes.c_void_p()
    lib = _pam()
    status = lib.pam_start(service.encode(), user.encode(), ctypes.byref(conv), ctypes.byref(handle))
    if status != PAM_SUCCESS:
        return False
    try:
        lib.pam_set_item(handle, PAM_TTY, ctypes.c_char_p(b"luma-hop"))
        status = lib.pam_authenticate(handle, PAM_DISALLOW_NULL_AUTHTOK)
        if status == PAM_SUCCESS:
            status = lib.pam_acct_mgmt(handle, PAM_DISALLOW_NULL_AUTHTOK)
        return status == PAM_SUCCESS
    finally:
        lib.pam_end(handle, status)


def lock_memory(buffer: bytearray) -> None:
    """Keep a secret buffer out of swap (best effort)."""
    try:
        address = ctypes.addressof((ctypes.c_char * len(buffer)).from_buffer(buffer))
        _libc.mlock(ctypes.c_void_p(address), ctypes.c_size_t(len(buffer)))
    except (OSError, AttributeError, ValueError):
        pass


def wipe(buffer: bytearray) -> None:
    for i in range(len(buffer)):
        buffer[i] = 0
