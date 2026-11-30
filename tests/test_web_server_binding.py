import socket

import pytest

from src.web_server import FloatServer, WebApplication


@pytest.mark.skipif(not hasattr(socket, "SO_EXCLUSIVEADDRUSE"), reason="Windows socket behavior")
def test_another_windows_listener_cannot_share_the_workbench_port():
    app = WebApplication.__new__(WebApplication)
    with FloatServer(("127.0.0.1", 0), app) as server, socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            other.bind(server.server_address)
