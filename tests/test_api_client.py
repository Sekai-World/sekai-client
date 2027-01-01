"""Unit tests for lightweight API client metadata refresh."""

import importlib
from copy import deepcopy
from unittest.mock import Mock

import pytest
import requests

import api_client
import utils.constants as constants
from api_client import APIClient, RetryPolicy
from game_auth import AuthenticationResult
from utils.constants import EN_FALLBACK_VERSION_INFO, JP_FALLBACK_VERSION_INFO
from utils.request_execution import WafChallengeError


def test_tw_initialization_does_not_require_environment_device_id(monkeypatch):
    monkeypatch.delenv("SEKAI_TW_DEVICE_ID", raising=False)

    client = APIClient(region="tw")

    assert client.region == "tw"


def test_tw_header_profile_matches_captured_auth_headers():
    expected_header_names = {
        "accept",
        "content-type",
        "cookie",
        "user-agent",
        "x-app-hash",
        "x-app-version",
        "x-devicemodel",
        "x-install-id",
        "x-operatingSystem",
        "x-platform",
    }
    client = APIClient(region="tw")

    assert set(client.headers) == expected_header_names
    assert client.headers["cookie"] == ""
    assert client.headers["accept"] == "application/octet-stream"
    assert client.headers["content-type"] == "application/octet-stream"
    assert client.headers["x-platform"] == "Android"


def test_kr_header_profile_matches_tw_6_4_profile():
    """KR sends the same 6.4 header set as TW (region's own OS header name)."""
    expected_header_names = {
        "accept",
        "content-type",
        "cookie",
        "user-agent",
        "x-app-hash",
        "x-app-version",
        "x-devicemodel",
        "x-install-id",
        "x-operatingsystem",
        "x-platform",
    }
    client = APIClient(region="kr")

    assert set(client.headers) == expected_header_names
    assert client.headers["cookie"] == ""
    assert client.headers["x-platform"] == "Android"


def test_jp_headers_send_waf_token_placeholder_and_unissued_adjust_id(monkeypatch):
    client = APIClient(region="jp")
    success = Mock(status_code=200, headers={}, content=b"")
    success.raise_for_status.return_value = None
    request = Mock(return_value=success)
    monkeypatch.setattr(requests, "request", request)

    assert client.call_pjsk_api("/system") is None

    sent_headers = request.call_args.kwargs["headers"]
    assert sent_headers["x-aws-waf-token"] == "none"
    assert sent_headers["x-ai"] == "adjust-unissued"
    assert sent_headers["x-ma"] == ""
    assert sent_headers["x-ga"] == ""


@pytest.mark.parametrize("region", ["jp", "en"])
def test_jp_en_headers_present_the_android_client(region):
    headers = APIClient(region=region).headers

    assert headers["x-platform"] == "Android"
    assert headers["x-devicemodel"] == "Google Pixel 7 Pro"
    assert headers["x-operatingsystem"] == "Android OS 14 / API-34"
    assert headers["x-unity-version"] == "2022.3.62f2"
    assert headers["user-agent"] == (
        "UnityPlayer/2022.3.62f2 (UnityWebRequest/1.0, libcurl/8.10.1-DEV)"
    )
    assert "accept-language" not in headers
    assert headers["accept-encoding"] == "deflate, gzip"


def test_en_header_profile_is_the_android_client_without_jp_waf_headers():
    """EN sends the JP Android header set minus the JP-only WAF token."""
    expected_header_names = {
        "accept",
        "accept-encoding",
        "content-type",
        "user-agent",
        "x-ai",
        "x-app-hash",
        "x-app-version",
        "x-asset-version",
        "x-data-version",
        "x-devicemodel",
        "x-ga",
        "x-if",
        "x-install-id",
        "x-kc",
        "x-ma",
        "x-operatingsystem",
        "x-platform",
        "x-unity-version",
    }
    en_headers = APIClient(region="en").headers
    jp_headers = APIClient(region="jp").headers

    assert set(en_headers) == expected_header_names
    assert set(jp_headers) - set(en_headers) == {"x-aws-waf-token"}
    assert list(en_headers)[-3:] == list(jp_headers)[-3:]
    assert en_headers["x-ai"] == ""


def test_non_jp_headers_do_not_send_waf_token():
    for region in ("en", "tw", "kr"):
        assert "x-aws-waf-token" not in APIClient(region=region).headers
    en_headers = APIClient(region="en").headers
    assert (en_headers["x-ai"], en_headers["x-ma"], en_headers["x-ga"]) == (
        "",
        "",
        "",
    )


def test_tw_app_hash_is_loaded_at_import_and_sent_with_android_platform(monkeypatch):
    configured_app_hash = "configured-tw-app-hash"
    original_non_tw_headers = {
        region: deepcopy(constants.initial_api_headers[region])
        for region in ("jp", "en", "kr")
    }

    try:
        with monkeypatch.context() as patch:
            patch.setenv("APP_HASH", configured_app_hash)
            reloaded_constants = importlib.reload(constants)
            patch.setattr(
                api_client,
                "initial_api_headers",
                reloaded_constants.initial_api_headers,
            )

            client = APIClient(region="tw")
            response = Mock(status_code=200, headers={}, content=b"")
            response.raise_for_status.return_value = None
            request = Mock(return_value=response)
            patch.setattr(requests, "request", request)
            patch.setattr(client, "_decrypt_response_data", Mock(return_value=None))

            assert client.call_pjsk_api("/system") is None

            sent_headers = request.call_args.kwargs["headers"]
            assert sent_headers["x-app-hash"] == configured_app_hash
            assert sent_headers["x-platform"] == "Android"
            assert not any(
                key.lower() in {"x-gp", "x-channel-op"} for key in sent_headers
            )

            for region, original_headers in original_non_tw_headers.items():
                if region in ("jp", "en", "kr"):
                    original_headers["x-app-hash"] = configured_app_hash
                assert reloaded_constants.initial_api_headers[region] == (
                    original_headers
                )
                assert APIClient(region=region).headers == original_headers
    finally:
        # Restore constants to the environment seen before this import/reload test.
        importlib.reload(constants)


@pytest.mark.parametrize("region", ["kr", "jp", "en"])
def test_other_regions_are_unaffected_by_tw_device_environment(monkeypatch, region):
    monkeypatch.delenv("SEKAI_TW_DEVICE_ID", raising=False)

    client = APIClient(region=region)

    assert "device_id" not in client.headers


@pytest.mark.parametrize("region", ["jp", "en", "tw", "kr"])
def test_user_profile_uses_viewer_scoped_path_in_every_region(monkeypatch, region):
    client = APIClient(region=region)
    client.account_info = {"userId": "self-user"}
    calls = []

    def call_pjsk_api(endpoint, method="get", body=""):
        calls.append(endpoint)
        return {"user": {}}

    monkeypatch.setattr(client, "call_pjsk_api", call_pjsk_api)

    assert client.fetch_user_profile("target-user") == {"user": {}}
    assert calls == ["/user/self-user/target-user/profile"]


def test_refresh_master_split_paths_only_applies_auth_metadata():
    client = Mock()
    client.region = "jp"
    client.master_split_paths = ["master/path"]
    auth_data = {"sessionToken": "new-token"}
    client._authenticate.return_value = auth_data
    client._run_session_transaction.side_effect = lambda operation: operation()

    result = APIClient.refresh_master_split_paths(client)

    assert result == ["master/path"]
    client._authenticate.assert_called_once_with()
    client._apply_auth_headers_and_version_info.assert_called_once_with(auth_data)
    client.fetch_suite_user.assert_not_called()


def test_refresh_master_split_paths_rejects_regions_without_split_data():
    client = Mock()
    client.region = "cn"

    try:
        APIClient.refresh_master_split_paths(client)
    except ValueError as error:
        assert "only available for jp and en" in str(error)
    else:
        raise AssertionError("Expected split path refresh to reject cn")


@pytest.mark.parametrize("region", ["jp", "en"])
def test_auth_metadata_preserves_app_hash_for_version_document(region):
    client = APIClient(region=region)
    client.headers["x-app-hash"] = "current-app-hash"

    client._apply_auth_headers_and_version_info(
        {
            "sessionToken": "session-token",
            "appVersion": "1.0.0",
            "dataVersion": "1.0.0.1",
            "assetVersion": "1.0.0.1",
            "multiPlayVersion": "miku",
        }
    )

    assert client.version_info["appHash"] == "current-app-hash"


@pytest.mark.parametrize("region", ["tw", "kr"])
def test_tw_kr_login_status_is_preserved(region):
    client = APIClient(region=region)

    client._apply_auth_headers_and_version_info(
        {
            "sessionToken": "session-token",
            "appVersion": "1.0.0",
            "dataVersion": "1.0.0.1",
            "assetVersion": "1.0.0.1",
            "multiPlayVersion": "miku",
            "cdnVersion": 275,
            "appVersionStatus": "maintenance",
        }
    )

    assert client.version_info["appVersionStatus"] == "maintenance"


def test_apply_new_version_info_preserves_valid_app_hash_header():
    client = APIClient(region="jp")
    client.headers["x-app-hash"] = "valid-hash"
    # Upstream system data may carry an empty appHash; that must not clobber
    # the already-validated header hash.
    client._apply_new_version_info(
        {
            "appVersion": "2.0.0",
            "dataVersion": "2.0.0.1",
            "assetVersion": "2.0.0.1",
            "appHash": "",
        }
    )
    assert client.headers["x-app-hash"] == "valid-hash"


def test_check_versions_preserves_valid_app_hash_over_empty_upstream(monkeypatch):
    """Keep the client's valid app hash when upstream reports an empty one."""
    client = APIClient(region="jp")
    client.headers["x-app-version"] = "1.0.0"
    client.headers["x-app-hash"] = "valid-hash"
    client.version_info = {
        "appVersion": "1.0.0",
        "dataVersion": "1.0.0.1",
        "assetVersion": "1.0.0.1",
        "appHash": "valid-hash",
    }

    system_data = {
        "maintenanceStatus": "available",
        "appVersions": [
            {
                "appVersion": "1.0.0",
                "dataVersion": "1.0.0.1",
                "assetVersion": "1.0.0.1",
                "appVersionStatus": "available",
                "appHash": "",
            }
        ],
    }
    monkeypatch.setattr(
        api_client.APIClient, "fetch_system_data", lambda self: system_data
    )

    client.check_versions()
    assert client.version_info["appHash"] == "valid-hash"


