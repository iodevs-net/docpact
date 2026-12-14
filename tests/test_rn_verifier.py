"""Tests del verificador de patrones RN (rn_verifier)."""

from __future__ import annotations

import argparse
import json
import sys
from io import StringIO
from pathlib import Path

import pytest

from docpact.checker.rn_verifier import (
    RN_PATTERNS,
    _check_order,
    print_results,
    verify_all_rns,
    verify_rn,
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


def _write_patrones(root: Path, patrones: dict) -> Path:
    """Escribe .docpact/rn_patterns.json."""
    path = root / ".docpact" / "rn_patterns.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"patterns": patrones}, indent=2), encoding="utf-8")
    return path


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
    """Archivo fuente no existe -> FAIL con todos los keywords en missing."""
    result = verify_rn("RN-008", tmp_path)

    assert result["status"] == "FAIL"
    assert result["found"] == []
    assert result["missing"] == ["RESTRINGIDO", "PermissionError"]
    assert result["file"] == "soporte/services/tickets.py"


def test_verify_rn_no_pattern(tmp_path: Path) -> None:
    """RN no definida en RN_PATTERNS -> NO_PATTERN con motivo explicito."""
    result = verify_rn("RN-99999", tmp_path)

    assert result["rn_id"] == "RN-99999"
    assert result["status"] == "NO_PATTERN"
    assert result["found"] == []
    assert result["missing"] == []
    assert result["file"] == ""
    assert result["reason"]
    assert "patron" in result["reason"].lower()


def test_pattern_source_embebido(tmp_path: Path) -> None:
    """Proyecto sin configuracion propia -> la fuente es 'embebido'."""
    result = verify_rn("RN-008", tmp_path)
    assert result["pattern_source"] == "embebido"


# ── verify_all_rns ────────────────────────────────────────────────


def test_verify_all_rns(tmp_path: Path) -> None:
    """verify_all_rns retorna una lista con un resultado por cada patron."""
    results = verify_all_rns(tmp_path)

    assert isinstance(results, list)
    assert len(results) == len(RN_PATTERNS)

    checked_ids = {r["rn_id"] for r in results}
    assert checked_ids == set(RN_PATTERNS.keys())

    # Sin archivos creados, todos deben ser FAIL
    for r in results:
        assert r["status"] in ("FAIL", "NO_PATTERN")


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


def test_verify_rn_order_file_missing() -> None:
    """RN with check_before but file missing -> order NO_CHECK."""
    result = verify_rn("RN-008", Path("/nonexistent"))

    assert result["status"] == "FAIL"
    assert result["order"] == "NO_CHECK"


def test_verify_rn_all_have_order_key(tmp_path: Path) -> None:
    """All RN results must include the 'order' key."""
    results = verify_all_rns(tmp_path)
    assert len(results) > 0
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


# ── DP10: catálogo, configuración propia y ausencia de cache ───────


class TestPatronesPropiosDelProyecto:
    def test_dot_docpact_tiene_prioridad_sobre_embebidos(self, tmp_path: Path) -> None:
        """La configuración del proyecto manda: los patrones embebidos no se mezclan."""
        _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_patrones(
            tmp_path,
            {
                "RN-900": {
                    "description": "Regla propia",
                    "file": "src/regla.py",
                    "must_contain": ["REGLA_CLAVE"],
                }
            },
        )
        result = verify_rn("RN-900", tmp_path)
        assert result["status"] == "PASS"
        assert result["pattern_source"] == ".docpact/rn_patterns.json"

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
        assert result["pattern_source"] == "docpact.toml"

    def test_ruta_de_patron_resuelta_contra_project_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ejecutar desde otro cwd no cambia la resolución del archivo del patrón."""
        _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_patrones(
            tmp_path,
            {
                "RN-902": {
                    "description": "Regla con ruta relativa",
                    "file": "src/regla.py",
                    "must_contain": ["REGLA_CLAVE"],
                }
            },
        )
        otro = tmp_path / "otro"
        otro.mkdir()
        monkeypatch.chdir(otro)
        result = verify_rn("RN-902", tmp_path)
        assert result["status"] == "PASS"
        assert result["found"] == ["REGLA_CLAVE"]

    def test_proyectos_distintos_no_comparten_patrones(self, tmp_path: Path) -> None:
        """Dos proyectos distintos no comparten patrones."""
        proyecto_a = tmp_path / "a"
        proyecto_b = tmp_path / "b"
        proyecto_a.mkdir()
        proyecto_b.mkdir()
        _write_source(proyecto_a, "src/regla.py", "REGLA_A\n")
        _write_source(proyecto_b, "src/regla.py", "REGLA_B\n")
        _write_patrones(
            proyecto_a,
            {"RN-A": {"file": "src/regla.py", "must_contain": ["REGLA_A"]}},
        )
        _write_patrones(
            proyecto_b,
            {"RN-B": {"file": "src/regla.py", "must_contain": ["REGLA_B"]}},
        )
        assert verify_rn("RN-A", proyecto_a)["status"] == "PASS"
        assert verify_rn("RN-B", proyecto_b)["status"] == "PASS"
        assert verify_rn("RN-A", proyecto_b)["status"] == "NO_PATTERN"
        assert verify_rn("RN-B", proyecto_a)["status"] == "NO_PATTERN"

    def test_cambio_de_configuracion_se_refleja_sin_cache(
        self, tmp_path: Path
    ) -> None:
        """Sin cache rancia: cambiar .docpact/rn_patterns.json se refleja."""
        _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_patrones(
            tmp_path,
            {"RN-903": {"file": "src/regla.py", "must_contain": ["REGLA_CLAVE"]}},
        )
        assert verify_rn("RN-903", tmp_path)["status"] == "PASS"

        # Se cambia la configuracion en el mismo project_root
        _write_patrones(
            tmp_path,
            {"RN-903": {"file": "src/regla.py", "must_contain": ["OTRA_CLAVE"]}},
        )
        resultado = verify_rn("RN-903", tmp_path)
        assert resultado["status"] == "FAIL"
        assert resultado["missing"] == ["OTRA_CLAVE"]

        # Y se agrega un patron nuevo
        _write_patrones(
            tmp_path,
            {
                "RN-903": {"file": "src/regla.py", "must_contain": ["REGLA_CLAVE"]},
                "RN-904": {"file": "src/regla.py", "must_contain": ["REGLA_CLAVE"]},
            },
        )
        assert verify_rn("RN-904", tmp_path)["status"] == "PASS"

    def test_archivo_fuente_ilegible_es_fail(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Un archivo fuente ilegible da FAIL, nunca PASS."""
        fuente = _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_patrones(
            tmp_path,
            {"RN-905": {"file": "src/regla.py", "must_contain": ["REGLA_CLAVE"]}},
        )
        original = Path.read_text

        def fake_read_text(self: Path, *args, **kwargs):
            if self == fuente:
                raise PermissionError(13, "Permission denied")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fake_read_text)
        result = verify_rn("RN-905", tmp_path)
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

    def test_catalogo_propio_no_hereda_patrones_embebidos(
        self, tmp_path: Path
    ) -> None:
        """Un proyecto con catálogo propio no hereda patrones de otro proyecto."""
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
        assert verify_all_rns(tmp_path) == []
        assert verify_rn("RN-008", tmp_path)["status"] == "NO_PATTERN"


