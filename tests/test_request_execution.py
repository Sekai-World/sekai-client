"""Focused tests for the generic HTTP request execution boundary."""

from unittest.mock import Mock

import pytest
import requests

from utils.request_execution import (
    RetryPolicy,
    WafChallengeError,
    execute_request,
    waf_challenge_action,
)


def _response(status_code: int) -> Mock:
    response = Mock(status_code=status_code, headers={}, content=b"")
    if 200 <= status_code < 300:
        response.raise_for_status.return_value = None
    else:
        response.raise_for_status.side_effect = requests.HTTPError(response=response)
    return response


def test_executor_encrypts_once_and_reuses_request_id_on_retry():
    succeeded = _response(200)
    encrypt = Mock(return_value=b"encrypted")
    send = Mock(side_effect=[requests.ConnectionError("temporary"), succeeded])
    decrypt = Mock(return_value={"ok": True})
    recovery = Mock(return_value=False)
    wait = Mock()

    result = execute_request(
        "/logical-request",
        "post",
        {"value": 1},
        RetryPolicy.IDEMPOTENT,
        max_retries=1,
        logger=Mock(),
        encrypt_request_body=encrypt,
        send_request=send,
        decrypt_response=decrypt,
        recovery_handler=recovery,
        wait_for_retry=wait,
    )

    assert result == {"ok": True}
    encrypt.assert_called_once_with("post", {"value": 1})
    assert send.call_count == 2
    assert send.call_args_list[0].args[3] == send.call_args_list[1].args[3]
    wait.assert_called_once_with(None, 1)
    recovery.assert_not_called()
    decrypt.assert_called_once_with(succeeded)


def test_executor_runs_recovery_for_default_non_idempotent_call_without_replay():
    rejected = _response(426)
    send = Mock(return_value=rejected)
    decrypt = Mock(side_effect=ValueError("invalid error payload"))
    recovery = Mock(return_value=True)
    wait = Mock()

    with pytest.raises(RuntimeError, match="HTTP 426"):
        execute_request(
            "/side-effect",
            "post",
            "body",
            None,
            max_retries=3,
            logger=Mock(),
            encrypt_request_body=Mock(return_value=b"encrypted"),
            send_request=send,
            decrypt_response=decrypt,
            recovery_handler=recovery,
            wait_for_retry=wait,
        )

    recovery.assert_called_once_with(rejected, None)
    decrypt.assert_called_once_with(rejected)
    send.assert_called_once()
    wait.assert_not_called()


def test_executor_decodes_error_payload_before_recovery_and_replay():
    rejected = _response(406)
    succeeded = _response(200)
    responses = iter([rejected, succeeded])
    events = []

    def send(*args):
        events.append("send")
        return next(responses)

    error_payload = {"errorCode": "rule_not_agreement"}
    recovery = Mock(
        side_effect=lambda response, payload: events.append("recovery") or True
    )
    decrypt = Mock(side_effect=[error_payload, {"ok": True}])
    wait = Mock(side_effect=lambda *args: events.append("wait"))

    result = execute_request(
        "/logical-request",
        "get",
        "",
        RetryPolicy.IDEMPOTENT,
        max_retries=1,
        logger=Mock(),
        encrypt_request_body=Mock(return_value=None),
        send_request=send,
        decrypt_response=decrypt,
        recovery_handler=recovery,
        wait_for_retry=wait,
    )

    assert result == {"ok": True}
    recovery.assert_called_once_with(rejected, error_payload)
    assert events == ["send", "recovery", "wait", "send"]
    assert [call.args for call in decrypt.call_args_list] == [
        (rejected,),
        (succeeded,),
    ]


def test_executor_sanitizes_error_when_error_payload_decoding_fails():
    rejected = _response(406)
    send = Mock(return_value=rejected)
    decrypt = Mock(side_effect=ValueError("upstream decoder details"))
    recovery = Mock(return_value=False)

    with pytest.raises(RuntimeError, match="HTTP 406") as raised:
        execute_request(
            "/logical-request",
            "get",
            "",
            RetryPolicy.NEVER,
            max_retries=1,
            logger=Mock(),
            encrypt_request_body=Mock(return_value=None),
            send_request=send,
            decrypt_response=decrypt,
            recovery_handler=recovery,
            wait_for_retry=Mock(),
        )

    assert "upstream decoder details" not in str(raised.value)
    decrypt.assert_called_once_with(rejected)
    recovery.assert_called_once_with(rejected, None)
    send.assert_called_once()


def _execute_get(send: Mock, recovery: Mock, wait: Mock) -> None:
    execute_request(
        "/logical-request",
        "get",
        "",
        RetryPolicy.IDEMPOTENT,
        max_retries=3,
        logger=Mock(),
        encrypt_request_body=Mock(return_value=None),
        send_request=send,
        decrypt_response=Mock(return_value=None),
        recovery_handler=recovery,
        wait_for_retry=wait,
    )