def test_check_versions_tolerates_missing_maintenance_status(monkeypatch):
    """Report no maintenance when system data omits ``maintenanceStatus``."""
    client = APIClient(region="jp")
    client.headers["x-app-version"] = "1.0.0"
    client.headers["x-app-hash"] = "valid-hash"
    client.version_info = {
        "appVersion": "1.0.0",
        "dataVersion": "1.0.0.1",
        "assetVersion": "1.0.0.1",
        "appHash": "valid-hash",
    }

    system_data = {
        "appVersions": [
            {
                "appVersion": "1.0.0",
                "dataVersion": "1.0.0.1",
                "assetVersion": "1.0.0.1",
                "appVersionStatus": "available",
                "appHash": "",
            }
        ],
    }
    monkeypatch.setattr(
        api_client.APIClient, "fetch_system_data", lambda self: system_data
    )

    res = client.check_versions()

    assert res["maintenance"] is False


@pytest.mark.parametrize("region", ["jp", "en"])
def test_check_versions_returns_post_update_version_info_snapshot(region):
    client = APIClient(region=region)
    client.headers.update(
        {
            "x-app-version": "1.0.0",
            "x-data-version": "1.0.0.1",
            "x-asset-version": "1.0.0.1",
        }
    )
    client.version_info = {
        "appVersion": "1.0.0",
        "dataVersion": "1.0.0.1",
        "assetVersion": "1.0.0.1",
        "appHash": "old-hash",
        "assetHash": "old-asset-hash",
    }
    client.fetch_system_data = Mock(
        return_value={
            "maintenanceStatus": "available",
            "appVersions": [
                {
                    "appVersion": "2.0.0",
                    "dataVersion": "2.0.0.1",
                    "assetVersion": "2.0.0.1",
                    "appVersionStatus": "available",
                    "appHash": "new-hash",
                }
            ],
        }
    )

    result = client.check_versions()

    assert result["new_version"] is True
    assert result["version_info"] == client.version_info
    assert result["version_info"]["appVersion"] == "2.0.0"
    assert "assetHash" not in result["version_info"]
    assert result["version_info"] is not client.version_info


@pytest.mark.parametrize("region", ["tw", "kr"])
def test_check_versions_noop_returns_version_info_snapshot(region):
    client = APIClient(region=region)
    client.version_info = {"appVersion": "1.0.0"}

    result = client.check_versions()

    assert result == {
        "maintenance": False,
        "new_version": False,
        "version_info": {"appVersion": "1.0.0"},
    }
    assert result["version_info"] is not client.version_info


@pytest.mark.parametrize("region", ["jp", "en"])
def test_check_versions_preserves_system_maintenance_with_input_version(region):
    client = APIClient(region=region)
    client.headers.update(
        {
            "x-app-version": "1.0.0",
            "x-data-version": "1.0.0.1",
            "x-asset-version": "1.0.0.1",
        }
    )
    client.version_info = {
        "appVersion": "1.0.0",
        "dataVersion": "1.0.0.1",
        "assetVersion": "1.0.0.1",
        "appVersionStatus": "available",
    }
    client.fetch_system_data = Mock(
        return_value={
            "maintenanceStatus": "maintenance_in",
            "appVersions": [
                {
                    "appVersion": "1.0.0",
                    "dataVersion": "1.0.0.1",
                    "assetVersion": "1.0.0.1",
                    "appVersionStatus": "available",
                }
            ],
        }
    )

    result = client.check_versions(
        {
            "appVersion": "1.0.0",
            "dataVersion": "1.0.0.1",
            "assetVersion": "1.0.0.1",
        }
    )

    assert result["maintenance"] is True
    assert result["new_version"] is False
    client.fetch_system_data.assert_called_once_with()


@pytest.mark.parametrize("region", ["jp", "en"])
def test_version_candidate_discovery_is_non_mutating(region):
    client = APIClient(region=region)
    client.headers.update(
        {
            "x-app-version": "1.0",
            "x-data-version": "data-old",
            "x-asset-version": "asset-old",
        }
    )
    client.version_info = {
        "appVersion": "1.0",
        "dataVersion": "data-old",
        "assetVersion": "asset-old",
        "appHash": "valid-hash",
    }
    client.master_split_paths = ["suite/master/old"]
    client._master_split_paths_version_identity = {
        "appVersion": "1.0",
        "dataVersion": "data-old",
        "assetVersion": "asset-old",
    }
    original_headers = deepcopy(client.headers)
    original_version = deepcopy(client.version_info)
    client.fetch_system_data = Mock(
        return_value={
            "maintenanceStatus": "available",
            "appVersions": [
                {
                    "appVersion": "1.0",
                    "dataVersion": "data-new",
                    "assetVersion": "asset-new",
                    "appVersionStatus": "available",
                }
            ],
        }
    )

    result = client._discover_version_candidate()

    assert result["new_version"] is True
    assert result["candidate_version_info"]["dataVersion"] == "data-new"
    assert client.headers == original_headers
    assert client.version_info == original_version
    assert client.master_split_paths == ["suite/master/old"]
    client.fetch_system_data.assert_called_once_with()


@pytest.mark.parametrize("region", ["jp", "en"])
def test_update_snapshot_reuses_matching_auth_split_context(region):
    client = APIClient(region=region)
    candidate = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
        "appVersionStatus": "available",
    }
    identity = {
        key: candidate[key] for key in ("appVersion", "dataVersion", "assetVersion")
    }
    client.version_info = {**candidate, "appHash": "valid-hash", "assetHash": "cached"}
    client.headers["x-app-version"] = "1.0"
    client.master_split_paths = ["suite/master/a", "suite/master/b"]
    client._master_split_paths_version_identity = identity
    client.fetch_system_data = Mock(
        return_value={"appVersions": [candidate], "maintenanceStatus": "available"}
    )
    client.refresh_master_split_paths = Mock()

    snapshot = client.update_snapshot()

    assert snapshot["candidate_version_info"]["dataVersion"] == "data-1"
    assert snapshot["candidate_version_info"]["assetHash"] == "cached"
    assert snapshot["master_split_paths"] == ["suite/master/a", "suite/master/b"]
    assert snapshot["split_path_version_identity"] == identity
    assert snapshot["split_path_context_digest"] == client._split_path_context_digest()
    client.fetch_system_data.assert_called_once_with()
    client.refresh_master_split_paths.assert_not_called()
    snapshot["master_split_paths"].append("caller-mutation")
    assert "caller-mutation" not in client.master_split_paths


@pytest.mark.parametrize("region", ["jp", "en"])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("asset_version", ["asset-1", "asset-2"])
def test_snapshot_asset_hash_after_same_app_refresh(region, explicit, asset_version):
    client = APIClient(region=region)
    client.account_info = {"userId": "user"}
    client.headers["x-app-version"] = "1.0"
    client.version_info = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
        "assetHash": "stale",
    }
    client.master_split_paths = ["old"]
    client._master_split_paths_version_identity = client._auth_version_identity(
        client.version_info
    )
    candidate = {
        "appVersion": "1.0",
        "appVersionStatus": "available",
        "dataVersion": "data-2",
        "assetVersion": asset_version,
    }
    if explicit:
        candidate["assetHash"] = "system"
    client.fetch_system_data = Mock(
        return_value={"appVersions": [candidate], "maintenanceStatus": "available"}
    )

    def refresh():
        client.version_info = {**candidate, "assetHash": "fresh"}
        client.master_split_paths = ["new"]
        client._master_split_paths_version_identity = client._auth_version_identity(
            client.version_info
        )

    client.refresh_master_split_paths = Mock(side_effect=refresh)
    result = client.update_snapshot()["candidate_version_info"]
    assert result["assetVersion"] == asset_version
    assert result["assetHash"] == ("system" if explicit else "fresh")
    assert ("assetHash" in candidate) == explicit
    client.refresh_master_split_paths.assert_called_once_with()
    client.fetch_system_data.assert_called_once_with()


def test_update_snapshot_conditionally_refreshes_mismatched_auth_context():
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    candidate = {
        "appVersion": "2.0",
        "dataVersion": "data-2",
        "assetVersion": "asset-2",
        "appVersionStatus": "available",
    }
    identity = {
        key: candidate[key] for key in ("appVersion", "dataVersion", "assetVersion")
    }
    client.version_info = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
        "appHash": "old-hash",
    }
    client.master_split_paths = ["suite/master/old"]
    client._master_split_paths_version_identity = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
    }
    client.fetch_system_data = Mock(
        return_value={"appVersions": [candidate], "maintenanceStatus": "available"}
    )

    def refresh_context():
        client.master_split_paths = ["suite/master/new"]
        client._master_split_paths_version_identity = identity
        client.version_info = {**candidate, "appHash": "new-hash"}

    client.refresh_master_split_paths = Mock(side_effect=refresh_context)

    snapshot = client.update_snapshot()

    assert snapshot["candidate_version_info"]["appHash"] == "new-hash"
    assert snapshot["master_split_paths"] == ["suite/master/new"]
    assert snapshot["split_path_version_identity"] == identity
    client.fetch_system_data.assert_called_once_with()
    client.refresh_master_split_paths.assert_called_once_with()


def test_update_snapshot_fails_closed_when_auth_context_stays_mismatched():
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    candidate = {
        "appVersion": "2.0",
        "dataVersion": "data-2",
        "assetVersion": "asset-2",
        "appVersionStatus": "available",
    }
    client.master_split_paths = ["suite/master/old"]
    client._master_split_paths_version_identity = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
    }
    client.fetch_system_data = Mock(
        return_value={"appVersions": [candidate], "maintenanceStatus": "available"}
    )
    client.refresh_master_split_paths = Mock()

    with pytest.raises(RuntimeError, match="do not match the discovered version"):
        client.update_snapshot()

    client.fetch_system_data.assert_called_once_with()
    client.refresh_master_split_paths.assert_called_once_with()


def test_jp_403_refreshes_cookie_and_retries_without_xml_content_type(monkeypatch):
    client = APIClient(region="jp")
    rejected = Mock(spec=requests.Response)
    rejected.status_code = 403
    rejected.headers = {"content-type": "text/html"}
    rejected.content = b"Access denied"
    rejected.raise_for_status.side_effect = requests.HTTPError()
    accepted = Mock(spec=requests.Response)
    accepted.status_code = 200
    accepted.headers = {}
    accepted.content = b""
    accepted.raise_for_status.return_value = None

    client._send_api_request = Mock(side_effect=[rejected, accepted])
    client.init_cookie = Mock()

    assert client.call_pjsk_api("/system") is None
    client.init_cookie.assert_called_once_with()
    assert client._send_api_request.call_count == 2


