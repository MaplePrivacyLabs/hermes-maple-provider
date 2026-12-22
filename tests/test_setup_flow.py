"""Exercise the provider-owned `hermes model` flow with a temporary Hermes home."""

from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fakes.fake_maple_sdk import MapleError, json_response
from fixtures.support import BASE_URL, KEY, listing, model

KEY_ENV = "MAPLE_HERMES_API_KEY"
LIVE_MODEL = "maple-test-live-model"


@pytest.fixture
def wizard(profile, monkeypatch):
    from hermes_cli import model_setup_flows_common as common
    from hermes_cli.model_setup_flows import _profile_model_setup_flow

    flow = _profile_model_setup_flow("maple")
    assert flow is not None
    monkeypatch.delenv(KEY_ENV, raising=False)

    # Drive Hermes' own prompt and picker at their terminal boundaries. Reproduce
    # the visible text for capsys without echoing the user's masked answer.
    def answer(question):
        print(question)
        return KEY

    def choose(title, choices, **options):
        print(title, choices, options.get("description"))
        return next(i for i, row in enumerate(choices) if LIVE_MODEL in str(row))

    prompt = Mock(side_effect=answer)
    picker = Mock(side_effect=choose)
    monkeypatch.setattr("hermes_cli.setup.masked_secret_prompt", prompt)
    monkeypatch.setattr("hermes_cli.cli_output.line_input", pytest.fail)
    monkeypatch.setattr("hermes_cli.curses_ui.curses_radiolist", picker)
    monkeypatch.setattr(
        "hermes_cli.model_selection_guards.selection_warnings", lambda *a, **k: []
    )

    # The public persist_model_selection and note_setup_failure wrappers resolve
    # these sinks at call time, even if the provider imported the wrappers early.
    persist = Mock(wraps=common._persist_model)
    failure = Mock()
    monkeypatch.setattr(common, "_persist_model", persist)
    monkeypatch.setattr(common, "_note_setup_failure", failure)
    validate = Mock(
        spec=profile.validate_setup_api_key, wraps=profile.validate_setup_api_key
    )
    monkeypatch.setattr(profile, "validate_setup_api_key", validate)

    return SimpleNamespace(
        run=lambda: flow({}, "", Namespace()),
        prompt=prompt,
        picker=picker,
        validate=validate,
        persist=persist,
        failure=failure,
    )


def assert_private_output(capsys):
    output = capsys.readouterr()
    text = (output.out + output.err).lower()
    assert "maple.invalid" not in text
    assert "base url" not in text.replace("-", " ").replace("_", " ")
    assert KEY not in text
    return text


def test_setup_prompts_for_masked_key_and_saves_live_selection(
    wizard, sdk, capsys, monkeypatch
):
    from hermes_cli.config import get_env_value, load_config

    # Validation may prime the scoped cache or the picker may do its own lookup.
    for _ in range(2):
        sdk.enqueue(listing(model(LIVE_MODEL)))
    wizard.run()

    wizard.prompt.assert_called_once()
    assert "key" in wizard.prompt.call_args.args[0].lower()
    wizard.validate.assert_called_once_with(KEY, base_url=BASE_URL)
    assert sdk.requests
    assert all(
        (r.method, r.path, r.api_key) == ("GET", "/v1/models", KEY)
        for r in sdk.requests
    )
    wizard.picker.assert_called_once()
    text = assert_private_output(capsys)
    before_pick, model_id, _ = text.partition(LIVE_MODEL)
    assert model_id and "paid" in before_pick and "plan" in before_pick

    wizard.persist.assert_called_once()
    wizard.failure.assert_not_called()
    selection = load_config()["model"]
    assert (selection["provider"], selection["default"]) == ("maple", LIVE_MODEL)
    assert KEY not in str(selection)
    monkeypatch.delenv(KEY_ENV, raising=False)
    assert get_env_value(KEY_ENV) == KEY


