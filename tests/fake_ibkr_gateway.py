"""Minimal loopback TWS handshake; deliberately withhold request completion."""

import socket
import struct
import threading


class SilentGateway:
    def __init__(self, *, partial=False):
        self.partial = partial
        self.requests = []
        self.disconnected = threading.Event()
        self.stopped = threading.Event()
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.listener.listen()
        self.listener.settimeout(0.1)
        self.peer = None
        self.error = None
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _read(self, count):
        data = b""
        while len(data) < count and not self.stopped.is_set():
            try:
                chunk = self.peer.recv(count - len(data))
            except socket.timeout:
                continue
            if not chunk:
                self.disconnected.set()
                raise EOFError
            data += chunk
        if len(data) != count:
            raise EOFError
        return data

    def _send(self, *fields):
        payload = ("\0".join(map(str, fields)) + "\0").encode()
        self.peer.sendall(struct.pack("!I", len(payload)) + payload)

    def _serve(self):
        try:
            while not self.stopped.is_set():
                try:
                    self.peer, _ = self.listener.accept()
                    break
                except socket.timeout:
                    continue
            if self.peer is None:
                return
            self.peer.settimeout(0.1)
            assert self._read(4) == b"API\0"
            size = struct.unpack("!I", self._read(4))[0]
            self._read(size)
            self._send(176, "20261003 12:00:00 UTC")
            self._send(9, 1, 100)
            self._send(15, 1, "TEST")
            while not self.stopped.is_set():
                size = struct.unpack("!I", self._read(4))[0]
                if size > 100_000:
                    raise ValueError("unexpected fake request size")
                fields = self._read(size).decode().split("\0")
                kind = int(fields[0])
                self.requests.append(kind)
                if kind == 61:
                    self._send(62, 1)
                elif kind == 7:
                    self._send(55, 1, fields[2])
                elif kind == 6:
                    self._send(54, 1, "TEST")
                elif kind == 76:
                    self._send(74, 1, fields[2])
                elif kind in {9, 20} and self.partial:
                    # An incomplete frame never completes a contract/history future.
                    self.peer.sendall(struct.pack("!I", 100) + b"10\0")
        except (EOFError, OSError):
            pass
        except BaseException as exc:
            self.error = exc
        finally:
            if self.peer is not None:
                self.peer.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stopped.set()
        self.listener.close()
        if self.peer is not None:
            self.peer.close()
        self.thread.join(2)
