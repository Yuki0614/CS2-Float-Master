import json
import socket
from http.client import HTTPConnection
from threading import Thread
from unittest.mock import Mock

import pytest

from src.web_server import FloatServer, RequestHandler, WebApplication


@pytest.mark.skipif(not hasattr(socket, "SO_EXCLUSIVEADDRUSE"), reason="Windows socket behavior")
def test_another_windows_listener_cannot_share_the_workbench_port():
    app = WebApplication.__new__(WebApplication)
    with FloatServer(("127.0.0.1", 0), app) as server, socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            other.bind(server.server_address)


@pytest.mark.parametrize(("failure", "status", "message"), [
    (ValueError("挂单已售出"), 400, "挂单已售出"),
    (ConnectionResetError("上游连接中断"), 400, "上游连接中断"),
    (ConnectionAbortedError("上游连接取消"), 400, "上游连接取消"),
    (RuntimeError("internal details"), 500, "操作失败，请查看服务窗口"),
])
def test_buff_precheck_returns_json_when_log_pipe_breaks(monkeypatch, failure, status, message):
    app = Mock(spec=WebApplication)
    app.recipes = Mock()
    app.recipes.prepare.side_effect = failure
    monkeypatch.setattr("http.server.BaseHTTPRequestHandler.log_message", Mock(side_effect=BrokenPipeError()))
    with FloatServer(("127.0.0.1", 0), app) as server:
        worker = Thread(target=server.handle_request)
        server.timeout = 3
        worker.start()
        conn = HTTPConnection(*server.server_address, timeout=3)
        try:
            conn.request("POST", "/api/buff/prepare", b"{}", {"X-Float-Master": "1"})
            response = conn.getresponse()
            assert response.status == status
            assert json.loads(response.read()) == {"error": message}
            app.recipes.purchase.assert_not_called()
        finally:
            conn.close()
            worker.join(timeout=4)


def test_browser_cancelling_search_during_response_closes_connection():
    handler = RequestHandler.__new__(RequestHandler)
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock(side_effect=ConnectionAbortedError())
    handler.wfile = Mock()
    handler.send_json({"items": []})
    assert handler.close_connection
    handler.wfile.write.assert_not_called()
