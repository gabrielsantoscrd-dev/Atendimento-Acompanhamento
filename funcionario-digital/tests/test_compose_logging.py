"""
Rotação dos logs do container: o serviço da aplicação no template de cliente usa o driver
json-file com max-size 10m e max-file 5.
"""

from pathlib import Path

import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "clientes" / "_template" / "docker-compose.yml"


def _servico_app() -> dict:
    return yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))["services"]["app"]


def test_template_define_driver_json_file_com_rotacao():
    logging_cfg = _servico_app()["logging"]

    assert logging_cfg["driver"] == "json-file"
    assert logging_cfg["options"]["max-size"] == "10m"
    assert logging_cfg["options"]["max-file"] == "5"  # o compose exige texto, não número


def test_template_continua_com_as_demais_opcoes_do_servico():
    app = _servico_app()

    assert app["restart"] == "always"
    assert app["env_file"] == [".env"]
    assert app["ports"] == ["127.0.0.1:${HOST_PORT:-8001}:8000"]
    assert app["volumes"] == ["./data:/app/data"]
