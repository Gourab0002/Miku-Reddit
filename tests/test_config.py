from pathlib import Path

import pytest
import yaml

from reddit_mod.config import ConfigError, parse_config

ROOT = Path(__file__).parents[1]


def test_example_config_refuses_placeholders(tmp_path):
    raw = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
    with pytest.raises(ConfigError) as caught:
        parse_config(raw, base_dir=tmp_path)
    text = str(caught.value)
    assert "REPLACE_ME" in text or "placeholder" in text
    assert "user_agent" in text


def test_example_rules_parse_after_placeholders_are_filled(tmp_path):
    text = (ROOT / "config.example.yaml").read_text(encoding="utf-8")
    text = text.replace("REPLACE_ME", "mysub").replace("REPLACE_USERNAME", "ModBot")
    config = parse_config(yaml.safe_load(text), base_dir=tmp_path)
    assert config.name == "Miku"
    assert config.dry_run is True
    assert config.subreddits == ["mysub"]
    assert config.user_agent.startswith("linux:miku:")
    assert config.enabled_rules == []
    assert len(config.rules) >= 5
    assert config.user_agent.endswith("(by /u/ModBot)")


def test_rejects_all_and_mixed_mod(tmp_path):
    base = {
        "bot": {"user_agent": "linux:miku:1.0.0 (by /u/ModBot)"},
        "rules": [],
    }
    with pytest.raises(ConfigError, match="placeholder|all"):
        parse_config({**base, "subreddits": ["all"]}, base_dir=tmp_path)
    with pytest.raises(ConfigError, match="not both"):
        parse_config({**base, "subreddits": ["mod", "mysub"]}, base_dir=tmp_path)
