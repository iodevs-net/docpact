"""Tests del verificador de patrones RN (rn_verifier)."""

from __future__ import annotations

import json
from pathlib import Path
from io import StringIO
import sys

import pytest

from docpact.checker.rn_verifier import (
    RN_PATTERNS,
    _check_order,
    _clear_pattern_cache,
    verify_rn,
    verify_all_rns,
    print_results,
)


# ── Helpers ───────────────────────────────────────────────────────


def _write_source(root: Path, rel_path: str, content: str) -> Path:
    """Crea un archivo fuente dentro de root con el contenido dado."""
    file_path = root / rel_path
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content, encoding="utf-8")
    return file_path


def _write_catalogo(root: Path, reglas: dict) -> Path:
    """Escribe el catálogo explícito de reglas del proyecto."""
    path = root / ".agents" / "registry" / "rules.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(reglas, indent=2), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _cache_limpia():
    """La cache de patrones se reinicia entre tests."""
    _clear_pattern_cache()
    yield
    _clear_pattern_cache()


# ── verify_rn ─────────────────────────────────────────────────────


def test_verify_rn_pass(tmp_path: Path) -> None:
    """Patron encontrado en fuente -> status PASS."""
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "class Tickets:\n    def crear(self, user):\n"
        "        if user.rol == 'RESTRINGIDO':\n"
        "            raise PermissionError('No puede crear tickets')\n",
    )
    result = verify_rn("RN-008", tmp_path)

    assert result["rn_id"] == "RN-008"
    assert result["status"] == "PASS"
    assert result["found"] == ["RESTRINGIDO", "PermissionError"]
    assert result["missing"] == []


def test_verify_rn_fail(tmp_path: Path) -> None:
    """Keyword faltante -> status FAIL con la lista de missing."""
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "class Tickets:\n    def crear(self, user):\n"
        "        if user.rol == 'RESTRINGIDO':\n"
        "            pass\n",
    )
    result = verify_rn("RN-008", tmp_path)

    assert result["rn_id"] == "RN-008"
    assert result["status"] == "FAIL"
    assert "PermissionError" in result["missing"]
    assert "RESTRINGIDO" in result["found"]


def test_verify_rn_fail_file_missing(tmp_path: Path) -> None:
    """Patron heredado cuyo archivo no existe en el proyecto -> no aplica."""
    result = verify_rn("RN-008", tmp_path)

    assert result["status"] == "NO_PATTERN"
    assert result["found"] == []
    assert result["missing"] == []
    assert result["reason"]
    assert "soporte/services/tickets.py" in result["reason"]


def test_verify_rn_fail_archivo_faltante_de_patron_propio(tmp_path: Path) -> None:
    """Patron propio del proyecto cuyo archivo fuente falta -> FAIL."""
    _write_source(
        tmp_path,
        ".docpact/rn_patterns.json",
        json.dumps(
            {
                "patterns": {
                    "RN-904": {
                        "file": "src/regla.py",
                        "must_contain": ["REGLA_CLAVE"],
                    }
                }
            }
        ),
    )
    result = verify_rn("RN-904", tmp_path)

    assert result["status"] == "FAIL"
    assert result["found"] == []
    assert result["missing"] == ["REGLA_CLAVE"]
    assert result["file"] == "src/regla.py"
    assert result["reason"]


def test_verify_rn_no_pattern(tmp_path: Path) -> None:
    """RN no definida en RN_PATTERNS -> NO_PATTERN con motivo explícito."""
    result = verify_rn("RN-99999", tmp_path)

    assert result["rn_id"] == "RN-99999"
    assert result["status"] == "NO_PATTERN"
    assert result["found"] == []
    assert result["missing"] == []
    assert result["file"] == ""
    assert result["reason"]
    assert "patron" in result["reason"].lower()


# ── verify_all_rns ────────────────────────────────────────────────


def test_verify_all_rns(tmp_path: Path) -> None:
    """verify_all_rns retorna un resultado por cada patron aplicable al proyecto."""
    # Solo son aplicables los patrones heredados cuyo archivo existe aqui.
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "RESTRINGIDO and PermissionError",
    )
    _write_source(tmp_path, "soporte/constants.py", "ESTADOS_TERMINALES = ['resuelto']")

    results = verify_all_rns(tmp_path)

    assert isinstance(results, list)
    checked_ids = {r["rn_id"] for r in results}
    assert checked_ids == {"RN-008", "RN-006"}
    assert checked_ids <= set(RN_PATTERNS.keys())

    for r in results:
        assert r["status"] in ("FAIL", "NO_PATTERN", "PASS")


