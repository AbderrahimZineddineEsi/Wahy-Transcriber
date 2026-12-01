import os
import stat

from fatwa_platform import config


def test_defaults_without_file():
    s = config.load()
    assert s["default_mode"] == "auto" and s["kaggle_kernel"] == "abderrahimzineddine/tadqeeq-fatwa-farm"
    assert s["daleel_url"] == "http://127.0.0.1:7860"


def test_save_is_private_and_token_hidden():
    config.save({"hf_token": "dummy-not-a-token", "slice_min": 4})
    assert stat.S_IMODE(os.stat(config.SETTINGS_FILE).st_mode) == 0o600
    pub = config.public_settings()
    assert pub["hf_token"] == "set" and pub["slice_min"] == 4
    assert "dummy-not" not in str(pub)
    config.save({"hf_token": ""})                      # empty does not wipe it
    assert config.load()["hf_token"] == "dummy-not-a-token"
    config.save({"clear_hf_token": True})
    assert not config.load()["hf_token"]


def test_kaggle_module_by_path():
    ff = config.kaggle_module("fatwa_farm")
    assert ff.clean_title("[254 /641] ما حكم كذا؟ الشيخ صالح الفوزان") == "ما حكم كذا؟"
    assert config.kaggle_module("does_not_exist", required=False) is None
