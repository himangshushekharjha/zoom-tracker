from datetime import time
from pathlib import Path

import pytest

from zt.config import ConfigError, load_config

MIN = '[email]\nto = ["team@example.com"]\n'


def _write(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_and_relative_paths(tmp_path):
    cfg = load_config(_write(tmp_path, 'roster_csv = "roster.csv"\n' + MIN))
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.roster_csv == tmp_path / "roster.csv"
    assert cfg.sample_interval_s == 5 and cfg.max_cycle_gap_s == 60 and cfg.turn_merge_cycles == 1
    assert cfg.breakout_start == time(21, 15) and cfg.breakout_end == time(22, 0)
    assert cfg.breakout_tolerance_s == 600
    assert cfg.stop_sampling == time(22, 0) and cfg.report_at == time(22, 10)
    assert cfg.email.to == ("team@example.com",) and cfg.email.host == "smtp.gmail.com"
    assert cfg.scribe_csv_url == "" and cfg.reader == {} and cfg.rooms == {}


def test_roster_is_optional(tmp_path):
    assert load_config(_write(tmp_path, MIN)).roster_csv is None


def test_example_config_loads():
    cfg = load_config(Path(__file__).parents[1] / "config.example.toml")
    assert cfg.reader["backend"] == "uia"
    assert cfg.rooms["enabled"] is False and cfg.rooms["observer_suffix"] == "-rooms"


def test_schedule_order_is_checked(tmp_path):
    with pytest.raises(ConfigError, match="breakout"):
        load_config(_write(tmp_path, '[schedule]\nbreakout_start = "22:30"\n\n' + MIN))


def test_bad_time_format(tmp_path):
    with pytest.raises(ConfigError, match="stop_sampling"):
        load_config(_write(tmp_path, '[schedule]\nstop_sampling = "10pm"\n\n' + MIN))


def test_recipients_required(tmp_path):
    with pytest.raises(ConfigError, match="email.to"):
        load_config(_write(tmp_path, ""))


def test_gap_must_cover_interval(tmp_path):
    with pytest.raises(ConfigError, match="max_cycle_gap_s"):
        load_config(_write(tmp_path, "sample_interval_s = 30\nmax_cycle_gap_s = 10\n" + MIN))


def test_email_auto_flag(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(MIN, encoding="utf-8")
    assert load_config(p).email.auto is False
    p.write_text(MIN + "auto = true\n", encoding="utf-8")
    assert load_config(p).email.auto is True