def test_verify_all_rns_mixed(tmp_path: Path) -> None:
    """Algunos archivos existen con keywords, otros no -> mix de PASS/FAIL."""
    # Crear fuente para RN-006 con todos los keywords
    _write_source(
        tmp_path,
        "soporte/constants.py",
        "ESTADOS_TERMINALES = ['resuelto']\n",
    )
    # Crear fuente para RN-TNT-001 con keyword
    _write_source(
        tmp_path,
        "nucleo/managers.py",
        "class TenantManager:\n    def get(self):\n        return self.none()\n",
    )

    results = verify_all_rns(tmp_path)

    r006 = next(r for r in results if r["rn_id"] == "RN-006")
    assert r006["status"] == "PASS"

    rtnt = next(r for r in results if r["rn_id"] == "RN-TNT-001")
    assert rtnt["status"] == "PASS"


# ── print_results ─────────────────────────────────────────────────


def test_print_results(tmp_path: Path) -> None:
    """print_results emite output que contiene los IDs de las RNs."""
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "RESTRINGIDO and PermissionError",
    )
    results = verify_all_rns(tmp_path)

    captured = StringIO()
    old_stdout = sys.stdout
    sys.stdout = captured
    try:
        print_results(results)
    finally:
        sys.stdout = old_stdout

    output = captured.getvalue()

    # Debe contener todos los IDs verificados
    for r in results:
        assert r["rn_id"] in output

    # Debe contener contadores de resultado
    assert "PASS:" in output
    assert "FAIL:" in output


def test_print_results_shows_missing(tmp_path: Path) -> None:
    """print_results muestra keywords faltantes para FAIL."""
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "if user.rol == 'RESTRINGIDO':\n    pass  # allowed",
    )
    result = verify_rn("RN-008", tmp_path)
    assert result["status"] == "FAIL"

    captured = StringIO()
    old_stdout = sys.stdout
    sys.stdout = captured
    try:
        print_results([result])
    finally:
        sys.stdout = old_stdout

    output = captured.getvalue()
    assert "PermissionError" in output


def test_print_results_muestra_motivo(tmp_path: Path) -> None:
    """print_results muestra el motivo (incluido NO_PATTERN)."""
    result = verify_rn("RN-99999", tmp_path)

    captured = StringIO()
    old_stdout = sys.stdout
    sys.stdout = captured
    try:
        print_results([result])
    finally:
        sys.stdout = old_stdout

    output = captured.getvalue()
    assert "Motivo:" in output
    assert result["reason"] in output


# ── _check_order ──────────────────────────────────────────────────


def test_check_order_pass() -> None:
    """check keyword appears BEFORE operation keyword -> PASS."""
    source = (
        "if user.rol == 'RESTRINGIDO':\n"
        "    raise PermissionError('No puede')\n"
        "ticket.create(data)\n"
    )
    assert _check_order(source, "RESTRINGIDO", ".create(") == "PASS"


def test_check_order_fail() -> None:
    """check keyword appears AFTER operation keyword -> ORDER_FAIL."""
    source = (
        "ticket.create(data)\n"
        "if user.rol == 'RESTRINGIDO':\n"
        "    raise PermissionError('No puede')\n"
    )
    assert _check_order(source, "RESTRINGIDO", ".create(") == "ORDER_FAIL"


def test_check_order_no_check() -> None:
    """check keyword not found in source -> NO_CHECK."""
    source = "ticket.create(data)\n"
    assert _check_order(source, "RESTRINGIDO", ".create(") == "NO_CHECK"


def test_check_order_no_operation() -> None:
    """operation keyword not found in source -> NO_CHECK."""
    source = "if user.rol == 'RESTRINGIDO':\n    raise PermissionError\n"
    assert _check_order(source, "RESTRINGIDO", ".create(") == "NO_CHECK"


def test_check_order_same_line() -> None:
    """check and operation on same line -> check comes first (PASS)."""
    source = "if RESTRINGIDO: raise Error before .create(\n"
    assert _check_order(source, "RESTRINGIDO", ".create(") == "PASS"


def test_check_order_same_line_reversed() -> None:
    """operation before check on same line -> ORDER_FAIL."""
    source = ".create(data) if RESTRINGIDO\n"
    assert _check_order(source, "RESTRINGIDO", ".create(") == "ORDER_FAIL"


# ── verify_rn order integration ──────────────────────────────────


def test_verify_rn_order_pass(tmp_path: Path) -> None:
    """RN with check_before: check before operation -> order PASS."""
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "class Tickets:\n"
        "    def crear(self, user):\n"
        "        if user.rol == 'RESTRINGIDO':\n"
        "            raise PermissionError('No puede crear tickets')\n"
        "        ticket = Ticket.objects.create(data)\n",
    )
    result = verify_rn("RN-008", tmp_path)

    assert result["status"] == "PASS"
    assert result["order"] == "PASS"


