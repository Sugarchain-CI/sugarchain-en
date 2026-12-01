"""Diagnostic-only fresh-token Darwin delivery FD. No check-based readiness."""
import ctypes
import os
import platform
import secrets
import selectors
import struct
import time


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


class NativeAPI:
    def __init__(self):
        require(platform.system() == 'Darwin', 'Darwin notification delivery required')
        require(ctypes.sizeof(ctypes.c_int) == 4, 'Unsupported notification token ABI')
        self.library = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        self.register = self.library.notify_register_file_descriptor
        self.register.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int), ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        self.register.restype = ctypes.c_uint32
        self.cancel = self.library.notify_cancel
        self.cancel.argtypes = [ctypes.c_int]
        self.cancel.restype = ctypes.c_uint32
        self.post = self.library.notify_post
        self.post.argtypes = [ctypes.c_char_p]
        self.post.restype = ctypes.c_uint32


class Delivery:
    def __init__(self, purpose, api=None):
        require(purpose in ('preflight', 'recording'), 'Unknown notification purpose')
        self.api = api if api is not None else NativeAPI()
        self.purpose = purpose
        self.name = 'org.sugarchain.diagnostic.' + purpose + '.' + secrets.token_hex(24)
        self.fd = ctypes.c_int(-1)
        self.token = ctypes.c_int(-1)
        self.selector = None
        self.registered = False
        self.cancel_attempted = False
        self.delivered = False
        code = self.api.register(self.name.encode('ascii'), ctypes.byref(self.fd), 0, ctypes.byref(self.token))
        # Failed-registration outputs are untrusted. Do not guess-close them.
        require(code == 0, 'Notification FD registration failed')
        self.registered = True
        try:
            require(self.fd.value >= 0 and self.token.value >= 0, 'Invalid notification FD/token')
            os.set_inheritable(self.fd.value, False)
            require(not os.get_inheritable(self.fd.value), 'Notification FD must not be inherited')
            os.set_blocking(self.fd.value, False)
            self.selector = selectors.DefaultSelector()
            self.selector.register(self.fd.value, selectors.EVENT_READ)
        except BaseException:
            self.close()
            raise

    def assert_empty(self):
        require(not self.cancel_attempted and self.selector is not None, 'Notification FD is closed')
        require(not self.selector.select(0), 'Unexpected prelaunch notification delivery')

    def wait(self, timeout, abort=None):
        require(not self.delivered and timeout > 0, 'Only one notification delivery admitted')
        deadline = time.monotonic() + timeout
        while True:
            if abort is not None:
                abort()
            remaining = deadline - time.monotonic()
            require(remaining > 0, 'Recording-start notification timeout')
            if not self.selector.select(min(.05, remaining)):
                continue
            try:
                raw = os.read(self.fd.value, 8)
            except BlockingIOError:
                continue
            require(len(raw) == 4, 'Notification EOF, short, or multiple delivery')
            require(struct.unpack('!I', raw)[0] == self.token.value, 'Unexpected notification token')
            require(not self.selector.select(0), 'Duplicate notification delivery')
            self.delivered = True
            return {'token': self.token.value, 'received_utc_ns': time.time_ns(),
                    'received_monotonic_ns': time.monotonic_ns(), 'wire_bytes': 4}

    def post_preflight(self):
        require(self.purpose == 'preflight', 'Actual recording acknowledgement must never be self-posted')
        require(self.api.post(self.name.encode('ascii')) == 0, 'Notification preflight post failed')

    def close(self):
        if self.cancel_attempted or not self.registered:
            return
        self.cancel_attempted = True
        try:
            if self.selector is not None:
                try:
                    self.selector.unregister(self.fd.value)
                finally:
                    self.selector.close()
                    self.selector = None
        finally:
            # libnotify owns closing the fresh FD when its sole token is canceled.
            # Never os.close this number after cancel (descriptor reuse hazard).
            require(self.api.cancel(self.token.value) == 0, 'Notification cancellation failed; no guessed FD close')


def qualify_native(api=None):
    delivery = Delivery('preflight', api)
    started = time.monotonic_ns()
    try:
        delivery.assert_empty()
        delivery.post_preflight()
        value = delivery.wait(5)
    finally:
        delivery.close()
    return {'status': 'passed', 'method': 'fresh-FD-delivery-network-order-token',
            'probe_nonce': delivery.name, 'separate_from_recording_nonce': True,
            'cancel_status': 0, 'elapsed_ns': time.monotonic_ns() - started, **value}