def test_init_cookie_checks_status_and_stores_set_cookie(monkeypatch):
    response = Mock(status_code=200, headers={"set-cookie": "session-cookie"})
    monkeypatch.setattr(requests, "post", Mock(return_value=response))

    client = APIClient(region="jp")
    client.init_cookie()

    response.raise_for_status.assert_called_once_with()
    assert client.headers["cookie"] == "session-cookie"
    assert requests.post.call_args.kwargs["allow_redirects"] is False


def test_init_cookie_missing_set_cookie_is_bounded_error(monkeypatch):
    response = Mock(status_code=200, headers={})
    monkeypatch.setattr(requests, "post", Mock(return_value=response))

    with pytest.raises(RuntimeError, match="missing Set-Cookie"):
        APIClient(region="jp").init_cookie()

    response.raise_for_status.assert_called_once_with()


def test_init_cookie_rejects_redirect_without_following(monkeypatch):
    response = Mock(status_code=302, headers={"location": "https://secret.example"})
    monkeypatch.setattr(requests, "post", Mock(return_value=response))

    with pytest.raises(RuntimeError, match=r"redirect refused.*302"):
        APIClient(region="jp").init_cookie()

    response.raise_for_status.assert_not_called()
    assert requests.post.call_args.kwargs["allow_redirects"] is False


def test_init_cookie_request_error_does_not_expose_upstream_details(monkeypatch):
    monkeypatch.setattr(
        requests,
        "post",
        Mock(side_effect=requests.ConnectionError("upstream-secret-response")),
    )

    with pytest.raises(RuntimeError) as excinfo:
        APIClient(region="jp").init_cookie()

    assert str(excinfo.value) == "Cookie initialization request failed"
    assert "upstream-secret-response" not in str(excinfo.value)


def test_init_cookie_http_error_does_not_expose_upstream_details(monkeypatch):
    response = Mock(status_code=500, headers={})
    response.raise_for_status.side_effect = requests.HTTPError(
        "upstream-secret-response"
    )
    monkeypatch.setattr(requests, "post", Mock(return_value=response))

    with pytest.raises(RuntimeError) as excinfo:
        APIClient(region="jp").init_cookie()

    assert "500" in str(excinfo.value)
    assert "upstream-secret-response" not in str(excinfo.value)


def test_call_pjsk_api_http_error_does_not_expose_response_data():
    client = APIClient(region="jp")
    response = Mock(status_code=500, content=b"not-encrypted")
    response.raise_for_status.side_effect = requests.HTTPError(
        "upstream-secret-response", response=response
    )
    client._send_api_request = Mock(return_value=response)
    decrypt_response = Mock(side_effect=ValueError("Invalid PKCS#7 padding"))
    client._decrypt_response_data = decrypt_response

    with pytest.raises(RuntimeError) as excinfo:
        client.call_pjsk_api("/system", retry_policy=RetryPolicy.NEVER)

    error = str(excinfo.value)
    assert error == "PJSK API request failed (HTTP 500)"
    assert "upstream-secret-response" not in error
    assert "Invalid PKCS#7 padding" not in error
    decrypt_response.assert_called_once_with(response)


def test_redirect_does_not_persist_session_token_and_is_rejected(monkeypatch):
    client = APIClient(region="jp")
    client.headers["x-session-token"] = "existing-token"
    response = Mock(
        status_code=302,
        headers={
            "location": "https://malicious.example/",
            "x-session-token": "malicious-token",
        },
    )
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)

    with pytest.raises(RuntimeError, match=r"PJSK API request failed \(HTTP 302\)"):
        client.call_pjsk_api("/system", retry_policy=RetryPolicy.NEVER)

    assert client.headers["x-session-token"] == "existing-token"
    assert request.call_args.kwargs["allow_redirects"] is False


def test_non_redirect_response_persists_session_token(monkeypatch):
    client = APIClient(region="jp")
    response = Mock(status_code=200, headers={"x-session-token": "new-token"})
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)

    client._send_api_request("/system", "get", None)

    assert client.headers["x-session-token"] == "new-token"


def test_post_426_invokes_handler_but_does_not_replay_request(monkeypatch):
    """Regression: non-idempotent HTTP 426 must run recovery side effects."""
    client = APIClient(region="jp")
    response = Mock(status_code=426, headers={}, content=b"not-encrypted")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(client, "_encrypt_request_body", lambda method, body: b"data")
    monkeypatch.setattr(api_client, "sleep", Mock())

    handler = Mock(return_value=True)
    client._handle_http_error_retry = handler
    decrypt_response = Mock(side_effect=ValueError("Invalid PKCS#7 padding"))
    client._decrypt_response_data = decrypt_response

    with pytest.raises(RuntimeError, match="HTTP 426"):
        client.call_pjsk_api("/user", "post", {"action": "do"})

    handler.assert_called_once_with(response, None, endpoint="/user")
    decrypt_response.assert_called_once_with(response)
    assert request.call_count == 1


def test_bypass_error_recovery_does_not_invoke_handler_or_replay(monkeypatch):
    client = APIClient(region="jp")
    response = Mock(status_code=426, headers={}, content=b"not-encrypted")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(client, "_encrypt_request_body", lambda method, body: b"data")
    wait = Mock()
    monkeypatch.setattr(client, "_wait_before_retry", wait)
    handler = Mock(return_value=True)
    client._handle_http_error_retry = handler

    with pytest.raises(RuntimeError, match="HTTP 426"):
        client.call_pjsk_api(
            "/system",
            "get",
            retry_policy=RetryPolicy.IDEMPOTENT,
            bypass_error_recovery=True,
        )

    handler.assert_not_called()
    request.assert_called_once()
    wait.assert_not_called()


@pytest.mark.parametrize(
    ("status_code", "error_payload"),
    [
        (406, {"errorCode": "rule_not_agreement"}),
        (403, {"errorCode": "session_error"}),
    ],
)
def test_call_pjsk_api_decodes_recovery_error_payload_and_replays(
    status_code, error_payload
):
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    rejected = Mock(status_code=status_code, headers={}, content=b"encrypted-error")
    rejected.raise_for_status.side_effect = requests.HTTPError(response=rejected)
    succeeded = Mock(status_code=200, headers={}, content=b"encrypted-success")
    succeeded.raise_for_status.return_value = None
    events = []
    responses = iter([rejected, succeeded])

    def send_request(*args):
        events.append("send")
        return next(responses)

    original_handler = client._handle_http_error_retry

    def recover(response, response_data, *, endpoint=None):
        events.append("recovery")
        return original_handler(response, response_data, endpoint=endpoint)

    recovery = Mock(side_effect=recover)
    client._handle_http_error_retry = recovery
    client._send_api_request = Mock(side_effect=send_request)
    client._encrypt_request_body = Mock(return_value=b"encrypted-request")
    client._decrypt_response_data = Mock(side_effect=[error_payload, {"ok": True}])
    client._wait_before_retry = Mock(side_effect=lambda *args: events.append("wait"))
    client.accept_agreement = Mock()
    client.login = Mock()

    result = client.call_pjsk_api(
        "/user/profile", "get", retry_policy=RetryPolicy.IDEMPOTENT
    )

    assert result == {"ok": True}
    recovery.assert_called_once_with(rejected, error_payload, endpoint="/user/profile")
    assert events == ["send", "recovery", "wait", "send"]
    if status_code == 406:
        client.accept_agreement.assert_called_once_with()
    else:
        client.accept_agreement.assert_not_called()
    client.login.assert_called_once_with()
    assert client._send_api_request.call_count == 2


def test_auth_endpoint_426_skips_recursive_login(monkeypatch):
    """Regression: POST /user/auth 426 must not recurse via login()."""
    client = APIClient(region="kr")
    client.account_info = {"userId": "u"}
    login_mock = Mock()
    client.login = login_mock
    check_versions_mock = Mock()
    client.check_versions = check_versions_mock
    refresh_mock = Mock()
    client._refresh_tw_kr_asset_data_versions = refresh_mock

    response = Mock(status_code=426, headers={}, content=b"")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(client, "_encrypt_request_body", lambda method, body: b"data")
    monkeypatch.setattr(api_client, "sleep", Mock())
    monkeypatch.setattr(
        api_client,
        "get_app_ver_qooapp",
        Mock(return_value="100.0"),
    )

    with pytest.raises(RuntimeError, match="HTTP 426"):
        client.call_pjsk_api("/user/auth", "post", {"userID": 0})

    check_versions_mock.assert_called_once()
    refresh_mock.assert_called_once()
    login_mock.assert_not_called()
    assert request.call_count == 1


def test_426_recovery_aborts_nested_version_recovery(monkeypatch):
    """Regression: JP/EN version recovery must not recurse on a nested 426."""
    client = APIClient(region="jp")
    response = Mock(status_code=426, headers={}, content=b"")
    original_handler = client._handle_http_error_retry
    nested_result = {}

    def _recover(*, endpoint=None):
        nested_result["handled"] = original_handler(response, None, endpoint=endpoint)

    client._update_version_after_426 = _recover

    assert original_handler(response, None, endpoint="/system") is True
    assert nested_result["handled"] is False
    assert client._recovering_426 is False


def test_tw_kr_426_refreshes_asset_and_data_versions(monkeypatch):
    """Regression: TW/KR 426 must refresh data/asset headers, not only app."""
    client = APIClient(region="kr")
    client.headers["x-data-version"] = "OLD_DATA"
    client.headers["x-asset-version"] = "OLD_ASSET"
    system_data = {
        "maintenanceStatus": "normal",
        "appVersions": [
            {
                "appVersion": "100.0",
                "appVersionStatus": "available",
                "dataVersion": "NEW_DATA",
                "assetVersion": "NEW_ASSET",
            },
        ],
    }
    call_mock = Mock(return_value=system_data)
    monkeypatch.setattr(client, "call_pjsk_api", call_mock)

    client._refresh_tw_kr_asset_data_versions()

    assert client.headers["x-data-version"] == "NEW_DATA"
    assert client.headers["x-asset-version"] == "NEW_ASSET"
    assert client.version_info["dataVersion"] == "NEW_DATA"
    assert client.version_info["assetVersion"] == "NEW_ASSET"
    call_mock.assert_called_once_with(
        "/system", "get", retry_policy=RetryPolicy.NEVER, bypass_error_recovery=True
    )