# ── CLI verify-rn ─────────────────────────────────────────────────


class TestCliVerifyRn:
    def _args(self, root: Path, json_out: bool = False) -> argparse.Namespace:
        return argparse.Namespace(project_root=str(root), json=json_out)

    def test_cmd_verify_rns_sin_config_usa_fallback_embebido(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        """Proyecto sin configuracion propia: aplica el fallback embebido."""
        from docpact.cli.commands.check import cmd_verify_rns

        code = cmd_verify_rns(self._args(tmp_path))
        captured = capsys.readouterr()
        # Los patrones embebidos se aplican y sus archivos no existen -> FAIL.
        assert code == 1
        assert "RN-008" in captured.out
        assert "Motivo:" in captured.out

    def test_cmd_verify_rns_con_catalogo_sin_patrones(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        """Con catálogo explícito informa cuántas reglas no tienen patrón."""
        from docpact.cli.commands.check import cmd_verify_rns

        _write_catalogo(
            tmp_path,
            {"RN-001": {"must": "Regla", "files": [], "has_test": False}},
        )
        code = cmd_verify_rns(self._args(tmp_path))
        captured = capsys.readouterr()
        assert code == 0
        assert "1 reglas" in captured.out
        assert "catálogo explícito" in captured.out

    def test_cmd_verify_rns_proyecto_sin_patones_ni_catalogo(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        """Proyecto con catálogo vacío de reglas informa que no hay patrones."""
        from docpact.cli.commands.check import cmd_verify_rns

        # Catálogo explícito (proyecto con inventario propio) sin patrones.
        (tmp_path / ".agents" / "registry").mkdir(parents=True)
        (tmp_path / ".agents" / "registry" / "rules.json").write_text(
            "{}", encoding="utf-8"
        )
        code = cmd_verify_rns(self._args(tmp_path))
        captured = capsys.readouterr()
        assert code == 0
        assert "Sin patrones RN configurados" in captured.out

    def test_cmd_verify_rns_json_preserva_formato(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        """El modo JSON devuelve una lista de dicts con las claves públicas."""
        from docpact.cli.commands.check import cmd_verify_rns

        _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_patrones(
            tmp_path,
            {"RN-906": {"file": "src/regla.py", "must_contain": ["REGLA_CLAVE"]}},
        )
        code = cmd_verify_rns(self._args(tmp_path, json_out=True))
        captured = capsys.readouterr()
        assert code == 0
        datos = json.loads(captured.out)
        assert isinstance(datos, list)
        assert datos[0]["rn_id"] == "RN-906"
        for clave in ("rn_id", "status", "found", "missing", "order", "reason"):
            assert clave in datos[0]

    def test_cmd_verify_rns_devuelve_1_con_fallos(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        """Un patrón FAIL hace que el comando devuelva 1."""
        from docpact.cli.commands.check import cmd_verify_rns

        _write_source(tmp_path, "src/regla.py", "REGLA_CLAVE\n")
        _write_patrones(
            tmp_path,
            {"RN-907": {"file": "src/regla.py", "must_contain": ["OTRA_CLAVE"]}},
        )
        code = cmd_verify_rns(self._args(tmp_path))
        assert code == 1

    def test_print_rn_results_muestra_motivo(
        self, capsys: pytest.CaptureFixture
    ) -> None:
        """La salida legible incluye el motivo de cada resultado."""
        from docpact.cli.commands.check import _print_rn_results

        _print_rn_results(
            [
                {
                    "rn_id": "RN-001",
                    "status": "NO_PATTERN",
                    "description": "Regla",
                    "reason": "no hay patron configurado",
                }
            ]
        )
        captured = capsys.readouterr()
        assert "RN-001" in captured.out
        assert "Motivo:" in captured.out
        assert "no hay patron configurado" in captured.out


# ── Motivos concretos de configuración inválida ────────────────────────────


class TestMotivosDeConfiguracion:
    """Un motivo concreto debe llegar al resultado, no quedarse en el log."""

    def test_catalogo_corrupto_expone_el_motivo(self, tmp_path: Path) -> None:
        """Un catálogo ilegible aparece en el motivo del resultado."""
        path = tmp_path / ".agents" / "registry" / "rules.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ esto no es json", encoding="utf-8")

        result = verify_rn("RN-99999", tmp_path)

        assert result["status"] == "NO_PATTERN"
        assert "rules.json" in result["reason"]
        assert "JSON invalido" in result["reason"]

    def test_rn_patterns_file_inexistente(self, tmp_path: Path) -> None:
        """Un rn_patterns_file declarado y ausente -> NO_PATTERN sin heredar."""
        (tmp_path / "docpact.toml").write_text(
            '[docpact]\nrn_patterns_file = "reglas/patterns.json"\n',
            encoding="utf-8",
        )

        result = verify_rn("RN-008", tmp_path)

        assert result["status"] == "NO_PATTERN"
        assert "reglas/patterns.json" in result["reason"]
        assert result["pattern_source"] == ""
        assert result["missing"] == []
