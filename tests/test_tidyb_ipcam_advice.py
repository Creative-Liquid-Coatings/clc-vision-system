"""Lane TIDYB: an IP camera that does not answer gets advice for ITS cause (refused port, no answer, login, path,
not a web server) - QA3-B #13: a wrong port or login on this PC got the advice for a relay of a local camera."""
from __future__ import annotations

import socket
import threading
from types import SimpleNamespace

import pytest

from clcvision.acquisition import emulators as E
from clcvision.acquisition import netcam
from clcvision.acquisition.netcam import NetCamDriver, probe_error
from clcvision.fleet import finder
from clcvision.fleet.sources import plain_error


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _fleet():
    return SimpleNamespace(_production_allowed=lambda ident: False)


def _probe(tmp_path, url, **kw):
    drv = NetCamDriver(tmp_path / "net.json")
    drv.add(url, "Cam", **kw)
    info = drv.discover()[0]
    return info, finder.camera_card(_fleet(), info, "s1", {}, {})


class _RawServer:
    """A TCP server on 127.0.0.1 that answers every connection with fixed bytes (b"" = close at once, None = never
    answer)."""

    def __init__(self, reply: bytes | None) -> None:
        self.reply = reply
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.conns: list[socket.socket] = []
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.conns.append(c)
            try:
                c.recv(4096)
                if self.reply is not None:
                    c.sendall(self.reply)
                    c.close()
            except OSError:
                pass

    def close(self) -> None:
        self.sock.close()
        for c in self.conns:
            c.close()


def _no_relay_advice(card) -> None:
    words = (card["status_text"] + " " + " ".join(card["notes"])).lower()
    assert "close that program" not in words and "relay of a camera" not in words
    assert card["relay"] is None and card.get("kind_label") != "Relay on this PC"
    assert "winerror" not in words and "urlopen" not in words and "errno" not in words


def test_a_closed_port_on_this_pc_says_nothing_listens_there(tmp_path):
    port = _closed_port()
    info, card = _probe(tmp_path, f"http://127.0.0.1:{port}/snapshot.jpg")
    assert info.details["cause"] == "refused"
    assert card["status"] == "offline"
    assert card["status_text"].startswith(f"Nothing listens on port {port} at 127.0.0.1: check the port number")
    _no_relay_advice(card)


def test_a_closed_rtsp_port_is_named_too(tmp_path):
    port = _closed_port()
    info, card = _probe(tmp_path, f"rtsp://127.0.0.1:{port}/stream1")
    assert info.details["cause"] == "refused" and f"port {port}" in card["status_text"]
    _no_relay_advice(card)


def test_a_wrong_login_says_login_not_relay(tmp_path):
    with E.FakeOnvifCamera(user="admin", password="secret") as cam:
        info, card = _probe(tmp_path, cam.snapshot_url, user="admin", password="wrong")
        assert info.details["cause"] == "login" and "401" in info.details["error"]
        assert card["status_text"] == "The camera refused the user name or password."
        _no_relay_advice(card)
        info2, card2 = _probe(tmp_path, cam.snapshot_url, user="admin", password="secret")
        assert info2.reachable and card2["status"] == "ready"          # the right login works at once


def test_no_login_on_a_protected_camera_says_it_needs_one(tmp_path):
    with E.FakeOnvifCamera() as cam:
        info, _card = _probe(tmp_path, cam.snapshot_url)
        assert info.details["cause"] == "login" and "or this camera needs one" in info.details["error"]


def test_a_wrong_path_says_check_the_path(tmp_path):
    with E.FakeOnvifCamera() as cam:
        info, card = _probe(tmp_path, f"http://127.0.0.1:{cam.port}/no/such.jpg")
        assert info.details["cause"] == "path"
        assert "has no picture at /no/such.jpg (HTTP 404): check the path" in card["status_text"]
        _no_relay_advice(card)


@pytest.mark.parametrize("reply", [b"", b"HELLO\r\n"])
def test_a_port_that_is_not_a_web_server(tmp_path, reply):
    srv = _RawServer(reply)
    try:
        info, card = _probe(tmp_path, f"http://127.0.0.1:{srv.port}/x.jpg")
    finally:
        srv.close()
    assert info.details["cause"] == "not-http"
    assert "it is not a camera's web server" in card["status_text"]
    _no_relay_advice(card)


def test_no_answer_in_time(tmp_path, monkeypatch):
    monkeypatch.setattr(netcam, "PROBE_TIMEOUT_S", 0.4)
    srv = _RawServer(None)
    try:
        info, card = _probe(tmp_path, f"http://127.0.0.1:{srv.port}/x.jpg")
    finally:
        srv.close()
    assert info.details["cause"] == "timeout"
    assert card["status_text"].startswith(f"No answer from 127.0.0.1:{srv.port} within 0.4 s: check the IP address")
    _no_relay_advice(card)


def test_every_cause_text_keeps_its_meaning_through_plain_error():
    import urllib.error
    url = "http://10.0.0.5:8080/snap.jpg"
    cases = {
        "refused": urllib.error.URLError(ConnectionRefusedError(10061, "refused")),
        "timeout": urllib.error.URLError(TimeoutError("timed out")),
        "name": urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")),
        "path": urllib.error.HTTPError(url, 404, "Not Found", {}, None),
        "login": urllib.error.HTTPError(url, 401, "Unauthorized", {}, None),
    }
    for cause, exc in cases.items():
        got, text = probe_error(exc, url, has_login=True)
        assert got == cause, (cause, text)
        shown = plain_error(Exception(text))
        if cause == "login":
            assert shown == "the camera refused the user name or password."
        else:
            assert shown == text, (cause, shown)            # not rewritten into another cause's advice
    _, forbidden = probe_error(urllib.error.HTTPError(url, 403, "Forbidden", {}, None), url)
    assert plain_error(Exception(forbidden)) == "the camera refused the user name or password."