@pytest.mark.parametrize(
    ("header_name", "header_value", "action"),
    [
        ("x-amzn-waf-action", "captcha", "captcha"),
        ("x-amzn-waf-action", "verify", "verify"),
        ("X-Amzn-Waf-Action", "  CAPTCHA \t", "captcha"),
        ("X-AMZN-WAF-ACTION", " Verify", "verify"),
    ],
)
def test_executor_raises_waf_challenge_without_recovery_or_retry(
    header_name, header_value, action
):
    challenged = _response(405)
    challenged.headers = {header_name: header_value}
    send = Mock(return_value=challenged)
    recovery = Mock(return_value=True)
    wait = Mock()

    with pytest.raises(WafChallengeError, match=f"action={action}") as raised:
        _execute_get(send, recovery, wait)

    assert isinstance(raised.value, RuntimeError)
    assert raised.value.action == action
    send.assert_called_once()
    recovery.assert_not_called()
    wait.assert_not_called()


@pytest.mark.parametrize(
    "headers",
    [{}, {"x-amzn-waf-action": "block"}, {"x-amzn-waf-action": ""}],
)
def test_executor_keeps_generic_405_behaviour_without_waf_challenge(headers):
    rejected = _response(405)
    rejected.headers = headers
    send = Mock(return_value=rejected)
    recovery = Mock(return_value=False)
    wait = Mock()

    with pytest.raises(RuntimeError, match=r"HTTP 405\)") as raised:
        _execute_get(send, recovery, wait)

    assert not isinstance(raised.value, WafChallengeError)
    recovery.assert_called_once_with(rejected, None)
    send.assert_called_once()
    wait.assert_not_called()


def test_waf_challenge_action_requires_405():
    for status_code in (403, 429):
        response = _response(status_code)
        response.headers = {"x-amzn-waf-action": "captcha"}
        assert waf_challenge_action(response) is None
    assert waf_challenge_action(None) is None


@pytest.mark.parametrize(
    ("status_code", "header_name", "header_value"),
    [
        (202, "x-amzn-waf-action", "challenge"),
        (202, "X-Amzn-Waf-Action", "  Challenge \t"),
        (200, "x-amzn-waf-action", "CHALLENGE"),
        (403, "x-amzn-waf-action", "challenge"),
        (302, "x-amzn-waf-action", "challenge"),
        (429, "x-amzn-waf-action", "challenge"),
        (503, "x-amzn-waf-action", "challenge"),
        (202, "x-amzn-waf-action", "challenge, challenge"),
    ],
)
def test_executor_raises_silent_waf_challenge_at_any_status(
    status_code, header_name, header_value
):
    challenged = _response(status_code)
    challenged.headers = {header_name: header_value}
    send = Mock(return_value=challenged)
    decrypt = Mock(return_value=None)
    recovery = Mock(return_value=True)
    wait = Mock()

    with pytest.raises(
        WafChallengeError, match=rf"HTTP {status_code}, action=challenge"
    ) as raised:
        execute_request(
            "/logical-request",
            "get",
            "",
            RetryPolicy.IDEMPOTENT,
            max_retries=3,
            logger=Mock(),
            encrypt_request_body=Mock(return_value=None),
            send_request=send,
            decrypt_response=decrypt,
            recovery_handler=recovery,
            wait_for_retry=wait,
        )

    assert raised.value.action == "challenge"
    assert raised.value.status_code == status_code
    send.assert_called_once()
    recovery.assert_not_called()
    wait.assert_not_called()
    if 200 <= status_code < 300:
        decrypt.assert_not_called()


@pytest.mark.parametrize(
    "headers",
    [{}, {"x-amzn-waf-action": "captcha"}, {"x-amzn-waf-action": "allow"}],
)
def test_executor_success_without_silent_challenge_is_unaffected(headers):
    succeeded = _response(200)
    succeeded.headers = headers
    send = Mock(return_value=succeeded)
    decrypt = Mock(return_value={"ok": True})
    recovery = Mock()
    wait = Mock()

    result = execute_request(
        "/logical-request",
        "get",
        "",
        RetryPolicy.IDEMPOTENT,
        max_retries=3,
        logger=Mock(),
        encrypt_request_body=Mock(return_value=None),
        send_request=send,
        decrypt_response=decrypt,
        recovery_handler=recovery,
        wait_for_retry=wait,
    )

    assert result == {"ok": True}
    decrypt.assert_called_once_with(succeeded)
    send.assert_called_once()
    recovery.assert_not_called()
    wait.assert_not_called()


def test_waf_challenge_action_detects_silent_challenge_at_any_status():
    for status_code in (200, 202, 403, 405, 429):
        response = _response(status_code)
        response.headers = {"x-amzn-waf-action": " challenge "}
        assert waf_challenge_action(response) == "challenge"


def test_non_get_never_policy_raises_waf_challenge_without_retry():
    challenged = _response(405)
    challenged.headers = {"x-amzn-waf-action": "captcha"}
    encrypt = Mock(return_value=b"encrypted")
    send = Mock(return_value=challenged)
    recovery = Mock(return_value=True)
    wait = Mock()

    with pytest.raises(WafChallengeError, match="action=captcha") as raised:
        execute_request(
            "/user",
            "post",
            {"platform": "placeholder"},
            RetryPolicy.NEVER,
            max_retries=3,
            logger=Mock(),
            encrypt_request_body=encrypt,
            send_request=send,
            decrypt_response=Mock(return_value=None),
            recovery_handler=recovery,
            wait_for_retry=wait,
        )

    assert raised.value.action == "captcha"
    encrypt.assert_called_once_with("post", {"platform": "placeholder"})
    send.assert_called_once()
    assert send.call_args.args[:2] == ("/user", "post")
    recovery.assert_not_called()
    wait.assert_not_called()