def test_verify_rn_order_fail(tmp_path: Path) -> None:
    """RN with check_before: check after operation -> order ORDER_FAIL."""
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "class Tickets:\n"
        "    def crear(self, user):\n"
        "        ticket = Ticket.objects.create(data)\n"
        "        if user.rol == 'RESTRINGIDO':\n"
        "            raise PermissionError('No puede crear tickets')\n",
    )
    result = verify_rn("RN-008", tmp_path)

    assert result["status"] == "PASS"
    assert result["order"] == "ORDER_FAIL"


def test_verify_rn_order_no_check(tmp_path: Path) -> None:
    """RN with check_before: check keyword missing -> order NO_CHECK."""
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "class Tickets:\n"
        "    def crear(self, user):\n"
        "        ticket = Ticket.objects.create(data)\n",
    )
    result = verify_rn("RN-008", tmp_path)

    assert result["status"] == "FAIL"
    assert result["order"] == "NO_CHECK"


def test_verify_rn_order_empty_string_when_no_check_before(tmp_path: Path) -> None:
    """RN without check_before/blocks -> order is empty string."""
    _write_source(
        tmp_path,
        "soporte/constants.py",
        "ESTADOS_TERMINALES = ['resuelto']\n",
    )
    result = verify_rn("RN-006", tmp_path)

    assert result["status"] == "PASS"
    assert result["order"] == ""


def test_verify_rn_order_no_pattern() -> None:
    """RN not in patterns -> order is empty string."""
    result = verify_rn("RN-99999", Path("/nonexistent"))

    assert result["status"] == "NO_PATTERN"
    assert result["order"] == ""


def test_verify_rn_order_file_missing(tmp_path: Path) -> None:
    """Patron propio con check_before pero archivo faltante -> order NO_CHECK."""
    _write_source(
        tmp_path,
        ".docpact/rn_patterns.json",
        json.dumps(
            {
                "patterns": {
                    "RN-905": {
                        "file": "src/regla.py",
                        "must_contain": ["REGLA_CLAVE"],
                        "check_before": ".create(",
                        "blocks": "REGLA_CLAVE",
                    }
                }
            }
        ),
    )
    result = verify_rn("RN-905", tmp_path)

    assert result["status"] == "FAIL"
    assert result["order"] == "NO_CHECK"


def test_verify_rn_all_have_order_key(tmp_path: Path) -> None:
    """All RN results must include the 'order' key."""
    results = verify_all_rns(tmp_path)
    for r in results:
        assert "order" in r, f"{r['rn_id']} missing 'order' key"
        assert r["order"] in ("", "PASS", "ORDER_FAIL", "NO_CHECK")


def test_print_results_shows_order_column(tmp_path: Path) -> None:
    """print_results includes ORDER column in output."""
    _write_source(
        tmp_path,
        "soporte/services/tickets.py",
        "if user.rol == 'RESTRINGIDO':\n"
        "    raise PermissionError('No puede')\n"
        "ticket.create(data)\n",
    )
    result = verify_rn("RN-008", tmp_path)
    assert result["order"] == "PASS"

    captured = StringIO()
    old_stdout = sys.stdout
    sys.stdout = captured
    try:
        print_results([result])
    finally:
        sys.stdout = old_stdout

    output = captured.getvalue()
    assert "ORDER:" in output


# ── DP10: catálogo, configuración propia y aislamiento por proyecto ──────────


