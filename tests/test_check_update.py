"""Unit tests for checkUpdate behavior."""

import json
import weakref
from unittest.mock import Mock, call

import pytest

import check_update
from utils.git import GitOutcome


def test_generate_and_publish_requires_cycle_candidate_before_staging(monkeypatch):
    new_transaction_id = Mock(
        side_effect=RuntimeError("staging setup started without a candidate")
    )
    clear_staging = Mock()
    monkeypatch.setattr(check_update, "_CYCLE_CANDIDATE", None)
    monkeypatch.setattr(check_update, "new_transaction_id", new_transaction_id)
    monkeypatch.setattr(check_update, "_clear_staging_dir", clear_staging)

    with pytest.raises(RuntimeError, match="no version candidate"):
        check_update._generate_and_publish(daily=False)

    new_transaction_id.assert_not_called()
    clear_staging.assert_not_called()


@pytest.mark.parametrize("status", ["ok", "no_new_version", "generation_failed"])
def test_trim_only_after_successful_refresh(monkeypatch, status):
    release = Mock()
    monkeypatch.setattr(check_update, "_release_update_memory", release)
    monkeypatch.setattr(check_update, "_cycle_lock_paths", lambda: [])
    monkeypatch.setattr(
        check_update, "_run_with_authoritative_locks", Mock(return_value=status)
    )
    assert check_update._run_update_cycle(daily=False) == status
    assert release.call_count == int(status == "ok")


def test_collect_before_linux_trim(monkeypatch):
    calls = Mock()
    monkeypatch.setattr(check_update, "sys", Mock(platform="linux"))
    monkeypatch.setattr(check_update, "gc", calls)
    monkeypatch.setattr(check_update.ctypes, "CDLL", lambda _: calls)
    check_update._release_update_memory()
    assert calls.mock_calls == [call.collect(), call.malloc_trim(0)]


def test_trim_optional_on_other_libcs(monkeypatch):
    monkeypatch.setattr(check_update, "sys", Mock(platform="linux"))
    monkeypatch.setattr(check_update.ctypes, "CDLL", lambda _: object())
    check_update._release_update_memory()


def test_refresh_releases_each_table_after_i18n(monkeypatch, tmp_path):
    class Table(list):
        pass

    seen = []
    first = None

    def fetch(*args):
        nonlocal first
        records = Table([{"id": 1}])
        first = weakref.ref(records)
        return {"first": records, "second": [{"id": 2}]}

    def write(name, data):
        if name == "second.json":
            assert first() is None
        seen.append(name)

    def translate(key, data):
        if key == "first":
            assert first() is data
        seen.append(key)

    monkeypatch.setattr(check_update, "pjsk_region", "jp")
    monkeypatch.setattr(check_update, "masterdb_diff_folder_path", str(tmp_path))
    monkeypatch.setitem(check_update.update_options, "i18n", True)
    monkeypatch.setattr(check_update, "_fetch_master_data_by_region", fetch)
    monkeypatch.setattr(check_update, "_write_master_file", write)
    monkeypatch.setattr(check_update, "update_i18n_files", translate)
    candidate = {
        "appVersion": "1.0.0",
        "assetVersion": "1",
        "dataVersion": "1",
        "appHash": "test",
    }
    assert check_update.refresh_version(candidate) == candidate
    assert seen == ["versions.json", "first.json", "first", "second.json", "second"]


def test_merge_existing_file_data_replaces_matching_ids(tmp_path):
    file_path = tmp_path / "events.json"
    file_path.write_text(
        json.dumps(
            [
                {"id": 1, "name": "old one"},
                {"id": 2, "name": "old two"},
            ]
        )
    )

    result = check_update._merge_existing_file_data(
        str(file_path),
        [{"id": 2, "name": "new two"}, {"id": 3, "name": "new three"}],
        "id",
    )

    assert result == [
        {"id": 1, "name": "old one"},
        {"id": 2, "name": "new two"},
        {"id": 3, "name": "new three"},
    ]


