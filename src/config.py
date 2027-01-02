import tomllib
from pathlib import Path

_config_file = Path(__file__).parent.parent / "pyproject.toml"
with _config_file.open("rb") as f:
    _config = tomllib.load(f)

FLASK_PORT = _config["tool"]["config"]["flask_port"]
