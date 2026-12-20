from roleplay.netcheck import run_test


def test_netcheck_reports_success(stub):
    stub.reply(200, {"ok": 1})
    port = stub.server.server_address[1]
    out = run_test("localhost", "127.0.0.1", port, False, "GET", "GET", "/x", {}, None, 2, 2)
    assert [s for s, *_ in out] == ["TCP", "GET"] and all(ok for _, ok, *_ in out)


def test_netcheck_reports_post_without_answer(stub):
    stub.delay = 0.8
    stub.reply(200, {"ok": 1})
    port = stub.server.server_address[1]
    out = run_test("localhost", "127.0.0.1", port, False, "POST", "POST", "/x", {}, {"a": 1}, 2, 0.2)
    stage, ok, _, detail = out[-1]
    assert stage == "POST" and not ok and "НЕТ ОТВЕТА" in detail


def test_netcheck_reports_refused_connection():
    out = run_test("localhost", "127.0.0.1", 1, False, "GET", "GET", "/", {}, None, 1, 1)
    assert out[0][0] == "TCP" and not out[0][1]


def test_netcheck_shows_error_message_from_503(stub):
    stub.reply(503, {"error": {"code": 503, "message": "The model is overloaded. Please try again later."}})
    port = stub.server.server_address[1]
    out = run_test("localhost", "127.0.0.1", port, False, "POST", "POST", "/x", {}, {"a": 1}, 2, 2)
    stage, ok, _, detail = out[-1]
    assert not ok and "503" in detail and "overloaded" in detail
