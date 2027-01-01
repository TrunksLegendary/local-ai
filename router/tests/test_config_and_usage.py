import json
from pathlib import Path

import pytest

from assistant import config as config_module
from assistant.answer import LocalAnswer
from assistant.cli import main
from assistant.cloud import CloudReply
from assistant.config import Prices
from assistant.errors import AssistantError
from assistant.usage import UsageLog, report


def test_defaults_are_safe_and_config_file_loads(world):
    escalation = world.config().escalation
    assert escalation.enabled is False and escalation.confirm is True
    config = config_module.load(Path(__file__).parent.parent / "config.toml")
    assert config.local.ollama_url == "http://127.0.0.1:11434"


@pytest.mark.parametrize(
    "extra, message",
    [
        ('[local]\nollama_url = "http://192.168.1.5:11434"\n', "on this computer"),
        ('[local]\nollama_url = "http://127.0.0.1.evil.com"\n', "on this computer"),
        ('[local]\nchat_model = "minimax-m3.1-flash:cloud"\n', "Ollama's servers"),
        ('[local]\nchat_model = "big:120b-cloud"\n', "Ollama's servers"),
        ("[escalation]\nenabeld = false\n", "unknown setting"),
        ('[escalation]\nconfirm = "false"\n', "expected bool"),
        ("[escalation]\nenabled = true\n", "provider"),
        ('[escalation]\nenabled = true\nprovider = "openai"\n', "model is empty"),
        (
            '[escalation]\nenabled = true\nprovider = "openai"\nmodel = "m"\n'
            'base_url = "http://x.com"\n',
            "https",
        ),
    ],
)
def test_unsafe_or_wrong_settings_are_refused(world, extra, message):
    with pytest.raises(AssistantError, match=message):
        world.config(extra)


def test_report_counts_savings_and_escalations(tmp_path):
    log = UsageLog(tmp_path)
    log.record("private question", LocalAnswer("a", [], "", False, 1000, 200), "", "", None)
    log.record("held question", LocalAnswer("a", [], "x", False, 500, 50), "unsure", "off", None)
    log.record(
        "sent question", LocalAnswer("a", [], "x", False, 500, 50), "unsure", "",
        CloudReply("c", False, 30, 40),
    )
    saved = log.path.read_text(encoding="utf-8")
    assert "sent question" in saved
    assert "private question" not in saved and "held question" not in saved

    text = report(log.entries(), Prices(1.0, 10.0))
    assert "Answered by the local model:  1" in text
    assert "1,000 in, 200 out" in text and "30 in, 40 out" in text
    assert "$0.0030" in text
    assert "unsure  ->  held: off" in text and "unsure  ->  SENT" in text


def test_report_survives_a_damaged_line(tmp_path):
    log = UsageLog(tmp_path)
    log.record("q", LocalAnswer("a", [], ""), "", "", None)
    with log.path.open("a") as handle:
        handle.write('{"time": "2026')
    assert len(log.entries()) == 1


def test_command_line_reports_problems_plainly(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "none.toml"), "report"]) == 1
    assert "Settings file not found" in capsys.readouterr().err


def test_log_lines_are_json(tmp_path):
    log = UsageLog(tmp_path)
    log.record("q", LocalAnswer("a", [], "", False, 5, 6), "", "", None)
    assert json.loads(log.path.read_text())["local_output"] == 6