def test_tw_kr_426_fallback_synchronizes_app_version(monkeypatch):
    """Regression: when QooApp returns an unavailable version and /system
    selects a fallback, the app version fields must be synchronized too."""
    client = APIClient(region="kr")
    client.headers["x-app-version"] = "OLD_APP"
    client.headers["x-data-version"] = "OLD_DATA"
    client.headers["x-asset-version"] = "OLD_ASSET"
    client.version_info = {
        "appVersion": "OLD_APP",
        "dataVersion": "OLD_DATA",
        "assetVersion": "OLD_ASSET",
    }
    system_data = {
        "maintenanceStatus": "normal",
        "appVersions": [
            {
                "appVersion": "200.0",
                "appVersionStatus": "available",
                "dataVersion": "NEW_DATA",
                "assetVersion": "NEW_ASSET",
            },
        ],
    }
    call_mock = Mock(return_value=system_data)
    monkeypatch.setattr(client, "call_pjsk_api", call_mock)

    client._refresh_tw_kr_asset_data_versions()

    # The QooApp version had no available match, so /system fell back to a
    # different available version; the app version must follow along.
    assert client.headers["x-app-version"] == "200.0"
    assert client.version_info["appVersion"] == "200.0"
    assert client.headers["x-data-version"] == "NEW_DATA"
    assert client.version_info["dataVersion"] == "NEW_DATA"
    assert client.headers["x-asset-version"] == "NEW_ASSET"
    assert client.version_info["assetVersion"] == "NEW_ASSET"
    call_mock.assert_called_once_with(
        "/system", "get", retry_policy=RetryPolicy.NEVER, bypass_error_recovery=True
    )


def test_tw_kr_426_system_refresh_propagates_waf_challenge(monkeypatch):
    """A WAF challenge on the probe is not swallowed as a best-effort failure."""
    client = APIClient(region="kr")
    monkeypatch.setattr(
        client, "call_pjsk_api", Mock(side_effect=WafChallengeError("challenge", 202))
    )

    with pytest.raises(WafChallengeError):
        client._refresh_tw_kr_asset_data_versions()

    assert client._refreshing_426_system is False


def test_tw_kr_426_system_refresh_is_reentry_guarded(monkeypatch):
    """The system probe must not recurse if re-entered during 426 recovery."""
    client = APIClient(region="kr")
    client._refreshing_426_system = True
    spy = Mock()
    monkeypatch.setattr(client, "call_pjsk_api", spy)

    client._refresh_tw_kr_asset_data_versions()

    spy.assert_not_called()


def test_tw_kr_426_system_probe_bypasses_426_recovery(monkeypatch):
    """Regression: a 426 on the /system probe must not invoke version
    recovery or login. The probe's error recovery is bypassed entirely, so
    a 426 during the probe cannot recurse into ``_update_version_after_426``."""
    client = APIClient(region="kr")
    client.account_info = {"userId": "u"}
    update_426_mock = Mock()
    client._update_version_after_426 = update_426_mock
    login_mock = Mock()
    client.login = login_mock

    captured: dict = {}

    def _probe_426(endpoint, method="get", body="", retry_policy=None, **kwargs):
        if endpoint == "/system":
            captured.update(kwargs)
            raise RuntimeError("PJSK API request failed (HTTP 426)")
        raise AssertionError("unexpected endpoint during probe")

    client.call_pjsk_api = Mock(side_effect=_probe_426)
    monkeypatch.setattr(api_client, "get_app_ver_qooapp", Mock(return_value="100.0"))

    client._refresh_tw_kr_asset_data_versions()

    update_426_mock.assert_not_called()
    login_mock.assert_not_called()
    assert captured.get("bypass_error_recovery") is True


def test_tw_kr_426_system_refresh_survives_missing_app_versions(monkeypatch):
    """A malformed / no appVersions system response must not raise."""
    client = APIClient(region="kr")
    call_mock = Mock(return_value={"maintenanceStatus": "normal"})
    monkeypatch.setattr(client, "call_pjsk_api", call_mock)

    client._refresh_tw_kr_asset_data_versions()

    call_mock.assert_called_once()


def test_tw_kr_426_full_headers_refreshed_and_login_called(monkeypatch):
    """Non-auth TW/KR 426 refreshes full headers then re-logs in once."""
    client = APIClient(region="kr")
    client.account_info = {"userId": "u"}
    client.headers["x-data-version"] = "OLD_DATA"
    client.headers["x-asset-version"] = "OLD_ASSET"
    login_mock = Mock()
    client.login = login_mock
    check_versions_mock = Mock()
    client.check_versions = check_versions_mock

    system_data = {
        "maintenanceStatus": "normal",
        "appVersions": [
            {
                "appVersion": "100.0",
                "appVersionStatus": "available",
                "dataVersion": "NEW_DATA",
                "assetVersion": "NEW_ASSET",
            },
        ],
    }

    def _fake_call(endpoint, method="get", body="", retry_policy=None, **kwargs):
        if endpoint == "/system":
            return system_data
        raise AssertionError("unexpected call")

    client.call_pjsk_api = Mock(side_effect=_fake_call)
    monkeypatch.setattr(api_client, "get_app_ver_qooapp", Mock(return_value="100.0"))

    client._update_version_after_426(endpoint="/user/profile")

    assert client.headers["x-data-version"] == "NEW_DATA"
    assert client.headers["x-asset-version"] == "NEW_ASSET"
    check_versions_mock.assert_called_once()
    login_mock.assert_called_once()


@pytest.mark.parametrize(
    "auth_endpoint",
    [
        "/user/12345/auth?refreshUpdatedResources=False",
        "/user/auth",
    ],
)
def test_auth_endpoint_426_skips_login_jp_en(monkeypatch, auth_endpoint):
    """JP/EN auth endpoints must not recurse via login() on 426."""
    client = APIClient(region="jp")
    client.account_info = {"userId": "u"}
    login_mock = Mock()
    client.login = login_mock
    check_versions_mock = Mock()
    client.check_versions = check_versions_mock

    response = Mock(status_code=426, headers={}, content=b"")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(client, "_encrypt_request_body", lambda method, body: b"data")
    monkeypatch.setattr(api_client, "sleep", Mock())
    monkeypatch.setattr(
        api_client,
        "get_app_ver_and_hash_jp",
        Mock(
            return_value={
                "appVersion": "100.0",
                "dataVersion": "100.0",
                "assetVersion": "100.0",
                "appHash": "abc",
            }
        ),
    )

    with pytest.raises(RuntimeError, match="HTTP 426"):
        client.call_pjsk_api(auth_endpoint, "put", {"credential": "c"})

    check_versions_mock.assert_called_once()
    login_mock.assert_not_called()
    assert request.call_count == 1


def test_non_auth_426_still_calls_login_when_account_present(monkeypatch):
    """Non-auth endpoints must still re-login on 426.

    GET uses IDEMPOTENT policy, so the retry loop runs multiple times.
    We only need to verify login and check_versions were invoked.
    """
    client = APIClient(region="jp")
    client.account_info = {"userId": "u"}
    login_mock = Mock()
    client.login = login_mock
    check_versions_mock = Mock()
    client.check_versions = check_versions_mock

    response = Mock(status_code=426, headers={}, content=b"")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(client, "_encrypt_request_body", lambda method, body: b"data")
    monkeypatch.setattr(api_client, "sleep", Mock())
    monkeypatch.setattr(
        api_client,
        "get_app_ver_and_hash_jp",
        Mock(
            return_value={
                "appVersion": "100.0",
                "dataVersion": "100.0",
                "assetVersion": "100.0",
                "appHash": "abc",
            }
        ),
    )

    with pytest.raises(RuntimeError, match="HTTP 426"):
        client.call_pjsk_api("/user/profile", "get")

    check_versions_mock.assert_called()
    login_mock.assert_called()


def test_post_network_failure_is_not_retried(monkeypatch):
    client = APIClient(region="jp")
    request = Mock(side_effect=requests.ConnectionError("unknown outcome"))
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(client, "_encrypt_request_body", lambda method, body: b"data")
    monkeypatch.setattr(api_client, "sleep", Mock())

    with pytest.raises(RuntimeError, match="PJSK API request failed"):
        client.call_pjsk_api("/user", "post", {"platform": "iOS"})

    assert request.call_count == 1


@pytest.mark.parametrize(
    ("method", "policy", "expected_attempts"),
    [
        ("get", None, 2),
        ("post", None, 1),
        ("post", RetryPolicy.IDEMPOTENT, 2),
        ("get", RetryPolicy.NEVER, 1),
    ],
)
def test_retry_policy_defaults_and_overrides_preserve_retry_counts(
    monkeypatch, method, policy, expected_attempts
):
    client = APIClient(region="jp")
    monkeypatch.setattr(api_client.Config, "MAX_API_RETRIES", 1)
    monkeypatch.setattr(api_client, "sleep", Mock())
    failed = Mock(status_code=500, headers={}, content=b"")
    failed.raise_for_status.side_effect = requests.HTTPError(response=failed)
    succeeded = Mock(status_code=200, headers={}, content=b"")
    succeeded.raise_for_status.return_value = None
    send_request = Mock(side_effect=[failed, succeeded])
    client._send_api_request = send_request
    client._encrypt_request_body = Mock(return_value=None)
    client._decrypt_response_data = Mock(return_value=None)

    if expected_attempts == 2:
        assert client.call_pjsk_api("/retry-check", method, retry_policy=policy) is None
    else:
        with pytest.raises(RuntimeError, match="HTTP 500"):
            client.call_pjsk_api("/retry-check", method, retry_policy=policy)

    assert send_request.call_count == expected_attempts


def test_idempotent_post_encrypts_once_and_reuses_request_id(monkeypatch):
    client = APIClient(region="jp")
    monkeypatch.setattr(api_client.Config, "MAX_API_RETRIES", 1)
    monkeypatch.setattr(api_client, "sleep", Mock())
    monkeypatch.setattr(api_client.random, "uniform", lambda low, high: 0)
    response = Mock(status_code=200, headers={}, content=b"")
    response.raise_for_status.return_value = None
    client._encrypt_request_body = Mock(return_value=b"encrypted-body")
    client._decrypt_response_data = Mock(return_value={"ok": True})
    client._send_api_request = Mock(
        side_effect=[requests.ConnectionError("temporary"), response]
    )

    assert client.call_pjsk_api(
        "/retry-check", "post", {"once": True}, RetryPolicy.IDEMPOTENT
    ) == {"ok": True}

    client._encrypt_request_body.assert_called_once_with("post", {"once": True})
    request_ids = [call.args[3] for call in client._send_api_request.call_args_list]
    assert len(request_ids) == 2
    assert request_ids[0] == request_ids[1]


