"""The guard that every check's Python loads: it refuses a test's connection to a live port
and writes the attempt down. Each test runs a real Python with the guard on its path, against
a real listening server that counts who reached it."""

import os
import socket
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from hotel.runner import GUARD_DIR

OLD_PYTHON = "/usr/bin/python3"  # the Mac's own, far older than hotel's: apps run their tests on it


class Listener:
    """A stand-in for a live service: it accepts connections and counts them."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.reached = 0
        self.open = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.open:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            self.reached += 1
            conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok")
            conn.close()

    def close(self):
        self.open = False
        self.sock.close()


@pytest.fixture
def live():
    listener = Listener()
    yield listener
    listener.close()


def run(tmp_path, code, ports, python=sys.executable):
    """Run `code` as the app's test file, with the guard loaded and `ports` listed as live."""
    (tmp_path / "probe.py").write_text(textwrap.dedent(code))
    env = {
        "PATH": os.environ["PATH"], "PYTHONPATH": str(GUARD_DIR), "HOTEL_APP_ROOT": str(tmp_path),
        "HOTEL_LIVE_PORTS": ",".join(str(port) for port in ports), "HOTEL_GUARD_LOG": str(tmp_path / "reached"),
    }
    done = subprocess.run([python, "probe.py"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    log = tmp_path / "reached"
    return done, log.read_text().splitlines() if log.exists() else []


def test_a_connection_to_a_live_port_is_refused_and_written_down(tmp_path, live):
    done, reached = run(tmp_path, f"""
        import socket
        try:
            socket.create_connection(("127.0.0.1", {live.port}), timeout=5)
        except ConnectionRefusedError as error:
            print("refused:", error)
    """, [live.port])
    assert f"hotel: a test reached for port {live.port} on this Mac (probe.py:4)" in done.stdout
    assert "use a stand-in" in done.stdout
    assert reached == [f"port {live.port} from probe.py:4"]
    assert live.reached == 0   # nothing got through to the service


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "0.0.0.0"])
def test_every_name_for_this_mac_counts(tmp_path, live, host):
    done, reached = run(tmp_path, f"""
        import urllib.request
        try:
            urllib.request.urlopen("http://{host}:{live.port}/health", timeout=5)
        except OSError as error:      # what code that calls a service usually catches
            print("the service looked down")
    """, [live.port])
    assert "the service looked down" in done.stdout
    assert reached and all(line == f"port {live.port} from probe.py:4" for line in reached)
    assert live.reached == 0


def test_a_port_that_is_not_listed_is_reached_as_usual(tmp_path, live):
    done, reached = run(tmp_path, f"""
        import urllib.request
        print(urllib.request.urlopen("http://127.0.0.1:{live.port}/", timeout=5).read().decode())
    """, [live.port + 1])
    assert done.stdout.strip() == "ok", done.stderr
    assert reached == [] and live.reached == 1


def test_with_no_ports_listed_nothing_is_changed(tmp_path, live):
    done, reached = run(tmp_path, f"""
        import socket
        socket.create_connection(("127.0.0.1", {live.port}), timeout=5).close()
        print(type(socket.socket.connect).__name__)
    """, [])
    assert done.stdout.strip() == "method_descriptor", done.stderr   # Python's own, not the guard's function
    assert reached == [] and live.reached == 1


def test_a_probe_that_reports_failure_as_a_number_gets_a_number(tmp_path, live):
    done, reached = run(tmp_path, f"""
        import errno, socket
        print(socket.socket().connect_ex(("127.0.0.1", {live.port})) == errno.ECONNREFUSED)
    """, [live.port])
    assert done.stdout.strip() == "True", done.stderr
    assert reached == [f"port {live.port} from probe.py:3"] and live.reached == 0


def test_code_that_waits_on_many_connections_at_once_is_stopped_too(tmp_path, live):
    done, reached = run(tmp_path, f"""
        import asyncio
        async def main():
            try:
                await asyncio.open_connection("127.0.0.1", {live.port})
            except ConnectionRefusedError:
                print("refused")
        asyncio.run(main())
    """, [live.port])
    assert done.stdout.strip() == "refused", done.stderr
    assert reached and live.reached == 0


