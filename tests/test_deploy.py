"""The deployment files must stay consistent with the code."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_dockerfile_basics():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert text.startswith("#") and "FROM python:3.12-slim" in text
    assert 'ENTRYPOINT ["python", "-m"]' in text and "PYTHONUTF8=1" in text
    assert 'VOLUME ["/data", "/config", "/backups"]' in text
    assert "COPY pyproject.toml" in text and "RUN pip install ." in text
    for name in ("cast.example.json", "roleplay.config.example.json", "roleplay.config.multi.example.json"):
        assert name in text and (ROOT / name).is_file()


def test_compose_runs_real_modules_and_keeps_data_outside_the_image():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    game = compose["services"]["game"]
    assert game["restart"] == "no" and game["env_file"] == ".env"
    assert set(game["volumes"]) == {"./data:/data", "./config:/config:ro", "./backups:/backups"}
    module = game["command"][0]
    assert importlib_find(module)
    assert "--resume" in game["command"] and game["command"][game["command"].index("--db") + 1].startswith("/data/")
    assert game["user"].startswith("${PUID") and "PGID" in game["user"]


def importlib_find(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def test_documented_modules_exist():
    docs = (ROOT / "deploy" / "NAS.md").read_text(encoding="utf-8")
    for module in ("roleplay.live_demo", "roleplay.characters", "roleplay.stats", "roleplay.backup", "roleplay.smoke"):
        assert module in docs and importlib_find(module)


def test_env_example_and_nas_config_are_valid():
    import json
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("GEMINI_API_KEY", "HTTPS_PROXY", "PUID", "PGID", "TZ"):
        assert f"{key}=" in env
    assert "your_key_here" in env                                   # no real key in the repository
    cfg = json.loads((ROOT / "deploy" / "roleplay.config.nas.example.json").read_text(encoding="utf-8"))
    assert cfg["roles"]["gm"]["provider"] in cfg["providers"] and cfg["providers"]["gemini"]["api_key_env"] == "GEMINI_API_KEY"


def test_secrets_and_data_stay_out_of_the_image_and_git():
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    assert {".env", "*.db", "roleplay.config.json", ".git"} <= set(ignore)
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    assert ".env" in gitignore and "*.db" in gitignore