def test_save_info_from_suite_user_refreshes_en_information_once(monkeypatch):
    client = Mock()
    client.request.side_effect = [
        {"userHomeBanners": [], "userInformations": []},
        {"informations": [{"id": 1}]},
    ]
    writes = []
    monkeypatch.setattr(check_update, "jsonrpc_client", client)
    monkeypatch.setattr(check_update, "pjsk_region", "en")
    monkeypatch.setattr(
        check_update, "_write_master_file", lambda *args: writes.append(args)
    )

    check_update.save_info_from_suite_user()

    assert client.request.call_args_list == [
        call("login_user_info"),
        call("fetch_information"),
    ]
    assert writes == [
        ("userHomeBanners.json", []),
        ("userInformations.json", [{"id": 1}]),
    ]


def test_save_info_from_suite_user_keeps_non_en_user_information_write(monkeypatch):
    client = Mock()
    client.request.return_value = {
        "userHomeBanners": [],
        "userInformations": [{"id": 1}],
    }
    writes = []
    monkeypatch.setattr(check_update, "jsonrpc_client", client)
    monkeypatch.setattr(check_update, "pjsk_region", "jp")
    monkeypatch.setattr(
        check_update, "_write_master_file", lambda *args: writes.append(args)
    )

    check_update.save_info_from_suite_user()

    assert writes == [
        ("userHomeBanners.json", []),
        ("userInformations.json", [{"id": 1}]),
    ]


def test_commit_master_diff_returns_pending_on_push_failure(monkeypatch):
    """A push failure must be reported as PENDING_PUSH while keeping the commit.

    The repository must NOT be deleted, recloned, reset, or force-pushed. The
    historical boolean contract (``__bool__``) maps an ``OK`` result to truthy
    and a ``PENDING_PUSH`` result to falsy, so production
    ``if commit_master_diff():`` paths still treat push failure as failure.
    """
    repo = Mock()
    repo.is_dirty.return_value = True
    # push_current_head returns a GitResult; emulate a PENDING_PUSH push.
    pending = check_update.GitResult(
        outcome=GitOutcome.PENDING_PUSH, reason="push_rejected", local_sha="abc"
    )
    monkeypatch.setattr(check_update, "push_current_head", Mock(return_value=pending))
    monkeypatch.setattr(check_update, "masterdb_diff_repo", repo)
    monkeypatch.setattr(
        check_update, "version_info", {"dataVersion": "1", "assetVersion": "1"}
    )
    # Ensure no destructive cleanup helpers are reachable from this path.
    monkeypatch.setattr(check_update, "check_git_folder", Mock())

    result = check_update.commit_master_diff()

    assert result.outcome is GitOutcome.PENDING_PUSH
    assert bool(result) is False
    repo.index.commit.assert_called_once()
    check_update.push_current_head.assert_called_once()
    # The repo must not be recloned/destroyed on push failure.
    check_update.check_git_folder.assert_not_called()


def test_commit_master_diff_returns_failed_on_commit_error(monkeypatch):
    """A commit (stage/commit) failure is distinct from a push failure."""
    repo = Mock()
    repo.is_dirty.return_value = True
    repo.index.commit.side_effect = RuntimeError("nothing staged")

    monkeypatch.setattr(check_update, "masterdb_diff_repo", repo)
    monkeypatch.setattr(
        check_update, "version_info", {"dataVersion": "1", "assetVersion": "1"}
    )
    monkeypatch.setattr(check_update, "push_current_head", Mock())

    result = check_update.commit_master_diff()

    assert result.outcome is GitOutcome.FAILED
    assert result.reason == "commit_failed"
    assert bool(result) is False
    # A failed commit must never attempt to push.
    check_update.push_current_head.assert_not_called()


def test_commit_master_diff_returns_nothing_to_do_when_clean(monkeypatch):
    repo = Mock()
    repo.is_dirty.return_value = False
    monkeypatch.setattr(check_update, "masterdb_diff_repo", repo)
    monkeypatch.setattr(
        check_update, "version_info", {"dataVersion": "1", "assetVersion": "1"}
    )
    monkeypatch.setattr(check_update, "push_current_head", Mock())

    result = check_update.commit_master_diff()

    assert result.outcome is GitOutcome.NOTHING_TO_DO
    repo.index.commit.assert_not_called()
    check_update.push_current_head.assert_not_called()


def test_commit_master_diff_returns_failed_when_repo_missing(monkeypatch):
    monkeypatch.setattr(check_update, "masterdb_diff_repo", None)
    monkeypatch.setattr(
        check_update, "version_info", {"dataVersion": "1", "assetVersion": "1"}
    )
    monkeypatch.setattr(check_update, "push_current_head", Mock())

    result = check_update.commit_master_diff()

    assert result.outcome is GitOutcome.FAILED
    assert result.reason == "repo_missing"
    check_update.push_current_head.assert_not_called()