def test_get_transient_failure_retries_with_same_request_id(monkeypatch):
    client = APIClient(region="jp")
    response = Mock(status_code=200, headers={}, content=b"")
    response.raise_for_status.return_value = None
    request = Mock(
        side_effect=[requests.ConnectionError("temporary failure"), response]
    )
    sleep_mock = Mock()
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(api_client, "sleep", sleep_mock)
    monkeypatch.setattr(api_client.random, "uniform", lambda low, high: 0.75)

    assert client.call_pjsk_api("/system") is None

    assert request.call_count == 2
    request_ids = [
        call.kwargs["headers"]["x-request-id"] for call in request.call_args_list
    ]
    assert len(set(request_ids)) == 1
    sleep_mock.assert_called_once_with(0.75)


def test_get_429_respects_retry_after(monkeypatch):
    client = APIClient(region="jp")
    limited = Mock(status_code=429, headers={"Retry-After": "2.5"}, content=b"")
    limited.raise_for_status.side_effect = requests.HTTPError(response=limited)
    success = Mock(status_code=200, headers={}, content=b"")
    success.raise_for_status.return_value = None
    request = Mock(side_effect=[limited, success])
    sleep_mock = Mock()
    version_recovery = Mock()
    login = Mock()
    client._update_version_after_426 = version_recovery
    client.login = login
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(api_client, "sleep", sleep_mock)

    assert client.call_pjsk_api("/system") is None

    sleep_mock.assert_called_once_with(2.5)
    assert client.rate_limited is False
    version_recovery.assert_not_called()
    login.assert_not_called()


def test_system_426_recovery_refreshes_split_context_only_once(monkeypatch):
    """A /system 426 recovers normally, then snapshot uses that auth context."""
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    client.headers["x-app-version"] = "1.0"
    old_identity = {
        "appVersion": "0.9",
        "dataVersion": "data-old",
        "assetVersion": "asset-old",
    }
    client.version_info = {
        "appVersion": "0.9",
        "dataVersion": "data-old",
        "assetVersion": "asset-old",
        "appHash": "old-hash",
    }
    client.master_split_paths = ["suite/master/old"]
    client._master_split_paths_version_identity = old_identity
    new_identity = {
        "appVersion": "1.0",
        "dataVersion": "data-new",
        "assetVersion": "asset-new",
    }
    system_data = {
        "maintenanceStatus": "available",
        "appVersions": [
            {
                **new_identity,
                "appVersionStatus": "available",
            }
        ],
    }
    rejected = Mock(status_code=426, headers={}, content=b"")
    rejected.raise_for_status.side_effect = requests.HTTPError(response=rejected)
    accepted = Mock(status_code=200, headers={}, content=b"")
    accepted.raise_for_status.return_value = None
    client._send_api_request = Mock(side_effect=[rejected, accepted])
    client._encrypt_request_body = Mock(return_value=b"request")
    client._decrypt_response_data = Mock(side_effect=[None, system_data])
    client._wait_before_retry = Mock()
    client._refresh_suite_version_headers = Mock()
    client.check_versions = Mock()

    def recover_login():
        client.master_split_paths = ["suite/master/new"]
        client._master_split_paths_version_identity = new_identity
        client.version_info = {**new_identity, "appHash": "new-hash"}

    client.login = Mock(side_effect=recover_login)
    client.refresh_master_split_paths = Mock()

    snapshot = client.update_snapshot()

    candidate_identity = {
        key: snapshot["candidate_version_info"][key] for key in new_identity
    }
    assert candidate_identity == snapshot["split_path_version_identity"]
    assert snapshot["master_split_paths"] == ["suite/master/new"]
    assert snapshot["split_path_version_identity"] == new_identity
    assert client._send_api_request.call_count == 2
    client.check_versions.assert_called_once_with()
    client.login.assert_called_once_with()
    client.refresh_master_split_paths.assert_not_called()


def test_retry_after_http_date_is_supported(monkeypatch):
    response = Mock(
        status_code=429,
        headers={"Retry-After": "Thu, 13 Aug 2026 12:00:05 GMT"},
    )
    fixed_now = api_client.datetime(2026, 8, 13, 12, 0, 0, tzinfo=api_client.UTC)
    datetime_mock = Mock()
    datetime_mock.now.return_value = fixed_now
    monkeypatch.setattr(api_client, "datetime", datetime_mock)

    assert APIClient._retry_after_seconds(response) == pytest.approx(5.0)


def test_non_transient_get_400_is_not_retried(monkeypatch):
    client = APIClient(region="jp")
    response = Mock(status_code=400, headers={}, content=b"")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(api_client, "sleep", Mock())

    with pytest.raises(RuntimeError, match=r"HTTP 400"):
        client.call_pjsk_api("/system")

    assert request.call_count == 1


@pytest.mark.parametrize("action", ["captcha", " Verify "])
def test_jp_waf_challenge_fails_fast_without_cookie_or_session_recovery(
    monkeypatch, action
):
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    challenged = Mock(
        status_code=405,
        headers={"X-Amzn-Waf-Action": action, "content-type": "text/html"},
        content=b"",
    )
    challenged.raise_for_status.side_effect = requests.HTTPError(response=challenged)
    request = Mock(return_value=challenged)
    sleep_mock = Mock()
    client.init_cookie = Mock()
    client.login = Mock()
    client._update_version_after_426 = Mock()
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(api_client, "sleep", sleep_mock)

    with pytest.raises(WafChallengeError, match=r"HTTP 405, action=") as raised:
        client.call_pjsk_api("/system")

    assert raised.value.action == action.strip().lower()
    assert request.call_count == 1
    sleep_mock.assert_not_called()
    client.init_cookie.assert_not_called()
    client.login.assert_not_called()
    client._update_version_after_426.assert_not_called()
    assert client.rate_limited is False


def test_jp_silent_waf_challenge_raises_instead_of_returning_none(monkeypatch):
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    challenged = requests.Response()
    challenged.status_code = 202
    challenged.headers["X-Amzn-Waf-Action"] = "challenge"
    challenged.headers["content-type"] = "text/html"
    challenged._content = b"<html></html>"
    request = Mock(return_value=challenged)
    sleep_mock = Mock()
    client.init_cookie = Mock()
    client.login = Mock()
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(api_client, "sleep", sleep_mock)

    with pytest.raises(WafChallengeError, match=r"HTTP 202, action=challenge"):
        client.call_pjsk_api("/system")

    assert request.call_count == 1
    sleep_mock.assert_not_called()
    client.init_cookie.assert_not_called()
    client.login.assert_not_called()


def test_get_405_without_waf_header_keeps_generic_failure(monkeypatch):
    client = APIClient(region="jp")
    client.init_cookie = Mock()
    response = Mock(status_code=405, headers={}, content=b"")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    request = Mock(return_value=response)
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(api_client, "sleep", Mock())

    with pytest.raises(RuntimeError, match=r"HTTP 405\)") as raised:
        client.call_pjsk_api("/system")

    assert not isinstance(raised.value, WafChallengeError)
    assert request.call_count == 1
    client.init_cookie.assert_not_called()


def test_exhausted_get_429_is_not_reported_as_waf_challenge(monkeypatch):
    client = APIClient(region="jp")
    limited = Mock(
        status_code=429,
        headers={"Retry-After": "0", "x-amzn-waf-action": "captcha"},
        content=b"",
    )
    limited.raise_for_status.side_effect = requests.HTTPError(response=limited)
    request = Mock(return_value=limited)
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(api_client, "sleep", Mock())

    with pytest.raises(RuntimeError, match=r"HTTP 429") as raised:
        client.call_pjsk_api("/system")

    assert not isinstance(raised.value, WafChallengeError)
    assert request.call_count == api_client.Config.MAX_API_RETRIES + 1
    assert client.rate_limited is False


def test_jp_session_error_reauthenticates_instead_of_refreshing_cookie():
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    client.login = Mock()
    client.init_cookie = Mock()
    response = Mock(status_code=403)

    assert client._handle_http_error_retry(response, {"errorCode": "session_error"})
    client.login.assert_called_once_with()
    client.init_cookie.assert_not_called()


def test_session_error_during_login_skips_recursive_reauthentication(caplog):
    client = APIClient(region="en")
    client._authenticating = True
    response = Mock(status_code=403)

    assert not client._handle_http_error_retry(
        response, {"errorCode": "session_error"}, endpoint="/suite/user/account"
    )
    assert "endpoint_kind=suite_user" in caplog.text
    assert "skipping recursive login" in caplog.text


def test_login_clears_authentication_guard_after_failure():
    client = APIClient(region="en")
    client._authenticate = Mock(side_effect=RuntimeError("auth failed"))

    with pytest.raises(RuntimeError, match="auth failed"):
        client.login()

    assert client._authenticating is False


def _valid_tw_login_data(**overrides):
    data = {
        "appVersion": "1.0.0",
        "dataVersion": "1.0.0",
        "assetVersion": "1.0.0",
        "multiPlayVersion": "1.0.0",
        "cdnVersion": 275,
        "appVersionStatus": "available",
    }
    data.update(overrides)
    return data


@pytest.mark.parametrize("region", ["tw", "kr"])
def test_tw_kr_login_propagates_canonical_game_user_id_to_scoped_requests(region):
    client = APIClient(region=region)
    client.account_info = {
        "userId": "sdk-open-id",
        "loginInfo": {"accessToken": "access-token"},
        "deviceId": "device-id",
        "installId": "install-id",
        "userAgent": "user-agent",
        "deviceModel": "device-model",
        "osVersion": "os-version",
    }

    def respond(endpoint, method="get", body="", **kwargs):
        if endpoint == "/user/auth":
            return {"userId": 98765, "sessionToken": "initial-session"}
        if endpoint == "/user/98765/login":
            return _valid_tw_login_data()
        if endpoint == "/suite/user/98765":
            return {"userTutorial": {"tutorialStatus": "start"}}
        return {}

    client.call_pjsk_api = Mock(side_effect=respond)

    client.login()
    client.fetch_event_rank_border(42)

    endpoints = [call.args[0] for call in client.call_pjsk_api.call_args_list]
    assert client.account_info["userId"] == "98765"
    assert "/user/98765/login" in endpoints
    assert "/suite/user/98765" in endpoints
    assert "/user/98765/tutorial" in endpoints
    assert "/user/98765/event/42/ranking-border" in endpoints
    assert all("sdk-open-id" not in endpoint for endpoint in endpoints)


