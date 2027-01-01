import threading

import httpx
import pytest

from assistant import __version__, cli
from assistant.errors import AssistantError
from assistant.server import make_server


@pytest.fixture
def opened(monkeypatch):
    addresses = []
    monkeypatch.setattr(cli.webbrowser, "open", addresses.append)
    return addresses


@pytest.fixture
def running(world):
    """A router on a free port, and settings that point to it."""
    server = make_server(None, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield world.config(f"[server]\nport = {server.server_address[1]}\n")
    server.shutdown()
    server.server_close()


def test_opens_the_page_of_a_router_that_is_already_running(running, opened):
    assert cli.open_running(running)
    assert opened == [f"http://127.0.0.1:{running.server.port}"]


def test_says_so_when_an_older_version_is_still_running(running, opened, monkeypatch):
    monkeypatch.setattr(cli, "__version__", "99")
    with pytest.raises(AssistantError, match=f"Version {__version__} .* still running"):
        cli.open_running(running)
    assert opened == []


@pytest.mark.parametrize("reply", [None, httpx.Response(200, json=[1])])
def test_another_program_or_nothing_is_not_mistaken_for_the_router(
    world, opened, monkeypatch, reply
):
    def get(*args, **kwargs):
        if reply is None:
            raise httpx.ConnectError("refused")
        return reply

    monkeypatch.setattr(cli.httpx, "get", get)
    assert not cli.open_running(world.config()) and opened == []
