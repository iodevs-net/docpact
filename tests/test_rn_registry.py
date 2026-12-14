"""Tests del catálogo explícito de reglas de negocio (rn_registry)."""

from __future__ import annotations

import json
from pathlib import Path

from docpact.checker.rn_registry import (
    cargar_catalogo,
    cargar_catalogo_detalle,
    cargar_registro,
    catalogo_existe,
    es_rn_placeholder,
    tokens_rn_id,
)


def _write_catalogo(root: Path, reglas: dict) -> Path:
    path = root / ".agents" / "registry" / "rules.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(reglas, indent=2), encoding="utf-8")
    return path


class TestCargarCatalogo:
    def test_sin_catalogo_vacio(self, tmp_path: Path) -> None:
        """Proyecto sin catálogo → dict vacío."""
        assert cargar_catalogo(tmp_path) == {}
        assert catalogo_existe(tmp_path) is False

    def test_normaliza_entradas(self, tmp_path: Path) -> None:
        """Cada entrada queda normalizada con la forma estable del catálogo."""
        _write_catalogo(
            tmp_path,
            {
                "RN-BIT-001": {
                    "code": "RN-BIT-001",
                    "domain": "BIT",
                    "must": "Bitácora interna",
                    "files": ["soporte/views.py"],
                    "test_file": "tests/rn/test_rn_bit_001.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                    "keywords": ["interna", "staff"],
                }
            },
        )
        catalogo = cargar_catalogo(tmp_path)
        assert catalogo_existe(tmp_path) is True
        entry = catalogo["RN-BIT-001"]
        assert entry["description"] == "Bitácora interna"
        assert entry["files"] == ["soporte/views.py"]
        assert entry["test_file"] == "tests/rn/test_rn_bit_001.py"
        assert entry["has_test"] is True
        assert entry["status"] == "IMPLEMENTED"
        assert entry["keywords"] == ["interna", "staff"]

    def test_acepta_lista_de_reglas(self, tmp_path: Path) -> None:
        """Un catálogo en forma de lista también se consume."""
        _write_catalogo(
            tmp_path,
            [
                {"code": "RN-XYZ-001", "must": "Regla en lista"},
                {"code": "RN-XYZ-002", "must": "Otra regla"},
            ],
        )
        catalogo = cargar_catalogo(tmp_path)
        assert set(catalogo) == {"RN-XYZ-001", "RN-XYZ-002"}
        assert catalogo["RN-XYZ-002"]["description"] == "Otra regla"

    def test_catalogo_ilegible_no_rompe(self, tmp_path: Path) -> None:
        """Un catálogo corrupto se ignora (no se inventan reglas)."""
        path = tmp_path / ".agents" / "registry" / "rules.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ esto no es json", encoding="utf-8")
        assert cargar_catalogo(tmp_path) == {}

    def test_catalogo_sin_test_file(self, tmp_path: Path) -> None:
        """Regla sin test_file → has_test False y test_file vacío."""
        _write_catalogo(
            tmp_path,
            {"RN-TKT-006": {"must": "Regla pendiente", "files": [], "has_test": False}},
        )
        entry = cargar_catalogo(tmp_path)["RN-TKT-006"]
        assert entry["test_file"] == ""
        assert entry["has_test"] is False


class TestCargarRegistro:
    def test_registro_md(self, tmp_path: Path) -> None:
        """REGISTRO.md se sigue parseando como antes."""
        registro = tmp_path / "docs" / "reglas-del-negocio" / "REGISTRO.md"
        registro.parent.mkdir(parents=True, exist_ok=True)
        registro.write_text(
            "| RN-001 | Regla una |\n| RN-002 | Regla dos |\n",
            encoding="utf-8",
        )
        resultado = cargar_registro(tmp_path)
        assert resultado["RN-001"] == "Regla una"
        assert resultado["RN-002"] == "Regla dos"

    def test_catalogo_completa_registro(self, tmp_path: Path) -> None:
        """Las reglas del catálogo que no están en REGISTRO.md también se conocen."""
        _write_catalogo(tmp_path, {"RN-NUEVA-001": {"must": "Regla del catálogo"}})
        resultado = cargar_registro(tmp_path)
        assert resultado["RN-NUEVA-001"] == "Regla del catálogo"

    def test_proyecto_sin_fuentes(self, tmp_path: Path) -> None:
        """Proyecto sin REGISTRO.md ni catálogo → dict vacío."""
        assert cargar_registro(tmp_path) == {}


class TestNormalizacionDeIds:
    def test_tokens(self) -> None:
        assert tokens_rn_id("RN-BIT-001") == ("BIT", "001")
        assert tokens_rn_id("bit_001") == ("BIT", "001")
        assert tokens_rn_id("horas_002_email") == ("HORAS", "002", "EMAIL")

class TestPlaceholders:
    def test_placeholders(self) -> None:
        assert es_rn_placeholder("RN-XXX") is True
        assert es_rn_placeholder("RN-NO-APLICA") is True
        assert es_rn_placeholder("RN-001") is False


class TestCargarCatalogoDetalle:
    """El motivo de un catálogo ilegible queda disponible para el consumidor."""

    def test_catalogo_corrupto_expone_el_motivo(self, tmp_path: Path) -> None:
        """Un catálogo corrupto devuelve el motivo concreto, no un dict vacío."""
        path = tmp_path / ".agents" / "registry" / "rules.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ esto no es json", encoding="utf-8")

        catalogo, error = cargar_catalogo_detalle(tmp_path)

        assert catalogo == {}
        assert "rules.json" in error
        assert "JSON invalido" in error

    def test_sin_catalogo_no_hay_error(self, tmp_path: Path) -> None:
        """Sin catálogo no hay error: solo un catálogo vacío."""
        catalogo, error = cargar_catalogo_detalle(tmp_path)
        assert catalogo == {}
        assert error == ""

    def test_catalogo_valido_sin_error(self, tmp_path: Path) -> None:
        """Un catálogo legible se carga sin error."""
        _write_catalogo(tmp_path, {"RN-XYZ-001": {"must": "Regla"}})
        catalogo, error = cargar_catalogo_detalle(tmp_path)
        assert "RN-XYZ-001" in catalogo
        assert error == ""
