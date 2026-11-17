"""Testy czystej straży żądań D-19 (`src/domain/request_guard.py`, AGP-104).

Wyrocznia: kolejność kroków (a)–(f) i powody z punktu 1 płotu AGP-104 oraz `common_error_responses`
kontraktu `pulse-api` 1.27.0; nazwy repozytoriów z R16 (D-19).
"""
from __future__ import annotations

import pytest

from src.domain.request_guard import (
    GuardDecision,
    GuardRequest,
    build_policy,
    check_request,
    is_public_path,
    is_valid_repo_id,
    normalize_origin,
)

PORT = 8765
LOCAL = f"127.0.0.1:{PORT}"
LOCAL_ORIGIN = f"http://127.0.0.1:{PORT}"
POLICY = build_policy(PORT)


def _req(method: str = "GET", path: str = "/api/pulse", **kwargs: object) -> GuardRequest:
    fields: dict[str, object] = {"host": LOCAL}
    fields.update(kwargs)
    return GuardRequest(method=method, path=path, **fields)  # type: ignore[arg-type]


def test_policy_contains_only_local_addresses_without_public_origin() -> None:
    assert POLICY.allowed_hosts == frozenset({f"localhost:{PORT}", f"127.0.0.1:{PORT}", f"[::1]:{PORT}"})
    assert POLICY.allowed_origins == frozenset({f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"})


def test_policy_adds_public_origin_host_and_trusted_hosts() -> None:
    policy = build_policy(PORT, public_origin="https://AgentPulse.example.lan", trusted_hosts=("Proxy.lan:8443", " "))
    assert "agentpulse.example.lan" in policy.allowed_hosts
    assert "proxy.lan:8443" in policy.allowed_hosts
    assert "https://agentpulse.example.lan" in policy.allowed_origins
    assert "" not in policy.allowed_hosts


def test_policy_drops_default_port_of_public_origin() -> None:
    policy = build_policy(PORT, public_origin="https://agentpulse.example.lan:443/")
    assert "https://agentpulse.example.lan" in policy.allowed_origins
    assert "agentpulse.example.lan" in policy.allowed_hosts
    assert normalize_origin("http://x.lan:80") == "http://x.lan"
    assert normalize_origin("http://x.lan:443") == "http://x.lan:443"
    assert normalize_origin("https://x.lan:8443") == "https://x.lan:8443"


@pytest.mark.parametrize("value", [None, "", "ftp://x.lan", "https://", "https://x.lan/sciezka", 7])
def test_normalize_origin_rejects_non_http_origins(value: object) -> None:
    assert normalize_origin(value) is None  # type: ignore[arg-type]


@pytest.mark.parametrize("host", [None, "", "evil.example", f"evil.example:{PORT}", "127.0.0.1:1", "192.168.1.10:8765"])
def test_a_host_outside_list_is_forbidden_before_anything_else(host: str | None) -> None:
    decision = check_request(_req("GET", "/index.html", host=host, bearer_valid=True), POLICY)
    assert decision == GuardDecision(403, "forbidden_host")


def test_a_host_is_case_insensitive() -> None:
    assert check_request(_req(host=f"LOCALHOST:{PORT}", bearer_valid=True), POLICY) is None


def test_b_options_gives_204_even_without_session_and_with_foreign_origin() -> None:
    decision = check_request(_req("OPTIONS", "/api/config", origin="http://evil.example"), POLICY)
    assert decision == GuardDecision(204, "preflight")


def test_b_options_with_foreign_host_is_still_forbidden_host() -> None:
    assert check_request(_req("OPTIONS", "/api/config", host="evil.example"), POLICY).reason == "forbidden_host"


@pytest.mark.parametrize("path", ["/", "/index.html", "/login.html", "/terminal", "/vendor/xterm/xterm.js", "/api"])
def test_c_static_paths_are_public(path: str) -> None:
    assert is_public_path("GET", path)
    assert check_request(_req("GET", path), POLICY) is None


def test_c_login_endpoint_is_public_only_for_post() -> None:
    assert is_public_path("POST", "/api/session")
    assert is_public_path("POST", "/api/session/")
    assert not is_public_path("DELETE", "/api/session")
    assert check_request(_req("POST", "/api/session", content_type="application/json", content_length="20"), POLICY) is None


def test_c_public_post_still_requires_json_body() -> None:
    decision = check_request(_req("POST", "/api/session", content_type="text/plain", content_length="20"), POLICY)
    assert decision == GuardDecision(415, "unsupported_media_type")


@pytest.mark.parametrize("path", ["/api/pulse", "/api/config", "/ws/terminal", "/api/session"])
def test_d_api_and_ws_without_token_and_session_are_unauthenticated(path: str) -> None:
    assert check_request(_req("GET", path), POLICY) == GuardDecision(401, "unauthenticated")


def test_d_unauthenticated_wins_over_media_type() -> None:
    decision = check_request(_req("POST", "/api/config", content_type="text/plain", content_length="5"), POLICY)
    assert decision == GuardDecision(401, "unauthenticated")


@pytest.mark.parametrize("content_type", [None, "", "text/plain", "application/x-www-form-urlencoded", "application/jsonx"])
def test_e_body_with_other_type_than_json_is_415(content_type: str | None) -> None:
    for method in ("POST", "DELETE"):
        request = _req(method, "/api/config", content_type=content_type, content_length="5", session_valid=True,
                       origin=LOCAL_ORIGIN)
        assert check_request(request, POLICY) == GuardDecision(415, "unsupported_media_type")


def test_e_json_with_charset_and_empty_body_pass() -> None:
    with_charset = _req("POST", "/api/config", content_type="Application/JSON; charset=utf-8", content_length="5",
                        bearer_valid=True)
    assert check_request(with_charset, POLICY) is None
    assert check_request(_req("POST", "/api/daemon/control", content_length="0", bearer_valid=True), POLICY) is None
    assert check_request(_req("POST", "/api/daemon/control", bearer_valid=True), POLICY) is None


def test_e_unparsable_content_length_is_treated_as_body() -> None:
    decision = check_request(_req("POST", "/api/config", content_length="abc", bearer_valid=True), POLICY)
    assert decision == GuardDecision(415, "unsupported_media_type")


def test_e_media_type_checked_before_origin() -> None:
    decision = check_request(_req("POST", "/api/config", content_type="text/plain", content_length="5",
                                  session_valid=True), POLICY)
    assert decision == GuardDecision(415, "unsupported_media_type")


@pytest.mark.parametrize("origin", [None, "", "http://evil.example", f"http://127.0.0.1:{PORT + 1}", "null"])
def test_f_cookie_only_post_delete_and_ws_need_allowed_origin(origin: str | None) -> None:
    cases = (
        _req("POST", "/api/config", origin=origin, session_valid=True),
        _req("DELETE", "/api/session", origin=origin, session_valid=True),
        _req("GET", "/ws/terminal", origin=origin, upgrade="websocket", session_valid=True),
    )
    for request in cases:
        assert check_request(request, POLICY) == GuardDecision(403, "forbidden_origin"), request


def test_f_cookie_only_with_allowed_origin_passes() -> None:
    assert check_request(_req("POST", "/api/config", origin=LOCAL_ORIGIN, session_valid=True), POLICY) is None
    ws = _req("GET", "/ws/terminal", origin=f"http://localhost:{PORT}", upgrade="WebSocket", session_valid=True)
    assert check_request(ws, POLICY) is None


def test_f_cookie_only_get_without_upgrade_needs_no_origin() -> None:
    assert check_request(_req("GET", "/api/pulse", session_valid=True), POLICY) is None
    assert check_request(_req("GET", "/ws/terminal", session_valid=True), POLICY) is None


def test_f_bearer_needs_no_origin() -> None:
    assert check_request(_req("POST", "/api/config", bearer_valid=True), POLICY) is None
    ws = _req("GET", "/ws/terminal", upgrade="websocket", origin="http://evil.example", bearer_valid=True)
    assert check_request(ws, POLICY) is None


@pytest.mark.parametrize("repo_id", ["AgentPulse", "secound-brain", "repo_1.v2", "default", "A"])
def test_valid_repo_ids(repo_id: str) -> None:
    assert is_valid_repo_id(repo_id)


@pytest.mark.parametrize("repo_id", ["", "/etc", "../x", "..", "a..b", ".hidden", "-x", "a/b", "a\\b", "a b", "a%2Fb", "ąę"])
def test_invalid_repo_ids(repo_id: str) -> None:
    assert not is_valid_repo_id(repo_id)