@pytest.mark.parametrize(
    ("region", "endpoint"),
    [
        ("jp", "/event/42/ranking-border"),
        ("en", "/event/42/ranking-border"),
        ("cn", "/user/self-user/event/42/ranking-border"),
        ("tw", "/user/self-user/event/42/ranking-border"),
        ("kr", "/user/self-user/event/42/ranking-border"),
    ],
)
def test_event_rank_border_endpoint_matches_region(region, endpoint):
    client = Mock()
    client.region = region
    client._user_id_for_api.return_value = "self-user"
    client.call_pjsk_api.return_value = {"borderRankings": []}

    assert APIClient.fetch_event_rank_border(client, 42) == {"borderRankings": []}
    client.call_pjsk_api.assert_called_once_with(endpoint)


@pytest.mark.parametrize("region", ["jp", "en"])
def test_jp_en_target_user_event_ranking_uses_target_user_query(region):
    client = Mock()
    client.region = region
    client._user_id_for_api.return_value = "self-user"
    client.call_pjsk_api.return_value = {"rankings": []}

    result = APIClient.fetch_user_event_ranking(client, "target-user", 42)

    assert result == {"rankings": []}
    client.call_pjsk_api.assert_called_once_with(
        "/user/self-user/event/42/ranking?targetUserId=target-user"
    )


@pytest.mark.parametrize("region", ["cn", "tw", "kr"])
def test_nuverse_target_user_event_ranking_is_rejected_without_request(region):
    client = Mock()
    client.region = region

    with pytest.raises(
        ValueError,
        match=f"^target user event ranking is not supported for region {region}$",
    ):
        APIClient.fetch_user_event_ranking(client, "target-user", 42)

    client.call_pjsk_api.assert_not_called()


@pytest.mark.parametrize(
    ("responses", "error_match"),
    [
        ([{"userId": 0, "sessionToken": "initial-session"}], "Invalid credential"),
        (
            [
                {"userId": 12345, "sessionToken": "initial-session"},
                _valid_tw_login_data(appVersionStatus=""),
            ],
            "Invalid TW login response",
        ),
    ],
)
def test_failed_tw_authentication_preserves_sdk_user_id(responses, error_match):
    client = APIClient(region="tw")
    client.account_info = {
        "userId": "sdk-open-id",
        "loginInfo": {"accessToken": "access-token"},
        "deviceId": "device-id",
        "installId": "install-id",
        "userAgent": "user-agent",
        "deviceModel": "device-model",
        "osVersion": "os-version",
    }
    client.call_pjsk_api = Mock(side_effect=responses)

    with pytest.raises(ValueError, match=error_match):
        client.login()

    assert client.account_info["userId"] == "sdk-open-id"


def test_failed_post_auth_tw_login_preserves_sdk_user_id():
    client = APIClient(region="tw")
    client.account_info = {
        "userId": "sdk-open-id",
        "loginInfo": {"accessToken": "access-token"},
        "deviceId": "device-id",
        "installId": "install-id",
        "userAgent": "user-agent",
        "deviceModel": "device-model",
        "osVersion": "os-version",
    }

    def respond(endpoint, method="get", body="", **kwargs):
        if endpoint == "/user/auth":
            return {"userId": 98765, "sessionToken": "initial-session"}
        if endpoint == "/user/98765/login":
            return _valid_tw_login_data()
        if endpoint == "/suite/user/98765":
            return {"userTutorial": {"tutorialStatus": "end"}}
        if endpoint == "/user/98765/invitation":
            raise RuntimeError("post-login refresh failed")
        return {}

    client.call_pjsk_api = Mock(side_effect=respond)

    with pytest.raises(RuntimeError, match="post-login refresh failed"):
        client.login()

    assert client.account_info["userId"] == "sdk-open-id"


@pytest.mark.parametrize("region", ["jp", "en"])
def test_jp_en_login_keeps_existing_user_id(monkeypatch, region):
    client = APIClient(region=region)
    user_id = "existing-user-id"
    monkeypatch.setattr(client, "_refresh_suite_version_headers", lambda: None)
    client.account_info = {
        "userId": user_id,
        "credential": "credential",
        "signature": "signature",
    }

    auth_data = {
        "sessionToken": "session-token",
        "appVersion": "1.0.0",
        "dataVersion": "1.0.0",
        "assetVersion": "1.0.0",
        "multiPlayVersion": "1.0.0",
    }

    def respond(endpoint, method="get", body="", **kwargs):
        if endpoint == f"/suite/user/{user_id}":
            return {"userTutorial": {"tutorialStatus": "end"}}
        return auth_data if endpoint != f"/user/{user_id}/invitation" else {}

    client.call_pjsk_api = Mock(side_effect=respond)

    client.login()

    assert client.account_info["userId"] == user_id


def test_hidden_auth_outcomes_are_paired_and_not_emitted_without_account():
    client = APIClient(region="jp")
    callback = Mock()
    client.lifecycle_callback = callback
    response = Mock(status_code=403)

    assert client._handle_http_error_retry(response, {"errorCode": "session_error"})
    callback.assert_not_called()

    client.account_info = {"userId": "user"}
    client.login = Mock()
    assert client._handle_http_error_retry(response, {"errorCode": "session_error"})
    events = [call.args[0] for call in callback.call_args_list]
    assert [event.kind for event in events] == [
        api_client.AuthTransitionKind.ATTEMPT,
        api_client.AuthTransitionKind.SUCCESS,
    ]
    assert events[0].transaction_id == events[1].transaction_id


def test_request_and_decrypt_allows_allowlisted_master_data_url(monkeypatch):
    client = APIClient(region="tw")
    resp = Mock(status_code=200, content=b"data")
    resp.raise_for_status.return_value = None
    monkeypatch.setattr(requests, "request", lambda *a, **k: resp)
    monkeypatch.setattr(api_client, "decrypt_msgpack", lambda c: c)

    # Nuverse base for tw is an https host serving master-data-<digits>.info
    from utils.constants import nuverse_master_data_base_url

    base = nuverse_master_data_base_url["tw"]
    url = f"{base}/master-data-60001.info"
    assert client.request_and_decrypt(url) == b"data"


def test_nuverse_master_data_base_urls_preserve_region_values():
    from utils.constants import nuverse_master_data_base_url

    assert nuverse_master_data_base_url == {
        "tw": "https://lf19-mkovscdn-sg.bytedgame.com/obj/sf-game-alisg/gdl_app_5245/MasterData/60001",
        "kr": "https://lf19-mkkr.bytedgame.com/obj/sf-game-alisg/gdl_app_292248/MasterData/60001",
        "cn": "https://lf9-mkcncdn-tos.dailygn.com/obj/sf-game-lf/gdl_app_5236/MasterData/60001",
    }


def test_request_and_decrypt_rejects_redirect_without_following(monkeypatch):
    response = Mock(status_code=302, content=b"redirect-body")
    monkeypatch.setattr(requests, "request", Mock(return_value=response))
    client = APIClient(region="tw")

    from utils.constants import nuverse_master_data_base_url

    url = f"{nuverse_master_data_base_url['tw']}/master-data-60001.info"
    with pytest.raises(RuntimeError, match=r"redirect refused.*302"):
        client.request_and_decrypt(url)

    assert requests.request.call_args.kwargs["allow_redirects"] is False
    response.raise_for_status.assert_not_called()


def test_request_and_decrypt_rejects_non_get():
    client = APIClient(region="tw")
    with pytest.raises(ValueError, match="only allows GET"):
        client.request_and_decrypt("https://x/master-data-1.info", method="post")


def test_request_and_decrypt_rejects_non_https():
    client = APIClient(region="tw")
    with pytest.raises(ValueError, match="https"):
        client.request_and_decrypt("http://x/master-data-1.info")


def test_request_and_decrypt_rejects_wrong_host():
    client = APIClient(region="tw")
    with pytest.raises(ValueError, match="allowlisted"):
        client.request_and_decrypt("https://evil.example.com/master-data-1.info")


def test_request_and_decrypt_rejects_bad_filename():
    client = APIClient(region="tw")
    from utils.constants import nuverse_master_data_base_url

    base = nuverse_master_data_base_url["tw"]
    with pytest.raises(ValueError, match="outside the allowlist"):
        client.request_and_decrypt(f"{base}/../secret.txt")


def test_request_and_decrypt_rejects_traversal():
    client = APIClient(region="tw")
    from utils.constants import nuverse_master_data_base_url

    base = nuverse_master_data_base_url["tw"]
    with pytest.raises(ValueError, match="outside the allowlist"):
        client.request_and_decrypt(f"{base}/../../etc/passwd")


def test_fetch_master_split_rejects_unallowlisted():
    client = APIClient(region="jp")
    client.master_split_paths = ["suite/master/valid"]
    with pytest.raises(ValueError, match="not in the allowlist"):
        client.fetch_master_split("suite/master/evil")


def test_fetch_master_split_allows_and_calls():
    client = APIClient(region="jp")
    client.master_split_paths = ["suite/master/valid"]
    client.call_pjsk_api = Mock(return_value={"k": "v"})
    result = client.fetch_master_split("suite/master/valid")
    assert result == {"k": "v"}
    client.call_pjsk_api.assert_called_once_with("/suite/master/valid")


def test_fetch_master_split_reauthenticates_once_for_stale_context():
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    old_identity = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
    }
    client.master_split_paths = ["suite/master/valid"]
    client._master_split_paths_version_identity = old_identity
    expected_digest = client._split_path_context_digest()
    client.master_split_paths = ["suite/master/stale"]
    client._master_split_paths_version_identity = {
        "appVersion": "2.0",
        "dataVersion": "data-2",
        "assetVersion": "asset-2",
    }
    client.call_pjsk_api = Mock(return_value={"ok": True})

    def restore_expected_context():
        client.master_split_paths = ["suite/master/valid"]
        client._master_split_paths_version_identity = old_identity

    client.refresh_master_split_paths = Mock(side_effect=restore_expected_context)

    result = client.fetch_master_split("suite/master/valid", expected_digest)

    assert result == {"ok": True}
    client.refresh_master_split_paths.assert_called_once_with()
    client.call_pjsk_api.assert_called_once_with("/suite/master/valid")


def test_fetch_master_split_fails_after_one_stale_context_refresh():
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    client.master_split_paths = ["suite/master/expected"]
    client._master_split_paths_version_identity = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
    }
    expected_digest = client._split_path_context_digest()
    client.master_split_paths = ["suite/master/current"]
    client._master_split_paths_version_identity = {
        "appVersion": "2.0",
        "dataVersion": "data-2",
        "assetVersion": "asset-2",
    }
    client.refresh_master_split_paths = Mock()
    client.call_pjsk_api = Mock()

    with pytest.raises(RuntimeError, match="remains stale after auth"):
        client.fetch_master_split("suite/master/expected", expected_digest)

    client.refresh_master_split_paths.assert_called_once_with()
    client.call_pjsk_api.assert_not_called()