def test_commit_master_diff_returns_failed_when_version_info_missing(monkeypatch):
    repo = Mock()
    repo.is_dirty.return_value = True
    monkeypatch.setattr(check_update, "masterdb_diff_repo", repo)
    monkeypatch.setattr(check_update, "version_info", None)
    monkeypatch.setattr(check_update, "push_current_head", Mock())

    result = check_update.commit_master_diff()

    assert result.outcome is GitOutcome.FAILED
    assert result.reason == "version_info_missing"
    repo.index.commit.assert_not_called()
    check_update.push_current_head.assert_not_called()


def test_commit_i18n_files_parity_with_master(monkeypatch):
    """i18n wrapper is symmetric with master: same structured contract."""
    repo = Mock()
    repo.is_dirty.return_value = True
    pending = check_update.GitResult(
        outcome=GitOutcome.PENDING_PUSH, reason="push_rejected", local_sha="abc"
    )
    monkeypatch.setattr(check_update, "push_current_head", Mock(return_value=pending))
    monkeypatch.setattr(check_update, "i18n_diff_repo", repo)
    monkeypatch.setattr(
        check_update, "version_info", {"dataVersion": "1", "assetVersion": "1"}
    )
    monkeypatch.setattr(check_update, "check_git_folder", Mock())

    result = check_update.commit_i18n_files()

    assert result.outcome is GitOutcome.PENDING_PUSH
    assert bool(result) is False
    repo.index.commit.assert_called_once()
    check_update.push_current_head.assert_called_once()
    check_update.check_git_folder.assert_not_called()


def test_commit_i18n_files_failed_when_repo_missing(monkeypatch):
    monkeypatch.setattr(check_update, "i18n_diff_repo", None)
    monkeypatch.setattr(
        check_update, "version_info", {"dataVersion": "1", "assetVersion": "1"}
    )
    monkeypatch.setattr(check_update, "push_current_head", Mock())

    result = check_update.commit_i18n_files()

    assert result.outcome is GitOutcome.FAILED
    assert result.reason == "repo_missing"


def test_get_splitted_master_data_uses_fetch_master_split(monkeypatch):
    import check_update as cu

    class FakeClient:
        def __init__(self):
            self.calls = []

        def request(self, method, params=None):
            self.calls.append((method, params))
            if method == "master_split_paths":
                return ["suite/master/a", "suite/master/b"]
            if params == ["suite/master/a"]:
                return {"cards": [{"id": 1}], "events": [{"id": 2}]}
            return {"cards": [{"id": 3}]}

    fake = FakeClient()
    monkeypatch.setattr(cu, "jsonrpc_client", fake)
    monkeypatch.setattr(cu, "pjsk_region", "jp")

    assert cu.get_splitted_master_data() == {
        "cards": [{"id": 3}],
        "events": [{"id": 2}],
    }

    assert ("master_split_paths", None) in fake.calls
    assert all(
        method == "fetch_master_split"
        for method, _ in fake.calls
        if method != "master_split_paths"
    )


def test_get_splitted_master_data_uses_retained_snapshot_context(monkeypatch):
    class FakeClient:
        def __init__(self):
            self.calls = []

        def request(self, method, params=None):
            self.calls.append((method, params))
            assert method == "fetch_master_split"
            return {"cards": [{"id": 1}]}

    fake = FakeClient()
    snapshot = {
        "master_split_paths": ["suite/master/a"],
        "split_path_context_digest": "d" * 64,
    }
    monkeypatch.setattr(check_update, "jsonrpc_client", fake)
    monkeypatch.setattr(check_update, "pjsk_region", "jp")

    result = check_update.get_splitted_master_data(snapshot)

    assert result == {"cards": [{"id": 1}]}
    assert fake.calls == [
        ("fetch_master_split", ["suite/master/a", "d" * 64]),
    ]


# --------------------------------------------------------------------------- #
# Deadline unit tests (cooperative update-cycle deadline)
# --------------------------------------------------------------------------- #


def test_deadline_disabled_never_expires():
    """A ``None`` deadline is disabled and never raises."""
    d = check_update.Deadline(None)
    assert d.enabled is False
    assert d.expired() is False
    d.check()  # must not raise