class TestPatronesPropiosDelProyecto:
    def test_dot_docpact_tiene_prioridad_sobre_embebidos(self, tmp_path: Path) -> None:
        """La configuración del proyecto manda: los patrones embebidos no se mezclan."""
        _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_source(
            tmp_path,
            ".docpact/rn_patterns.json",
            json.dumps(
                {
                    "patterns": {
                        "RN-900": {
                            "description": "Regla propia",
                            "file": "src/regla.py",
                            "must_contain": ["REGLA_CLAVE"],
                        }
                    }
                }
            ),
        )
        result = verify_rn("RN-900", tmp_path)
        assert result["status"] == "PASS"

        ids = {r["rn_id"] for r in verify_all_rns(tmp_path)}
        assert ids == {"RN-900"}
        assert "RN-008" not in ids

    def test_toml_rn_patterns_file(self, tmp_path: Path) -> None:
        """docpact.toml [docpact.rn_patterns_file] se resuelve contra project_root."""
        _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_source(
            tmp_path,
            "config/patterns.json",
            json.dumps(
                {
                    "patterns": {
                        "RN-901": {
                            "description": "Regla desde toml",
                            "file": "src/regla.py",
                            "must_contain": ["REGLA_CLAVE"],
                        }
                    }
                }
            ),
        )
        _write_source(
            tmp_path,
            "docpact.toml",
            '[docpact]\nrn_patterns_file = "config/patterns.json"\n',
        )
        result = verify_rn("RN-901", tmp_path)
        assert result["status"] == "PASS"
        assert result["file"] == "src/regla.py"

    def test_ruta_de_patron_resuelta_contra_project_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ejecutar desde otro cwd no cambia la resolución del archivo del patrón."""
        _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_source(
            tmp_path,
            ".docpact/rn_patterns.json",
            json.dumps(
                {
                    "patterns": {
                        "RN-902": {
                            "description": "Regla con ruta relativa",
                            "file": "src/regla.py",
                            "must_contain": ["REGLA_CLAVE"],
                        }
                    }
                }
            ),
        )
        otro = tmp_path / "otro"
        otro.mkdir()
        monkeypatch.chdir(otro)
        result = verify_rn("RN-902", tmp_path)
        assert result["status"] == "PASS"
        assert result["found"] == ["REGLA_CLAVE"]

    def test_cache_no_mezcla_proyectos(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Dos proyectos distintos no comparten patrones (cache por project_root)."""
        proyecto_a = tmp_path / "a"
        proyecto_b = tmp_path / "b"
        proyecto_a.mkdir()
        proyecto_b.mkdir()
        _write_source(proyecto_a, "src/regla.py", "REGLA_A\n")
        _write_source(proyecto_b, "src/regla.py", "REGLA_B\n")
        _write_source(
            proyecto_a,
            ".docpact/rn_patterns.json",
            json.dumps(
                {
                    "patterns": {
                        "RN-A": {
                            "file": "src/regla.py",
                            "must_contain": ["REGLA_A"],
                        }
                    }
                }
            ),
        )
        _write_source(
            proyecto_b,
            ".docpact/rn_patterns.json",
            json.dumps(
                {
                    "patterns": {
                        "RN-B": {
                            "file": "src/regla.py",
                            "must_contain": ["REGLA_B"],
                        }
                    }
                }
            ),
        )
        assert verify_rn("RN-A", proyecto_a)["status"] == "PASS"
        assert verify_rn("RN-B", proyecto_b)["status"] == "PASS"
        assert verify_rn("RN-A", proyecto_b)["status"] == "NO_PATTERN"
        assert verify_rn("RN-B", proyecto_a)["status"] == "NO_PATTERN"

    def test_archivo_fuente_ilegible_es_fail(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Un archivo fuente ilegible da FAIL, nunca PASS."""
        fuente = _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_source(
            tmp_path,
            ".docpact/rn_patterns.json",
            json.dumps(
                {
                    "patterns": {
                        "RN-903": {
                            "file": "src/regla.py",
                            "must_contain": ["REGLA_CLAVE"],
                        }
                    }
                }
            ),
        )
        original = Path.read_text

        def fake_read_text(self: Path, *args, **kwargs):
            if self == fuente:
                raise PermissionError(13, "Permission denied")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fake_read_text)
        result = verify_rn("RN-903", tmp_path)
        assert result["status"] == "FAIL"
        assert result["found"] == []
        assert "legible" in result["reason"]

    def test_catalogo_da_contexto_al_motivo(self, tmp_path: Path) -> None:
        """Sin patrón, el motivo menciona el catálogo explícito y sus archivos."""
        _write_catalogo(
            tmp_path,
            {
                "RN-HOR-001": {
                    "must": "Solo estados billables descuentan horas",
                    "files": ["soporte/models.py", "soporte/services/horas.py"],
                    "test_file": "tests/rn/test_rn_hor_001.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        result = verify_rn("RN-HOR-001", tmp_path)
        assert result["status"] == "NO_PATTERN"
        assert result["reason"]
        assert "catalogo" in result["reason"].lower()
        assert "soporte/models.py" in result["reason"]

    def test_patrones_embebidos_no_se_aplican_a_otro_proyecto(
        self, tmp_path: Path
    ) -> None:
        """Un catálogo propio sin esa RN invalida el patrón embebido heredado."""
        _write_catalogo(
            tmp_path,
            {
                "RN-OTRO-001": {
                    "must": "Regla del proyecto",
                    "files": ["src/app.py"],
                    "test_file": None,
                    "has_test": False,
                    "status": "IMPLEMENTED",
                }
            },
        )
        results = verify_all_rns(tmp_path)
        assert results == []
        assert verify_rn("RN-008", tmp_path)["status"] == "NO_PATTERN"