def test_a_socket_that_is_a_file_on_disk_is_left_alone(tmp_path):
    done, reached = run(tmp_path, """
        import socket
        try:
            socket.socket(socket.AF_UNIX).connect("no-such-socket")
        except FileNotFoundError:
            print("an ordinary error")
    """, [8001])
    assert done.stdout.strip() == "an ordinary error", done.stderr
    assert reached == []


def test_the_caller_is_the_apps_own_line_not_the_library_under_it(tmp_path, live):
    (tmp_path / "client.py").write_text(textwrap.dedent(f"""
        import urllib.request
        def ask():
            return urllib.request.urlopen("http://127.0.0.1:{live.port}/", timeout=5)
    """))
    _, reached = run(tmp_path, """
        import client
        try:
            client.ask()
        except OSError:
            pass
    """, [live.port])
    assert reached == [f"port {live.port} from client.py:4"]


@pytest.mark.skipif(not Path(OLD_PYTHON).exists(), reason="this machine has no system Python")
def test_it_works_on_the_macs_own_older_python(tmp_path, live):
    done, reached = run(tmp_path, f"""
        import socket, sys
        try:
            socket.create_connection(("127.0.0.1", {live.port}), timeout=5)
        except ConnectionRefusedError:
            print("refused on", sys.version_info[:2])
    """, [live.port], python=OLD_PYTHON)
    assert "refused on" in done.stdout, done.stderr
    assert reached == [f"port {live.port} from probe.py:4"] and live.reached == 0


@pytest.mark.parametrize("host", ["127.1", "0", "127.0.0.2", "LOCALHOST", "app.localhost"])
def test_other_spellings_of_this_machine_count_even_without_a_lookup(tmp_path, live, host):
    # socket.connect() given a host as text does no lookup that would tidy it first
    done, reached = run(tmp_path, f"""
        import socket
        try:
            socket.socket().connect(("{host}", {live.port}))
        except OSError as error:
            print("refused" if "hotel:" in str(error) else f"other: {{error}}")
    """, [live.port])
    assert done.stdout.strip() == "refused", done.stdout + done.stderr
    assert reached and live.reached == 0


@pytest.mark.parametrize("host", ["::1", "0:0:0:0:0:0:0:1", "::", "::ffff:127.0.0.1"])
def test_the_ipv6_spellings_count_too(tmp_path, host):
    done, reached = run(tmp_path, f"""
        import socket
        try:
            socket.socket(socket.AF_INET6).connect(("{host}", 8001))
        except OSError as error:
            print("refused" if "hotel:" in str(error) else f"other: {{error}}")
    """, [8001])
    assert done.stdout.strip() == "refused", done.stdout + done.stderr
    assert reached == ["port 8001 from probe.py:4"]


def test_an_address_somewhere_else_is_not_this_machine(tmp_path):
    done, reached = run(tmp_path, """
        import sitecustomize
        print([sitecustomize._this_machine(host) for host in ("192.168.1.20", "10.0.0.1", "example.com", "2001:db8::1")])
    """, [8001])
    assert done.stdout.strip() == "[False, False, False, False]", done.stderr
    assert reached == []


def test_only_the_kind_of_connection_services_answer_on_is_refused(tmp_path, live):
    done, reached = run(tmp_path, f"""
        import socket
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.connect(("127.0.0.1", {live.port}))     # UDP: sets where to send, reaches nothing
        print("left alone")
    """, [live.port])
    assert done.stdout.strip() == "left alone", done.stderr
    assert reached == []