def test_fetch_master_split_fails_closed_after_version_headers_change():
    client = APIClient(region="jp")
    client.account_info = {"userId": "user"}
    old_version_info = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
        "appHash": "hash-1",
    }
    client.version_info = old_version_info.copy()
    client.headers.update(
        {
            "x-app-version": old_version_info["appVersion"],
            "x-data-version": old_version_info["dataVersion"],
            "x-asset-version": old_version_info["assetVersion"],
            "x-app-hash": old_version_info["appHash"],
        }
    )
    client.master_split_paths = ["suite/master/valid"]
    client._master_split_paths_version_identity = {
        key: old_version_info[key]
        for key in ("appVersion", "dataVersion", "assetVersion")
    }
    old_digest = client._split_path_context_digest()
    assert old_digest is not None
    client.fetch_system_data = Mock(
        return_value={
            "maintenanceStatus": "available",
            "appVersions": [
                {
                    "appVersion": "2.0",
                    "dataVersion": "data-2",
                    "assetVersion": "asset-2",
                    "appVersionStatus": "available",
                    "appHash": "hash-2",
                }
            ],
        }
    )

    result = client.check_versions()

    assert result["new_version"] is True
    assert client.headers["x-app-version"] == "2.0"
    assert client.headers["x-data-version"] == "data-2"
    assert client.headers["x-asset-version"] == "asset-2"
    assert client.headers["x-app-hash"] == "hash-2"
    client.refresh_master_split_paths = Mock()
    client.call_pjsk_api = Mock()

    with pytest.raises(RuntimeError, match="remains stale after auth"):
        client.fetch_master_split("suite/master/valid", old_digest)

    client.refresh_master_split_paths.assert_called_once_with()
    client.call_pjsk_api.assert_not_called()


def test_fetch_master_split_rejects_context_changed_during_fetch():
    client = APIClient(region="jp")
    client.master_split_paths = ["suite/master/valid"]
    client._master_split_paths_version_identity = {
        "appVersion": "1.0",
        "dataVersion": "data-1",
        "assetVersion": "asset-1",
    }
    expected_digest = client._split_path_context_digest()

    def change_context(_endpoint):
        client.master_split_paths = ["suite/master/new"]
        client._master_split_paths_version_identity = {
            "appVersion": "2.0",
            "dataVersion": "data-2",
            "assetVersion": "asset-2",
        }
        return {"ok": True}

    client.call_pjsk_api = Mock(side_effect=change_context)

    with pytest.raises(RuntimeError, match="changed while fetching"):
        client.fetch_master_split("suite/master/valid", expected_digest)

    client.call_pjsk_api.assert_called_once_with("/suite/master/valid")


@pytest.mark.parametrize(
    "missing_key",
    ["deviceId", "installId", "userAgent", "deviceModel", "osVersion"],
)
def test_tw_kr_auth_rejects_missing_key_and_does_not_mutate_headers(missing_key):
    client = APIClient(region="tw")
    original_headers = dict(client.headers)
    client.account_info = {
        "userId": "u",
        "loginInfo": {"accessToken": "tok"},
        "deviceId": "device-id",
        "installId": "install-id",
        "userAgent": "user-agent",
        "deviceModel": "device-model",
        "osVersion": "os-version",
    }
    del client.account_info[missing_key]

    with pytest.raises(ValueError, match="missing keys"):
        client._authenticate()

    assert client.headers == original_headers


@pytest.mark.parametrize("region", ["jp", "en"])
def test_suite_auth_refreshes_current_version_headers(monkeypatch, region):
    client = APIClient(region=region)
    client.headers.update(
        {
            "x-app-version": "stale-app-version",
            "x-data-version": "stale-data-version",
            "x-asset-version": "stale-asset-version",
            "x-app-hash": "stale-app-hash",
        }
    )
    current = {
        "appVersion": "6.8.0",
        "dataVersion": "6.8.0.12",
        "assetVersion": "6.8.0.10",
        "appHash": "current-hash",
    }
    fetch = Mock(return_value=current)
    if region == "jp":
        monkeypatch.setattr(api_client, "get_app_ver_and_hash_jp", fetch)
    else:
        monkeypatch.setattr(api_client, "get_app_ver_and_hash_en", fetch)

    client._refresh_suite_version_headers()

    assert client.headers["x-app-version"] == current["appVersion"]
    assert client.headers["x-data-version"] == current["dataVersion"]
    assert client.headers["x-asset-version"] == current["assetVersion"]
    assert client.headers["x-app-hash"] == current["appHash"]
    fetch.assert_called_once_with()


@pytest.mark.parametrize("region", ["jp", "en"])
def test_suite_auth_refresh_uses_local_fallback_when_fetch_fails(monkeypatch, region):
    client = APIClient(region=region)
    client.headers.update(
        {
            "x-app-version": "stale-app-version",
            "x-data-version": "stale-data-version",
            "x-asset-version": "stale-asset-version",
            "x-app-hash": "stale-app-hash",
        }
    )
    fetch = Mock(side_effect=requests.Timeout("timed out"))
    if region == "jp":
        fallback = JP_FALLBACK_VERSION_INFO
        monkeypatch.setattr(api_client, "get_app_ver_and_hash_jp", fetch)
    else:
        fallback = EN_FALLBACK_VERSION_INFO
        monkeypatch.setattr(api_client, "get_app_ver_and_hash_en", fetch)

    client._refresh_suite_version_headers()

    assert client.headers["x-app-version"] == fallback["appVersion"]
    assert client.headers["x-data-version"] == fallback["dataVersion"]
    assert client.headers["x-asset-version"] == fallback["assetVersion"]
    assert client.headers["x-app-hash"] == fallback["appHash"]
    fetch.assert_called_once_with()


def test_en_426_retries_with_authoritative_version_headers(monkeypatch):
    client = APIClient(region="en")
    current = {
        "appVersion": "6.8.0",
        "dataVersion": "6.8.0.12",
        "assetVersion": "6.8.0.10",
        "appHash": "authoritative-hash",
    }
    fetch = Mock(return_value=current)
    monkeypatch.setattr(api_client, "get_app_ver_and_hash_en", fetch)
    client.check_versions = Mock()
    monkeypatch.setattr(client, "_encrypt_request_body", lambda method, body: b"data")
    monkeypatch.setattr(
        client, "_decrypt_response_data", Mock(side_effect=[None, None])
    )
    monkeypatch.setattr(api_client, "sleep", Mock())

    rejected = Mock(status_code=426, headers={}, content=b"")
    rejected.raise_for_status.side_effect = requests.HTTPError(response=rejected)
    accepted = Mock(status_code=200, headers={}, content=b"")
    accepted.raise_for_status.return_value = None
    request_headers = []

    def fake_request(**kwargs):
        request_headers.append(dict(kwargs["headers"]))
        return rejected if len(request_headers) == 1 else accepted

    monkeypatch.setattr(requests, "request", fake_request)

    assert client.call_pjsk_api("/system") is None

    assert len(request_headers) == 2
    assert request_headers[1]["x-app-version"] == current["appVersion"]
    assert request_headers[1]["x-app-hash"] == current["appHash"]
    assert request_headers[1]["x-data-version"] == current["dataVersion"]
    assert request_headers[1]["x-asset-version"] == current["assetVersion"]
    fetch.assert_called_once_with()


@pytest.mark.parametrize("bad_device_id", [None, 0, False, "", 123])
def test_tw_kr_auth_rejects_malformed_device_id_and_does_not_mutate_headers(
    bad_device_id,
):
    client = APIClient(region="tw")
    original_headers = dict(client.headers)
    client.account_info = {
        "userId": "u",
        "loginInfo": {"accessToken": "tok"},
        "deviceId": bad_device_id,
        "installId": "install-id",
        "userAgent": "user-agent",
        "deviceModel": "device-model",
        "osVersion": "os-version",
    }

    with pytest.raises(ValueError, match="non-empty deviceId"):
        client._authenticate()

    assert client.headers == original_headers


@pytest.mark.parametrize(
    "field", ["installId", "userAgent", "deviceModel", "osVersion"]
)
@pytest.mark.parametrize("bad_value", [None, 0, False, "", 123])
def test_tw_kr_auth_rejects_malformed_fingerprint_field_and_does_not_mutate_headers(
    field, bad_value
):
    client = APIClient(region="tw")
    original_headers = dict(client.headers)
    client.account_info = {
        "userId": "u",
        "loginInfo": {"accessToken": "tok"},
        "deviceId": "device-id",
        "installId": "install-id",
        "userAgent": "user-agent",
        "deviceModel": "device-model",
        "osVersion": "os-version",
    }
    client.account_info[field] = bad_value

    with pytest.raises(ValueError, match=f"non-empty {field}"):
        client._authenticate()

    assert client.headers == original_headers


@pytest.mark.parametrize(
    "field",
    ["installId", "xIf", "xKc", "deviceModel", "osVersion", "userAgent"],
)
@pytest.mark.parametrize("bad_value", [None, 0, False, "", 123])
def test_jp_en_auth_rejects_malformed_fingerprint_field_and_does_not_mutate_headers(
    field, bad_value, monkeypatch
):
    client = APIClient(region="jp")
    monkeypatch.setattr(client, "_refresh_suite_version_headers", lambda: None)
    original_headers = dict(client.headers)
    client.account_info = {
        "userId": "u",
        "credential": "cred",
        "signature": "sig",
        "installId": "install-id",
        "xIf": "if-id",
        "xKc": "kc-id",
        "deviceModel": "device-model",
        "osVersion": "os-version",
        "userAgent": "user-agent",
    }
    client.account_info[field] = bad_value

    with pytest.raises(ValueError, match=f"non-empty {field}"):
        client._authenticate()

    assert client.headers == original_headers


def test_tw_kr_auth_rejects_missing_cdn_version_without_mutating_split_paths(
    monkeypatch,
):
    client = APIClient(region="tw")
    client.account_info = {
        "userId": "u",
        "loginInfo": {"accessToken": "tok"},
        "deviceId": "device-id",
        "installId": "install-id",
        "userAgent": "user-agent",
        "deviceModel": "device-model",
        "osVersion": "os-version",
    }
    # Seed a sentinel so accidental mutation of split paths is detectable.
    client.master_split_paths = ["PREVIOUS"]

    class _FakeAuthService:
        def __init__(self, transport):
            self._transport = transport

        def authenticate(self, credential):
            # Common fields valid, but no cdnVersion -> TW/KR validation must fail.
            return AuthenticationResult(
                {
                    "sessionToken": "sess",
                    "appVersion": "1",
                    "dataVersion": "1",
                    "assetVersion": "1",
                    "multiPlayVersion": "1",
                },
                ("split/path",),
            )

    monkeypatch.setattr(api_client, "GameAuthenticationService", _FakeAuthService)

    with pytest.raises(RuntimeError, match="Invalid login response"):
        client._authenticate()

    # A malformed TW/KR auth response must not leave split paths mutated.
    assert client.master_split_paths == ["PREVIOUS"]