def test_deadline_valid_finite_nonnegative():
    """Finite non-negative seconds build an enabled, not-yet-expired deadline."""
    d = check_update.Deadline(3600)
    assert d.enabled is True
    assert d.expired() is False
    d.check()  # must not raise


def test_deadline_zero_is_expired_immediately():
    """A zero-second deadline is already expired at construction."""
    d = check_update.Deadline(0)
    assert d.enabled is True
    assert d.expired() is True
    with pytest.raises(check_update.CycleDeadlineExceeded):
        d.check()


def test_deadline_rejects_negative():
    with pytest.raises(ValueError):
        check_update.Deadline(-1)


def test_deadline_rejects_infinite():
    with pytest.raises(ValueError):
        check_update.Deadline(float("inf"))


def test_deadline_rejects_non_number():
    with pytest.raises(ValueError):
        check_update.Deadline("3600")


def test_deadline_expires_after_interval(monkeypatch):
    """A deadline expires once the monotonic budget elapses."""
    fake = {"t": 1000.0}
    monkeypatch.setattr(check_update, "_monotonic", lambda: fake["t"])
    d = check_update.Deadline(10)
    assert d.expired() is False
    fake["t"] = 1010.0
    assert d.expired() is True
    with pytest.raises(check_update.CycleDeadlineExceeded):
        d.check()


def test_fetch_simple_version_info_requires_cdn_version_for_cn_tw_kr(monkeypatch):
    monkeypatch.setattr(
        check_update, "check_update_versions_url", "http://example/versions"
    )
    payload = {"appVersion": "1", "dataVersion": "1", "assetVersion": "1"}

    for region in ("cn", "tw", "kr"):
        monkeypatch.setattr(check_update, "pjsk_region", region)
        resp = Mock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = payload
        monkeypatch.setattr(check_update.requests, "get", lambda *a, r=resp, **k: r)

        with pytest.raises(RuntimeError, match="Invalid simple version info response"):
            check_update.fetch_simple_version_info()


def test_fetch_simple_version_info_accepts_without_cdn_version_for_jp_en(monkeypatch):
    monkeypatch.setattr(
        check_update, "check_update_versions_url", "http://example/versions"
    )
    payload = {"appVersion": "1", "dataVersion": "1", "assetVersion": "1"}

    for region in ("jp", "en"):
        monkeypatch.setattr(check_update, "pjsk_region", region)
        resp = Mock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = payload
        monkeypatch.setattr(check_update.requests, "get", lambda *a, r=resp, **k: r)

        assert check_update.fetch_simple_version_info() == payload


def test_fetch_simple_version_info_accepts_cdn_version_for_cn_tw_kr(monkeypatch):
    monkeypatch.setattr(
        check_update, "check_update_versions_url", "http://example/versions"
    )
    payload = {
        "appVersion": "1",
        "dataVersion": "1",
        "assetVersion": "1",
        "cdnVersion": "1",
    }

    for region in ("cn", "tw", "kr"):
        monkeypatch.setattr(check_update, "pjsk_region", region)
        resp = Mock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = payload
        monkeypatch.setattr(check_update.requests, "get", lambda *a, r=resp, **k: r)

        assert check_update.fetch_simple_version_info() == payload


def test_validate_information_rejects_missing_informations_field(monkeypatch):
    """refresh_information indexes res["informations"], so it must be required."""
    monkeypatch.setattr(check_update, "pjsk_region", "jp")

    for response in ({}, {"userHomeBanners": []}, {"userInformations": []}):
        with pytest.raises(check_update.ResponseValidationError):
            check_update.validate_information(response)


def test_get_splitted_master_data_passes_mysekai_stamina_recovery_singleton(
    monkeypatch,
):
    """The JP/EN ``mysekaiStaminaRecovery`` dict singleton must survive the
    master-data boundary in check_update (no list coercion, no rejection)."""
    monkeypatch.setattr(check_update, "pjsk_region", "jp")
    mono = {
        "id": 1,
        "boostQuantity": 10,
        "recoveryBoostStamina": 20,
    }
    client = Mock()
    client.request.side_effect = [
        ["master/path"],  # master_split_paths
        {"cards": [{"id": 1}], "mysekaiStaminaRecovery": mono},  # fetch_master_split
    ]
    monkeypatch.setattr(check_update, "jsonrpc_client", client)

    master_data = check_update.get_splitted_master_data()

    assert master_data["mysekaiStaminaRecovery"] == mono
    # Ordinary list tables keep behaving as before through the boundary.
    assert master_data["cards"] == [{"id": 1}]