def test_setup_rejected_key_notes_failure_without_model_selection(wizard, sdk, capsys):
    sdk.enqueue(json_response(401, {"error": {"message": "revoked key"}}))
    wizard.run()

    wizard.validate.assert_called_once_with(KEY, base_url=BASE_URL)
    assert [r.api_key for r in sdk.requests] == [KEY]
    wizard.picker.assert_not_called()
    wizard.persist.assert_not_called()
    wizard.failure.assert_called_once()
    assert_private_output(capsys)


def test_setup_empty_answer_does_not_probe_anonymously(wizard, sdk, capsys):
    wizard.prompt.side_effect = None
    wizard.prompt.return_value = ""
    sdk.enqueue(listing())
    wizard.run()

    wizard.prompt.assert_called_once()
    assert sdk.requests == []
    wizard.picker.assert_not_called()
    wizard.persist.assert_not_called()
    assert_private_output(capsys)


def test_validator_rejects_missing_key_even_with_ambient_credentials(profile, sdk):
    sdk.enqueue(listing())
    assert profile.validate_setup_api_key("", base_url=BASE_URL) is False
    assert sdk.requests == []


@pytest.mark.parametrize("outcome", [200, 401, 403, "Attestation", "Network"])
def test_validator_uses_explicit_key_and_returns_bool(profile, sdk, outcome):
    key = "maple-test-key-explicit"
    if outcome == 200:
        sdk.enqueue(listing())
    elif isinstance(outcome, int):
        sdk.enqueue(json_response(outcome, {"error": {"message": "denied"}}))
    else:
        sdk.enqueue(MapleError(outcome))

    assert profile.validate_setup_api_key(key, base_url=BASE_URL) is (outcome == 200)
    assert [(r.method, r.path, r.api_key) for r in sdk.requests] == [
        ("GET", "/v1/models", key)
    ]


def test_setup_reuses_validated_catalog_without_second_fetch(wizard, sdk, capsys):
    from hermes_cli.config import load_config

    def choose_fallback(title, choices, **options):
        print(title, choices, options.get("description"))
        return next(i for i, row in enumerate(choices) if LIVE_MODEL in str(row))

    wizard.picker.side_effect = choose_fallback
    # Validation succeeds (200), then subsequent live catalog fetch fails (503).
    sdk.enqueue(listing(model(LIVE_MODEL)))
    sdk.enqueue(json_response(503, {"error": {"message": "temporary outage"}}))

    wizard.run()

    wizard.validate.assert_called_once_with(KEY, base_url=BASE_URL)
    wizard.picker.assert_called_once()
    wizard.persist.assert_called_once()
    wizard.failure.assert_not_called()
    selection = load_config()["model"]
    assert (selection["provider"], selection["default"]) == ("maple", LIVE_MODEL)
    # setup reused validate's cached IDs; only one validation GET happened (503 enqueue unused)
    assert [(r.method, r.path, r.api_key) for r in sdk.requests] == [
        ("GET", "/v1/models", KEY)
    ]
    assert_private_output(capsys)


def test_setup_cancelled_prompt_notes_auth_failure_without_sdk_probe(
    wizard, sdk, capsys
):
    wizard.prompt.side_effect = KeyboardInterrupt
    wizard.run()

    assert sdk.requests == []
    wizard.picker.assert_not_called()
    wizard.persist.assert_not_called()
    wizard.failure.assert_called_once_with("auth")
    assert_private_output(capsys)


@pytest.mark.parametrize("outcome", ["Timeout", "Protocol", "error_envelope_200"])
def test_validator_returns_false_on_transport_errors_and_error_envelope(
    profile, sdk, outcome
):
    key = "maple-test-key-edge"
    if outcome == "error_envelope_200":
        sdk.enqueue(json_response(200, {"error": {"message": "not authorized"}}))
    else:
        sdk.enqueue(MapleError(outcome))

    result = profile.validate_setup_api_key(key, base_url=BASE_URL)
    assert result is False
    assert [(r.method, r.path, r.api_key) for r in sdk.requests] == [
        ("GET", "/v1/models", key)
    ]