def test_tw_kr_auth_records_split_paths_only_after_cdn_version_validation(
    monkeypatch,
):
    client = APIClient(region="tw")
    client.account_info = {
        "userId": "u",
        "loginInfo": {"accessToken": "tok"},
        "deviceId": "device-id",
        "installId": "install-id",
        "userAgent": "user-agent",
        "deviceModel": "device-model",
        "osVersion": "os-version",
    }
    client.master_split_paths = ["PREVIOUS"]

    class _FakeAuthService:
        def __init__(self, transport):
            self._transport = transport

        def authenticate(self, credential):
            return AuthenticationResult(
                {
                    "sessionToken": "sess",
                    "appVersion": "1",
                    "dataVersion": "1",
                    "assetVersion": "1",
                    "multiPlayVersion": "1",
                    "cdnVersion": "1",
                },
                ("split/path",),
            )

    monkeypatch.setattr(api_client, "GameAuthenticationService", _FakeAuthService)

    auth_data = client._authenticate()

    assert auth_data["sessionToken"] == "sess"
    assert client.master_split_paths == ["split/path"]


_TW_KR_ACCOUNT_INFO = {
    "userId": "sdk-open-id",
    "loginInfo": {"accessToken": "access-token"},
    "deviceId": "device-id",
    "installId": "install-id",
    "userAgent": "user-agent",
    "deviceModel": "device-model",
    "osVersion": "os-version",
}


@pytest.mark.parametrize("region", ["tw", "kr"])
def test_tw_kr_auth_sends_published_app_identity(monkeypatch, region):
    monkeypatch.setattr(
        api_client,
        "get_app_identity",
        lambda requested: {"appVersion": "6.4.1", "appHash": f"{requested}-hash"},
    )
    client = APIClient(region=region)
    client.account_info = dict(_TW_KR_ACCOUNT_INFO)
    sent = {}

    def respond(endpoint, method="get", body="", **kwargs):
        if endpoint == "/user/auth":
            sent["app_version"] = client.headers["x-app-version"]
            sent["app_hash"] = client.headers["x-app-hash"]
            return {"userId": 98765, "sessionToken": "session"}
        return _valid_tw_login_data()

    client.call_pjsk_api = Mock(side_effect=respond)

    client._authenticate()

    assert sent == {"app_version": "6.4.1", "app_hash": f"{region}-hash"}


@pytest.mark.parametrize("region", ["tw", "kr"])
def test_tw_kr_auth_keeps_configured_identity_without_feed(region):
    client = APIClient(region=region)
    configured = (client.headers["x-app-version"], client.headers["x-app-hash"])
    client.account_info = dict(_TW_KR_ACCOUNT_INFO)
    client.call_pjsk_api = Mock(
        side_effect=[
            {"userId": 98765, "sessionToken": "session"},
            _valid_tw_login_data(),
        ]
    )

    client._authenticate()

    assert (client.headers["x-app-version"], client.headers["x-app-hash"]) == configured


def test_tw_kr_426_prefers_published_identity_over_qooapp(monkeypatch):
    monkeypatch.setattr(
        api_client,
        "get_app_identity",
        lambda region: {"appVersion": "6.4.1", "appHash": "published-hash"},
    )
    qooapp = Mock(side_effect=AssertionError("QooApp must not be queried"))
    monkeypatch.setattr(api_client, "get_app_ver_qooapp", qooapp)
    client = APIClient(region="kr")
    client._refresh_tw_kr_asset_data_versions = Mock()
    client.check_versions = Mock()

    client._update_version_after_426(endpoint="/user/auth")

    assert client.headers["x-app-version"] == "6.4.1"
    assert client.headers["x-app-hash"] == "published-hash"
    client._refresh_tw_kr_asset_data_versions.assert_called_once_with()


def test_tw_kr_426_falls_back_to_qooapp_without_feed(monkeypatch):
    monkeypatch.setattr(api_client, "get_app_ver_qooapp", Mock(return_value="6.4.2"))
    client = APIClient(region="kr")
    configured_hash = client.headers["x-app-hash"]
    client._refresh_tw_kr_asset_data_versions = Mock()
    client.check_versions = Mock()

    client._update_version_after_426(endpoint="/user/auth")

    assert client.headers["x-app-version"] == "6.4.2"
    assert client.headers["x-app-hash"] == configured_hash


def _valid_jp_auth_response(**overrides):
    response = {
        "sessionToken": "new-session-token",
        "appVersion": "new-app-version",
        "dataVersion": "new-data-version",
        "assetVersion": "new-asset-version",
        "multiPlayVersion": "new-multiplay-version",
        "suiteMasterSplitPath": ["new/master/path"],
    }
    response.update(overrides)
    return response


def _seed_jp_client_session(client):
    client.account_info = {
        "userId": "jp-user",
        "credential": "credential",
        "signature": "signature",
    }
    client.headers.update(
        {
            "x-session-token": "previous-session-token",
            "x-app-version": "previous-app-version",
            "x-data-version": "previous-data-version",
            "x-asset-version": "previous-asset-version",
            "x-app-hash": "previous-app-hash",
        }
    )
    client.version_info = {
        "appVersion": "previous-app-version",
        "dataVersion": "previous-data-version",
        "assetVersion": "previous-asset-version",
        "appHash": "previous-app-hash",
    }
    client.master_split_paths = ["previous/master/path"]
    client._master_split_paths_version_identity = {
        "appVersion": "previous-app-version",
        "dataVersion": "previous-data-version",
        "assetVersion": "previous-asset-version",
    }
    client.user_info = {"name": "previous-user"}


def test_login_failure_after_auth_metadata_restores_previous_session(monkeypatch):
    client = APIClient(region="jp")
    _seed_jp_client_session(client)
    client._pending_game_user_id = 456
    monkeypatch.setattr(client, "_refresh_suite_version_headers", lambda: None)
    client.call_pjsk_api = Mock(return_value=_valid_jp_auth_response())
    client.fetch_suite_user = Mock(side_effect=RuntimeError("profile fetch failed"))
    previous_state = client._capture_session_state()
    headers = client.headers

    with pytest.raises(RuntimeError, match="profile fetch failed"):
        client.login()

    assert client._capture_session_state() == previous_state
    assert client.headers is headers
    assert client.protocol.headers is headers
    assert client._authenticating is False


@pytest.mark.parametrize("region", ["tw", "kr"])
def test_tw_kr_second_step_validation_failure_restores_session(region, monkeypatch):
    client = APIClient(region=region)
    client.account_info = dict(_TW_KR_ACCOUNT_INFO)
    client.headers["x-session-token"] = "previous-session-token"
    client.headers["x-install-id"] = "previous-install-id"
    client.version_info = {"appVersion": "previous-app-version"}
    client.master_split_paths = ["previous/master/path"]
    client.user_info = {"name": "previous-user"}
    client._pending_game_user_id = 654
    monkeypatch.setattr(api_client, "get_app_identity", lambda requested: None)
    previous_state = client._capture_session_state()
    headers = client.headers

    def respond(endpoint, method="get", body=""):
        if endpoint == "/user/auth":
            return {"userId": 98765, "sessionToken": "provisional-session-token"}
        assert endpoint == "/user/98765/login"
        assert client.headers["x-session-token"] == "provisional-session-token"
        return _valid_tw_login_data(appVersionStatus="")

    client.call_pjsk_api = Mock(side_effect=respond)

    with pytest.raises(ValueError, match=f"Invalid {region.upper()} login response"):
        client.login()

    assert client._capture_session_state() == previous_state
    assert client.headers is headers
    assert client.protocol.headers is headers


def test_post_login_failure_restores_pre_login_session(monkeypatch):
    client = APIClient(region="jp")
    _seed_jp_client_session(client)
    monkeypatch.setattr(client, "_refresh_suite_version_headers", lambda: None)
    client.call_pjsk_api = Mock(return_value=_valid_jp_auth_response())
    client.fetch_suite_user = Mock(
        return_value={"userTutorial": {"tutorialStatus": "end"}}
    )
    client._post_login_refresh = Mock(
        side_effect=RuntimeError("post-login refresh failed")
    )
    previous_state = client._capture_session_state()
    headers = client.headers

    with pytest.raises(RuntimeError, match="post-login refresh failed"):
        client.login()

    assert client._capture_session_state() == previous_state
    assert client.headers is headers
    assert client.protocol.headers is headers


def test_successful_login_commits_authentication_state(monkeypatch):
    client = APIClient(region="jp")
    _seed_jp_client_session(client)
    monkeypatch.setattr(client, "_refresh_suite_version_headers", lambda: None)
    client.call_pjsk_api = Mock(return_value=_valid_jp_auth_response())
    user_info = {"userTutorial": {"tutorialStatus": "end"}}
    client.fetch_suite_user = Mock(return_value=user_info)
    client._post_login_refresh = Mock()

    result = client.login()

    assert result is user_info
    assert client.headers["x-session-token"] == "new-session-token"
    assert client.headers["x-app-version"] == "new-app-version"
    assert client.version_info["appVersion"] == "new-app-version"
    assert client.version_info["dataVersion"] == "new-data-version"
    assert client.master_split_paths == ["new/master/path"]
    assert client._master_split_paths_version_identity == {
        "appVersion": "new-app-version",
        "dataVersion": "new-data-version",
        "assetVersion": "new-asset-version",
    }
    assert client.user_info is user_info
    assert client._pending_game_user_id is None


def test_426_recovery_failure_restores_pre_recovery_session():
    client = APIClient(region="jp")
    _seed_jp_client_session(client)
    client.account_info = {**client.account_info, "userId": "jp-user"}
    previous_state = client._capture_session_state()

    def fail_recovery(*, endpoint=None):
        client.headers["x-session-token"] = "recovery-token"
        client.version_info["appVersion"] = "recovery-app-version"
        client.master_split_paths = ["recovery/master/path"]
        raise RuntimeError("version recovery failed")

    client._update_version_after_426 = fail_recovery

    with pytest.raises(RuntimeError, match="version recovery failed"):
        client._handle_http_error_retry(
            Mock(status_code=426), None, endpoint="/user/profile"
        )

    assert client._capture_session_state() == previous_state
    assert client._recovering_426 is False