def test_a_startup_file_the_apps_python_already_had_still_runs(tmp_path, live):
    (tmp_path / "theirs").mkdir()
    (tmp_path / "theirs" / "sitecustomize.py").write_text("import builtins\nbuiltins.THEIRS_RAN = True\n")
    (tmp_path / "probe.py").write_text(textwrap.dedent(f"""
        import builtins, socket
        print(getattr(builtins, "THEIRS_RAN", False), socket.socket().connect_ex(("127.0.0.1", {live.port})) != 0)
    """))
    env = {
        "PATH": os.environ["PATH"], "PYTHONPATH": os.pathsep.join([str(GUARD_DIR), str(tmp_path / "theirs")]),
        "HOTEL_LIVE_PORTS": str(live.port), "HOTEL_APP_ROOT": str(tmp_path),
    }
    done = subprocess.run([sys.executable, "probe.py"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "True True", done.stderr   # theirs ran, and the guard still refused
    assert live.reached == 0


@pytest.mark.parametrize("host", [
    "localhost.", "１２７.0.0.1", "127。0。0。1", "ｌｏｃａｌｈｏｓｔ", "local\u00adhost", "127.0.0.\u200b1", bytearray(b"127.0.0.1"),
])
def test_spellings_only_a_name_lookup_would_tidy_count_too(tmp_path, host):
    done, reached = run(tmp_path, f"""
        import sitecustomize
        print(sitecustomize._this_machine({host!r}))
    """, [8001])
    assert done.stdout.strip() == "True", done.stderr


def test_two_copies_of_the_guard_on_the_path_do_not_run_each_other_in_circles(tmp_path, live):
    import shutil
    shutil.copytree(GUARD_DIR, tmp_path / "second-copy")
    (tmp_path / "theirs" / "sitecustomize").mkdir(parents=True)
    (tmp_path / "theirs" / "sitecustomize" / "__init__.py").write_text("import builtins\nbuiltins.THEIRS_RAN = True\n")
    (tmp_path / "probe.py").write_text(textwrap.dedent(f"""
        import builtins, socket
        print(getattr(builtins, "THEIRS_RAN", False), socket.socket().connect_ex(("127.0.0.1", {live.port})) != 0)
    """))
    env = {
        "PATH": os.environ["PATH"], "HOTEL_LIVE_PORTS": str(live.port), "HOTEL_APP_ROOT": str(tmp_path),
        "HOTEL_GUARD_LOG": os.pathsep.join([str(tmp_path / "inner.reached"), str(tmp_path / "outer.reached")]),
        "PYTHONPATH": os.pathsep.join([str(tmp_path / "second-copy"), str(GUARD_DIR), str(tmp_path / "theirs")]),
    }
    done = subprocess.run([sys.executable, "probe.py"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert done.stderr == "" and done.stdout.strip() == "True True"   # no error at start-up; theirs (a package) ran
    assert (tmp_path / "inner.reached").read_text() == (tmp_path / "outer.reached").read_text() == "port %d from probe.py:3\n" % live.port


def test_a_port_given_as_something_that_counts_as_a_number_is_still_the_port(tmp_path, live):
    done, reached = run(tmp_path, f"""
        import socket
        class Port:
            def __index__(self):
                return {live.port}
        print(socket.socket().connect_ex(("127.0.0.1", Port())) != 0)
    """, [live.port])
    assert done.stdout.strip() == "True", done.stderr
    assert reached and live.reached == 0


def test_a_startup_folder_that_imports_its_own_files_still_works(tmp_path, live):
    (tmp_path / "theirs" / "sitecustomize").mkdir(parents=True)
    (tmp_path / "theirs" / "sitecustomize" / "helper.py").write_text("import builtins\nbuiltins.HELPER_RAN = True\n")
    (tmp_path / "theirs" / "sitecustomize" / "__init__.py").write_text("from . import helper\n")
    (tmp_path / "probe.py").write_text(textwrap.dedent(f"""
        import builtins, socket
        print(getattr(builtins, "HELPER_RAN", False), socket.socket().connect_ex(("127.0.0.1", {live.port})) != 0)
    """))
    for python in (sys.executable, "/usr/bin/python3"):
        env = {
            "PATH": os.environ["PATH"], "HOTEL_LIVE_PORTS": str(live.port), "HOTEL_APP_ROOT": str(tmp_path),
            "PYTHONPATH": os.pathsep.join([str(GUARD_DIR), str(tmp_path / "theirs")]),
        }
        done = subprocess.run([python, "probe.py"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        assert (done.stdout.strip(), done.stderr) == ("True True", ""), python
