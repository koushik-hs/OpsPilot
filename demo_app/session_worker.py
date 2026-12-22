"""Keep a fixed batch of PostgreSQL sessions in a detached process."""

import argparse
import errno
import select
import socket
import time
from contextlib import ExitStack

import psycopg


CONTROL_ADDRESS = "\0catalog-session-worker"
SESSION_COUNT = 5


def hold(*, in_transaction=False):
    # An abstract Unix socket has a single owner and disappears when the process exits.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control, ExitStack() as cleanup:
        try:
            control.bind(CONTROL_ADDRESS)
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return 0
            raise
        control.listen()

        sessions = {}
        deadline = time.monotonic() + 8
        for _ in range(SESSION_COUNT):
            # Retry only initial acquisition if an in-flight API request still has a slot.
            while True:
                try:
                    session = psycopg.connect(connect_timeout=2, autocommit=True)
                    break
                except psycopg.OperationalError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            cleanup.callback(session.close)
            if in_transaction:
                session.execute("BEGIN")
            sessions[session.fileno()] = session

        while sessions:
            readable, _, _ = select.select([control, *sessions], [], [])
            for fd in sessions.keys() & readable:
                # Idle sessions have no pending results or subscriptions. If the server
                # sends data or closes a socket, drop that session without replacing it.
                sessions.pop(fd).close()

            if control in readable:
                client, _ = control.accept()
                with client:
                    client.settimeout(2)
                    try:
                        command = client.recv(16)
                        if command == b"stop":
                            cleanup.close()
                            sessions.clear()
                            client.sendall(b"ok")
                            return 0
                        if command == b"status":
                            client.sendall(str(len(sessions)).encode("ascii"))
                    except (BrokenPipeError, ConnectionResetError, TimeoutError):
                        pass
    return 0


def query(command):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(12)
        try:
            client.connect(CONTROL_ADDRESS)
            client.sendall(command.encode("ascii"))
            response = client.recv(16).decode("ascii")
        except (ConnectionRefusedError, ConnectionResetError, BrokenPipeError):
            response = ""
    if command == "stop":
        return 0 if response in ("ok", "") else 1
    if not response.isdecimal():
        return 1
    print(response)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("hold", "hold-transactions", "status", "stop"))
    action = parser.parse_args().action
    if action in ("hold", "hold-transactions"):
        raise SystemExit(hold(in_transaction=action == "hold-transactions"))
    raise SystemExit(query(action))
