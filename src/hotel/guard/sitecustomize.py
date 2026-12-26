"""Keeps a test from reaching the app's live services.

hotel puts this folder on PYTHONPATH for every check it runs, and Python imports a module
named `sitecustomize` when it starts. So this runs inside every Python a check starts,
whichever Python that is, before any test code.

It refuses a connection to this Mac on a port the app's hotel.toml lists under `live_ports`
(the app's real, running services). A test has to use a stand-in. Each attempt is also
written to the file named by HOTEL_GUARD_LOG, because code under test often treats a refused
connection as "the service is down" and carries on: hotel fails the check from that file,
whatever the test itself made of it.

Plain old Python on purpose: an app may run its tests on a much older Python than hotel's.
"""
import errno
import os
import socket
import traceback

PORTS = frozenset(int(p) for p in os.environ.get("HOTEL_LIVE_PORTS", "").split(",") if p.strip().isdigit())
THIS_MAC = frozenset(("127.0.0.1", "localhost", "::1", "0.0.0.0", "::", "::ffff:127.0.0.1"))
LOG = os.environ.get("HOTEL_GUARD_LOG")
APP = os.environ.get("HOTEL_APP_ROOT")
HOST_AND_PORT = 2


def _live_port(address):
    """The port, if this address is one of the app's live services on this Mac."""
    if not isinstance(address, tuple) or len(address) < HOST_AND_PORT:
        return None  # a Unix socket's path, which has no port
    host, port = address[0], address[1]
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    return port if port in PORTS and str(host).lower() in THIS_MAC else None


def _caller():
    """The line of the app's own code that led here, as "chat.py:88"."""
    home = os.path.realpath(APP) + os.sep if APP else None
    for frame in reversed(traceback.extract_stack()):
        path = os.path.realpath(frame.filename)
        if home and path.startswith(home) and "site-packages" not in path:
            return f"{os.path.relpath(path, home)}:{frame.lineno}"
    return "code outside the app's folder"


def _note(port):
    """Write the attempt down for hotel, and give the words for the error."""
    where = _caller()
    if LOG:
        try:
            with open(LOG, "a") as log:
                log.write(f"port {port} from {where}\n")
        except OSError:
            pass
    return (
        f"hotel: a test reached for port {port} on this Mac ({where}). hotel.toml lists that "
        "port as a live service, so tests may not connect to it: use a stand-in."
    )


def _connect(self, address):
    port = _live_port(address)
    if port is not None:
        raise ConnectionRefusedError(errno.ECONNREFUSED, _note(port))
    return _REAL["connect"](self, address)


def _connect_ex(self, address):
    """connect_ex reports failure as a number and does not raise, so this does the same."""
    port = _live_port(address)
    if port is not None:
        _note(port)
        return errno.ECONNREFUSED
    return _REAL["connect_ex"](self, address)


_REAL = {"connect": socket.socket.connect, "connect_ex": socket.socket.connect_ex}
if PORTS:
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
