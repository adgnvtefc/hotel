"""Keeps a test from reaching the app's live services.

hotel puts this folder on PYTHONPATH for every check it runs, and Python imports a module
named `sitecustomize` when it starts. So this runs inside every Python a check starts,
whichever Python that is, before any test code.

It refuses a connection to this Mac on a port the app's hotel.toml lists under `live_ports`
(the app's real, running services). A test has to use a stand-in. Each attempt is also
written to the file named by HOTEL_GUARD_LOG, because code under test often treats a refused
connection as "the service is down" and carries on: hotel fails the check from that file,
whatever the test itself made of it.

Only connections of the kind services answer on (TCP) are refused, and only to this
machine under one of its own names: localhost, 127.x.x.x, 0.0.0.0, or the same in IPv6,
however the address is spelled.

Plain old Python on purpose: an app may run its tests on a much older Python than hotel's.
"""
import errno
import importlib.util
import operator
import os
import socket
import sys
import traceback
import unicodedata

PORTS = frozenset(int(p) for p in os.environ.get("HOTEL_LIVE_PORTS", "").split(",") if p.strip().isdigit())
LOGS = [path for path in os.environ.get("HOTEL_GUARD_LOG", "").split(os.pathsep) if path]  # a run inside a run: both are told
APP = os.environ.get("HOTEL_APP_ROOT")
ME = os.path.realpath(__file__)
HOST_AND_PORT = 2
LOOPBACK = 127                      # every IPv4 address that starts with this is this machine
V4_IN_V6 = b"\0" * 10 + b"\xff\xff"  # how an IPv6 address begins when it carries an IPv4 one
V6_HERE = (b"\0" * 16, b"\0" * 15 + b"\x01")  # "::" (any address of this machine) and "::1"


def _this_machine(host):
    """Whether a host, as given to connect(), is this machine under one of its own names."""
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    host = str(host).split("%")[0]
    try:
        host = host.encode("idna").decode("ascii")  # as a lookup reads it: full-width "１２７", other dots, hidden characters
    except UnicodeError:
        host = unicodedata.normalize("NFKC", host)
    host = host.lower().rstrip(".")  # "localhost." is localhost
    if host in ("", "localhost") or host.endswith(".localhost"):
        return True
    try:
        packed = socket.inet_aton(host)  # also reads short forms such as "127.1" and "0"
    except (OSError, ValueError):
        try:
            packed = socket.inet_pton(socket.AF_INET6, host)
        except (OSError, ValueError):
            return False  # some other name: where it leads is not known here
        if packed in V6_HERE:
            return True
        if not packed.startswith(V4_IN_V6):
            return False
        packed = packed[len(V4_IN_V6):]
    return packed[0] == LOOPBACK or not any(packed)


def _live_port(sock, address):
    """The port, if this is a TCP connection to one of the app's live services on this machine."""
    if sock.type != socket.SOCK_STREAM or not isinstance(address, tuple) or len(address) < HOST_AND_PORT:
        return None  # not TCP, or a Unix socket's path, which has no port
    try:
        port = operator.index(address[1])  # anything connect() itself would take as a number
    except TypeError:
        return None
    return port if port in PORTS and _this_machine(address[0]) else None


def _caller():
    """The line of the app's own code that led here, as "chat.py:88"."""
    home = os.path.realpath(APP) + os.sep if APP else None
    for frame in reversed(traceback.extract_stack()):
        path = os.path.realpath(frame.filename)
        if home and path.startswith(home) and "site-packages" not in path and path != ME:
            return f"{os.path.relpath(path, home)}:{frame.lineno}"
    return "code outside the app's folder"


def _note(port):
    """Write the attempt down for hotel, and give the words for the error."""
    where = _caller()
    for path in LOGS:
        try:
            with open(path, "a") as log:
                log.write(f"port {port} from {where}\n")
        except OSError:
            pass
    return (
        f"hotel: a test reached for port {port} on this Mac ({where}). hotel.toml lists that "
        "port as a live service, so tests may not connect to it: use a stand-in."
    )


def _connect(self, address):
    port = _live_port(self, address)
    if port is not None:
        raise ConnectionRefusedError(errno.ECONNREFUSED, _note(port))
    return _REAL["connect"](self, address)


def _connect_ex(self, address):
    """connect_ex reports failure as a number and does not raise, so this does the same."""
    port = _live_port(self, address)
    if port is not None:
        _note(port)
        return errno.ECONNREFUSED
    return _REAL["connect_ex"](self, address)


def _run_the_next_one():
    """Python loads one module named sitecustomize. If the app's Python has its own, this
    one is in front of it, so load that one too, in this one's place and as Python would
    have (a folder of that name included). A second copy of this guard further along the
    path (hotel run from inside a hotel run) is stepped over, not run in circles."""
    done = sys.__dict__.setdefault("_hotel_guard_ran", set())
    done.add(os.path.dirname(os.path.abspath(__file__)))
    for folder in sys.path:
        folder = os.path.abspath(folder or os.getcwd())
        package = os.path.join(folder, "sitecustomize")
        for other, parts in ((os.path.join(folder, "sitecustomize.py"), None), (os.path.join(package, "__init__.py"), [package])):
            if folder in done or not os.path.isfile(other):
                continue
            done.add(folder)
            spec = importlib.util.spec_from_file_location("sitecustomize", other, submodule_search_locations=parts)
            theirs = importlib.util.module_from_spec(spec)
            sys.modules["sitecustomize"] = theirs
            spec.loader.exec_module(theirs)
            return


if PORTS and not getattr(sys, "_hotel_guard_on", False):
    sys._hotel_guard_on = True
    _REAL = {"connect": socket.socket.connect, "connect_ex": socket.socket.connect_ex}
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
_run_the_next_one()
