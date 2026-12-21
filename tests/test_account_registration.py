"""Contract tests for lifecycle-independent game-account registration."""

from unittest.mock import Mock, call

import pytest

from accounts import (
    AccountCredentialValidator,
    AccountRegion,
    AccountRegistrationAdapter,
    JpEnCredential,
    TwKrCredential,
)
from accounts.registration import REGISTRATION_PAYLOADS


def test_registration_uses_minimal_transport_and_returns_typed_credential(monkeypatch):
    transport = Mock()
    transport.call_pjsk_api.return_value = {
        "credential": "encoded-secret",
        "userRegistration": {"signature": "signature-secret"},
    }
    monkeypatch.setattr(
        "accounts.registration.jwt.decode",
        lambda credential, options: {"userId": 123},
    )

    credential = AccountRegistrationAdapter(transport).register(AccountRegion.JP)

    assert credential.region is AccountRegion.JP
    assert credential.user_id == "123"
    transport.call_pjsk_api.assert_called_once_with(
        "/user", "post", REGISTRATION_PAYLOADS[AccountRegion.JP]
    )


@pytest.mark.parametrize(
    ("region", "expected_payload"),
    [
        (
            AccountRegion.JP,
            {
                "platform": "Android",
                "deviceModel": "Google Pixel 7 Pro",
                "operatingSystem": "Android OS 14 / API-34",
            },
        ),
        (
            AccountRegion.EN,
            {
                "platform": "Android",
                "deviceModel": "Google Pixel 7 Pro",
                "operatingSystem": "Android OS 14 / API-34",
            },
        ),
    ],
)
def test_registration_sends_region_device_identity(
    monkeypatch, region, expected_payload
):
    transport = Mock()
    transport.call_pjsk_api.return_value = {
        "credential": "encoded-secret",
        "userRegistration": {"signature": "signature-secret"},
    }
    monkeypatch.setattr(
        "accounts.registration.jwt.decode",
        lambda credential, options: {"userId": 123},
    )

    AccountRegistrationAdapter(transport).register(region)

    transport.call_pjsk_api.assert_called_once_with("/user", "post", expected_payload)


def test_registration_raw_preserves_validated_legacy_response(monkeypatch):
    response = {
        "credential": "encoded-secret",
        "userRegistration": {"signature": "signature-secret"},
        "additionalField": "preserved",
    }
    transport = Mock()
    transport.call_pjsk_api.return_value = response
    monkeypatch.setattr(
        "accounts.registration.jwt.decode",
        lambda credential, options: {"userId": "123"},
    )

    assert (
        AccountRegistrationAdapter(transport).register_raw(AccountRegion.EN) is response
    )


@pytest.mark.parametrize("response", [None, b"data", {}, {"credential": "secret"}])
def test_registration_rejects_invalid_responses_without_secret_leak(
    monkeypatch, response
):
    transport = Mock()
    transport.call_pjsk_api.return_value = response
    monkeypatch.setattr(
        "accounts.registration.jwt.decode",
        lambda credential, options: {"userId": "user"},
    )

    with pytest.raises(ValueError) as caught:
        AccountRegistrationAdapter(transport).register(AccountRegion.EN)

    assert str(caught.value) == "Invalid account registration response"
    assert "secret" not in str(caught.value)


def test_registration_rejects_tw_before_transport_call():
    transport = Mock()

    with pytest.raises(ValueError, match="only jp and en"):
        AccountRegistrationAdapter(transport).register(AccountRegion.TW)

    transport.call_pjsk_api.assert_not_called()


@pytest.mark.parametrize(
    ("credential", "expected_call"),
    [
        (
            JpEnCredential(AccountRegion.JP, "user-1", "credential", "signature"),
            (
                "/user/user-1/auth?refreshUpdatedResources=False",
                "put",
                {"credential": "credential"},
            ),
        ),
    ],
)
def test_credential_validation_only_calls_auth_endpoint(credential, expected_call):
    transport = Mock()
    transport.call_pjsk_api.return_value = {
        "sessionToken": "session",
        "appVersion": "1.0.0",
        "dataVersion": "1.0.0",
        "assetVersion": "1.0.0",
        "multiPlayVersion": "1.0.0",
    }

    assert AccountCredentialValidator(transport).validate(credential) is True
    transport.call_pjsk_api.assert_called_once_with(*expected_call)


def test_kr_credential_validation_runs_two_step_login():
    transport = Mock()
    transport.headers = {}
    transport.call_pjsk_api.side_effect = [
        {"userId": 12345, "sessionToken": "session"},
        {
            "appVersion": "1.0.0",
            "dataVersion": "1.0.0",
            "assetVersion": "1.0.0",
            "multiPlayVersion": "1.0.0",
            "cdnVersion": 1,
            "appVersionStatus": "available",
        },
    ]
    credential = TwKrCredential(
        AccountRegion.KR,
        "open-id",
        "access-token",
        "device-id",
        "install-id",
        "user-agent",
        "device-model",
        "os-version",
    )

    assert AccountCredentialValidator(transport).validate(credential) is True
    assert transport.call_pjsk_api.call_args_list == [
        call("/user/auth", "post", {"accessToken": "access-token"}),
        call("/user/12345/login", "post"),
    ]


def test_credential_validation_rejects_malformed_response_without_secret_leak():
    transport = Mock()
    transport.call_pjsk_api.return_value = {"credential": "do-not-leak"}
    credential = JpEnCredential(
        AccountRegion.EN, "user", "credential-secret", "signature-secret"
    )

    with pytest.raises(ValueError) as caught:
        AccountCredentialValidator(transport).validate(credential)

    assert "Invalid credential validation response" in str(caught.value)
    # The wrapped boundary validator should name the offending endpoint and field.
    assert "auth/login" in str(caught.value)
    assert "sessionToken" in str(caught.value)
    assert "do-not-leak" not in str(caught.value)
