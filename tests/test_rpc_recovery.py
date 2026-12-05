from unittest.mock import Mock, call

import pytest

from utils.jsonrpc_client import JSONRPCError
from utils.rpc_recovery import request_with_recovery


def test_success_does_not_call_recovery():
    client = Mock()
    client.request.return_value = {"ok": True}

    assert request_with_recovery(client, "check_versions") == {"ok": True}
    client.request.assert_called_once_with("check_versions")


def test_failure_recovers_once_and_retries():
    client = Mock()
    client.request.side_effect = [RuntimeError("rpc"), {"ready": True}, {"ok": True}]

    assert request_with_recovery(client, "version_info") == {"ok": True}
    assert client.request.call_args_list == [
        call("version_info"),
        call("ensure_ready"),
        call("version_info"),
    ]


@pytest.mark.parametrize("status", [{"ready": False}, None])
def test_recovery_requires_ready_status(status):
    client = Mock()
    client.request.side_effect = [RuntimeError("rpc"), status]

    with pytest.raises(RuntimeError, match="recovery failed"):
        request_with_recovery(client, "check_versions")

    assert client.request.call_count == 2


def test_ensure_ready_is_not_recursive():
    client = Mock()
    client.request.side_effect = RuntimeError("rpc")

    with pytest.raises(RuntimeError, match="rpc"):
        request_with_recovery(client, "ensure_ready")

    client.request.assert_called_once_with("ensure_ready")


def test_waf_challenge_is_reraised_without_recovery_or_retry():
    client = Mock()
    challenge = JSONRPCError(
        "JSON-RPC error (code=-32603)", code=-32603, kind="waf_challenge"
    )
    client.request.side_effect = [challenge, {"ready": True}, {"ok": True}]
    log_warning = Mock()

    with pytest.raises(JSONRPCError) as raised:
        request_with_recovery(client, "event_rank", [1], log_warning=log_warning)

    assert raised.value is challenge
    client.request.assert_called_once_with("event_rank", [1])
    log_warning.assert_not_called()


def test_other_jsonrpc_error_kind_still_recovers_once():
    client = Mock()
    client.request.side_effect = [
        JSONRPCError("JSON-RPC error", kind="queue_full"),
        {"ready": True},
        {"ok": True},
    ]

    assert request_with_recovery(client, "version_info") == {"ok": True}
    assert client.request.call_args_list == [
        call("version_info"),
        call("ensure_ready"),
        call("version_info"),
    ]


def test_waf_challenge_on_the_retry_after_recovery_keeps_its_kind():
    client = Mock()
    challenge = JSONRPCError(
        "JSON-RPC error (code=-32603)", code=-32603, kind="waf_challenge"
    )
    client.request.side_effect = [RuntimeError("rpc"), {"ready": True}, challenge]

    with pytest.raises(JSONRPCError) as raised:
        request_with_recovery(client, "event_rank", [1])

    assert raised.value is challenge
    assert client.request.call_count == 3