def test_get_splitted_master_data_rejects_unknown_dict_top_level_table(monkeypatch):
    """The fix must not relax to "any dict": an unknown dict-typed top-level
    table is still rejected at the master-data boundary."""
    monkeypatch.setattr(check_update, "pjsk_region", "jp")
    client = Mock()
    client.request.side_effect = [
        ["master/path"],
        {"unknownTable": {"x": 1}},
    ]
    monkeypatch.setattr(check_update, "jsonrpc_client", client)

    with pytest.raises(RuntimeError):
        check_update.get_splitted_master_data()


def test_convert_master_records_passthrough_object_records(monkeypatch):
    """Object records pass through unchanged."""
    monkeypatch.setattr(check_update, "pjsk_region", "tw")
    structures = {"cardCostume3ds": ["cardId", "costume3dId", "isInitialObtainHair"]}
    data = [{"cardId": 4, "costume3dId": 29001, "isInitialObtainHair": False}]

    out, last = check_update._convert_master_records_for_region(
        "cardCostume3ds", data, structures
    )

    assert out == data
    assert last == 0


def test_convert_master_records_converts_positional_records(monkeypatch):
    """Positional records decode against the table spec."""
    monkeypatch.setattr(check_update, "pjsk_region", "tw")
    structures = {"cardCostume3ds": ["cardId", "costume3dId", "isInitialObtainHair"]}

    out, last = check_update._convert_master_records_for_region(
        "cardCostume3ds", [[4, 29001, False]], structures
    )

    assert out == [{"cardId": 4, "costume3dId": 29001, "isInitialObtainHair": False}]
    assert last == 0


def test_overlay_positional_structures_decodes_nuverse_6_4_gacha(monkeypatch):
    """A 6.4.0 gachas record decodes with the layout validation selected."""
    from nuverse_positional_structures import NUVERSE_POSITIONAL_STRUCTURES

    monkeypatch.setattr(check_update, "pjsk_region", "cn")
    _, newest = check_update.select_nuverse_positional_structures({})
    names = [key if isinstance(key, str) else key[0] for key in newest["gachas"]]
    record: list = [None] * len(names)
    record[names.index("id")] = 1
    record[names.index("gachaCharacterBonusGroupId")] = 5
    record[names.index("gachaBonusId")] = 7
    record[names.index("gachaInformation")] = [1, "summary", "desc", "bubble", "text"]
    for nested in (
        "gachaCardRarityRates",
        "gachaDetails",
        "gachaBehaviors",
        "gachaPickups",
    ):
        record[names.index(nested)] = []
    structures = {"gachas": NUVERSE_POSITIONAL_STRUCTURES["gachas"]}

    version = check_update._overlay_positional_structures(
        structures, {"gachas": [record]}
    )
    out, _ = check_update._convert_master_records_for_region(
        "gachas", [record], structures
    )

    assert version == "6.4.0"
    assert out[0]["gachaCharacterBonusGroupId"] == 5
    assert out[0]["gachaBonusId"] == 7
    assert out[0]["gachaInformation"]["summary"] == "summary"


def test_convert_master_records_passthrough_raw_positional_table(monkeypatch):
    """Schema-less positional tables are published as raw arrays."""
    monkeypatch.setattr(check_update, "pjsk_region", "cn")
    data = [[1, 1, 1, 60.0]]
    structures = check_update.get_structures_for_app_ver("6.4.0")
    check_update._overlay_positional_structures(
        structures, {"billingShopItemRandomBoxGroups": data}
    )

    out, last = check_update._convert_master_records_for_region(
        "billingShopItemRandomBoxGroups", data, structures
    )

    assert out is data
    assert last is None


def test_convert_master_records_passthrough_compact_columnar_table(monkeypatch):
    """Compact columnar tables bypass positional conversion."""
    monkeypatch.setattr(check_update, "pjsk_region", "tw")
    data = {"__ENUM__": {}, "id": [1, 2]}

    out, last = check_update._convert_master_records_for_region(
        "compactResourceBoxes", data, {"compactResourceBoxes": ["id"]}
    )

    assert out is data
    assert last is None
