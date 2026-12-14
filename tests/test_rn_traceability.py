"""Tests de la matriz de trazabilidad RN.

Verifica build_traceability y print_traceability usando un directorio
temporal con archivos stub que simulan CONTRATOs, tests, y docpact.toml.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from docpact.checker.rn_traceability import (
    CoverageStatus,
    _determine_status,
    _extract_test_functions,
    _is_test_trivial,
    _load_toml_registered_rns,
    _scan_contrato_rn_references,
    _scan_test_files,
    build_traceability,
    print_traceability,
)

# ─── Helpers ────────────────────────────────────────────────────────────────


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """Create a minimal project skeleton with .py files and tests/rn/."""
    # Source files
    (tmp_path / "src").mkdir()
    return tmp_path


def _write_file(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def _write_catalogo(project: Path, reglas: dict) -> Path:
    """Escribe el catálogo explícito del proyecto (.agents/registry/rules.json)."""
    import json

    path = project / ".agents" / "registry" / "rules.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(reglas, indent=2), encoding="utf-8")
    return path


# ─── _load_toml_registered_rns ─────────────────────────────────────────────


class TestLoadTomlRegisteredRns:
    def test_no_toml(self, project: Path) -> None:
        """No docpact.toml → empty dict."""
        assert _load_toml_registered_rns(project) == {}

    def test_empty_toml(self, project: Path) -> None:
        """docpact.toml without rn_patrones → empty dict."""
        _write_file(project / "docpact.toml", '[docpact]\nversion = "1"\n')
        assert _load_toml_registered_rns(project) == {}

    def test_parses_rn_patrones(self, project: Path) -> None:
        """docpact.toml with rn_patrones → maps RN-IDs to config."""
        _write_file(
            project / "docpact.toml",
            """\
            [docpact.rn_patrones.RN-001]
            patron = "validar_ticket"
            type = "business"
            """,
        )
        result = _load_toml_registered_rns(project)
        assert "RN-001" in result
        assert result["RN-001"]["patron"] == "validar_ticket"


# ─── _scan_contrato_rn_references ───────────────────────────────────────────


class TestScanContratoRnReferences:
    def test_finds_rn_in_docstring(self, project: Path) -> None:
        """Detects rn: [RN-001] in a CONTRATO docstring."""
        _write_file(
            project / "src" / "app.py",
            """\
            def validar_ticket(ticket):
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                descripcion: valida un ticket
                \"\"\"
                pass
            """,
        )
        result = _scan_contrato_rn_references(project)
        assert "RN-001" in result
        assert result["RN-001"][0]["function"] == "validar_ticket"
        assert result["RN-001"][0]["file"] == "src/app.py"

    def test_multiple_rns_in_one_function(self, project: Path) -> None:
        """Detects multiple RNs in a single docstring."""
        _write_file(
            project / "src" / "app.py",
            """\
            def procesar(ticket):
                \"\"\"
                CONTRATO:
                rn: [RN-001, RN-002]
                \"\"\"
                pass
            """,
        )
        result = _scan_contrato_rn_references(project)
        assert "RN-001" in result
        assert "RN-002" in result

    def test_no_rn_no_match(self, project: Path) -> None:
        """Docstring without rn: → no match."""
        _write_file(
            project / "src" / "app.py",
            """\
            def normal():
                \"\"\"
                Just a regular docstring.
                \"\"\"
                pass
            """,
        )
        result = _scan_contrato_rn_references(project)
        assert result == {}

    def test_skips_excluded_dirs(self, project: Path) -> None:
        """Files in __pycache__ or .venv are skipped."""
        _write_file(
            project / "__pycache__" / "cached.py",
            'def foo():\n    """CONTRATO:\n    rn: [RN-999]\n    """\n    pass',
        )
        result = _scan_contrato_rn_references(project)
        assert "RN-999" not in result

    def test_syntax_error_skipped(self, project: Path) -> None:
        """Files with syntax errors are silently skipped."""
        _write_file(project / "src" / "bad.py", "def (\n")
        result = _scan_contrato_rn_references(project)
        assert result == {}


# ─── _scan_test_files ────────────────────────────────────────────────────────


class TestScanTestFiles:
    def test_finds_test_by_filename(self, project: Path) -> None:
        """test_rn_001.py maps to RN-001."""
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            """\
            def test_validar():
                assert True
            """,
        )
        result = _scan_test_files(project)
        assert "RN-001" in result
        assert len(result["RN-001"]) == 1
        assert "test_validar" in result["RN-001"][0]["functions"]

    def test_no_rn_dir(self, project: Path) -> None:
        """No tests/rn/ → empty dict."""
        result = _scan_test_files(project)
        assert result == {}

    def test_cross_references_other_rn(self, project: Path) -> None:
        """test_rn_001.py referencing RN-002 also adds to RN-002."""
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            """\
            def test_cross():
                # Uses RN-002 indirectly
                pass
            """,
        )
        result = _scan_test_files(project)
        assert "RN-002" in result

    def test_multiple_functions_extracted(self, project: Path) -> None:
        """All test_ functions are extracted."""
        _write_file(
            project / "tests" / "rn" / "test_rn_005.py",
            """\
            def test_one():
                pass

            def test_two():
                pass
            """,
        )
        result = _scan_test_files(project)
        assert "RN-005" in result
        fns = result["RN-005"][0]["functions"]
        assert "test_one" in fns
        assert "test_two" in fns


# ─── _extract_test_functions ─────────────────────────────────────────────────


class TestExtractTestFunctions:
    def test_extracts_test_names(self) -> None:
        src = "def test_foo(): pass\ndef test_bar(): pass\ndef helper(): pass"
        fns = _extract_test_functions(src)
        assert "test_foo" in fns
        assert "test_bar" in fns
        assert "helper" not in fns

    def test_syntax_error_returns_empty(self) -> None:
        assert _extract_test_functions("def (") == []


# ─── _is_test_trivial ────────────────────────────────────────────────────────


class TestIsTestTrivial:
    def test_empty_body(self) -> None:
        """Function with only a docstring (empty after docstring skip) → trivial."""
        src = 'def test_foo():\n    """docstring."""'
        assert _is_test_trivial(src, "test_foo") is True

    def test_assert_true(self) -> None:
        assert _is_test_trivial("def test_foo():\n    assert True", "test_foo") is True

    def test_assert_one(self) -> None:
        assert _is_test_trivial("def test_foo():\n    assert 1", "test_foo") is True

    def test_real_assertion(self) -> None:
        src = "def test_foo():\n    assert 1 + 1 == 2"
        assert _is_test_trivial(src, "test_foo") is False

    def test_pass_is_trivial(self) -> None:
        """'pass' is a no-op — trivial test."""
        assert _is_test_trivial("def test_foo(): pass", "test_foo") is True

    def test_docstring_then_pass_is_trivial(self) -> None:
        """Docstring + pass → trivial."""
        src = 'def test_foo():\n    """docstring."""\n    pass'
        assert _is_test_trivial(src, "test_foo") is True

    def test_nonexistent_function(self) -> None:
        """If the function doesn't exist in source, returns True (trivial)."""
        assert _is_test_trivial("def test_bar(): pass", "test_foo") is True


# ─── _determine_status ───────────────────────────────────────────────────────


class TestDetermineStatus:
    def test_full(self, project: Path) -> None:
        """Declaracion + prueba real resoluble contra project_root → FULL."""
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_foo():\n    assert 1 + 1 == 2\n",
        )
        status = _determine_status(
            "RN-001",
            [{"file": "src/app.py", "line": 1, "function": "foo"}],
            [
                {
                    "file": "tests/rn/test_rn_001.py",
                    "functions": ["test_foo"],
                    "exists": True,
                    "readable": True,
                }
            ],
            toml_registered=True,
            project_root=project,
        )
        assert status == CoverageStatus.FULL

    def test_sin_project_root_no_es_full(self) -> None:
        """Sin project_root no se puede verificar la evidencia → nunca FULL."""
        status = _determine_status(
            "RN-001",
            [{"file": "src/app.py", "line": 1, "function": "foo"}],
            [{"file": "tests/rn/test_rn_001.py", "functions": ["test_foo"]}],
            toml_registered=True,
        )
        assert status == CoverageStatus.PARTIAL

    def test_declared_only(self) -> None:
        """Has declarations but no tests → DECLARED_ONLY."""
        status = _determine_status(
            "RN-002",
            [{"file": "src/app.py", "line": 1, "function": "bar"}],
            [],
            toml_registered=False,
        )
        assert status == CoverageStatus.DECLARED_ONLY

    def test_test_only(self) -> None:
        """Has tests but no declarations → TEST_ONLY."""
        status = _determine_status(
            "RN-003",
            [],
            [{"file": "tests/rn/test_rn_003.py", "functions": ["test_baz"]}],
            toml_registered=False,
        )
        assert status == CoverageStatus.TEST_ONLY

    def test_orphan_from_toml(self) -> None:
        """Registered in toml but no declarations or tests → ORPHAN."""
        status = _determine_status("RN-004", [], [], toml_registered=True)
        assert status == CoverageStatus.ORPHAN

    def test_orphan_nothing(self) -> None:
        """Not in any source → ORPHAN."""
        status = _determine_status("RN-005", [], [], toml_registered=False)
        assert status == CoverageStatus.ORPHAN


# ─── build_traceability (integration) ────────────────────────────────────────


class TestBuildTraceability:
    def test_empty_project(self, project: Path) -> None:
        """Empty project → empty matrix."""
        matrix = build_traceability(project)
        assert matrix == {}

    def test_full_coverage(self, project: Path) -> None:
        """RN declared in code + test file → FULL."""
        _write_file(
            project / "docpact.toml",
            """\
            [docpact.rn_patrones.RN-001]
            patron = "test"
            """,
        )
        _write_file(
            project / "src" / "app.py",
            """\
            def validar():
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                pass
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_validar():\n    assert 1 + 1 == 2\n",
        )
        matrix = build_traceability(project)
        assert "RN-001" in matrix
        assert matrix["RN-001"]["status"] == "FULL"
        assert matrix["RN-001"]["toml_registered"] is True

    def test_declared_only(self, project: Path) -> None:
        """RN in code but no test file → DECLARED_ONLY."""
        _write_file(
            project / "src" / "app.py",
            """\
            def foo():
                \"\"\"
                CONTRATO:
                rn: [RN-010]
                \"\"\"
                pass
            """,
        )
        matrix = build_traceability(project)
        assert "RN-010" in matrix
        assert matrix["RN-010"]["status"] == "DECLARED_ONLY"

    def test_test_only(self, project: Path) -> None:
        """Test file exists but no CONTRATO declaration → TEST_ONLY."""
        _write_file(
            project / "tests" / "rn" / "test_rn_020.py",
            "def test_something():\n    pass\n",
        )
        matrix = build_traceability(project)
        assert "RN-020" in matrix
        assert matrix["RN-020"]["status"] == "TEST_ONLY"

    def test_orphan(self, project: Path) -> None:
        """RN in toml only → ORPHAN."""
        _write_file(
            project / "docpact.toml",
            """\
            [docpact.rn_patrones.RN-030]
            patron = "orphan_test"
            """,
        )
        matrix = build_traceability(project)
        assert "RN-030" in matrix
        assert matrix["RN-030"]["status"] == "ORPHAN"


# ─── print_traceability ──────────────────────────────────────────────────────


class TestPrintTraceability:
    def test_empty(self, capsys: pytest.CaptureFixture) -> None:
        """Empty matrix → helpful message."""
        print_traceability({})
        captured = capsys.readouterr()
        assert "No RNs found" in captured.out

    def test_prints_summary(self, capsys: pytest.CaptureFixture) -> None:
        """Matrix prints with header and summary."""
        matrix = {
            "RN-001": {
                "status": "FULL",
                "declarations": [{"file": "src/app.py", "function": "foo"}],
                "test_files": [{"file": "tests/rn/test_rn_001.py"}],
                "toml_registered": True,
            },
            "RN-002": {
                "status": "DECLARED_ONLY",
                "declarations": [{"file": "src/app.py", "function": "bar"}],
                "test_files": [],
                "toml_registered": False,
            },
        }
        print_traceability(matrix)
        captured = capsys.readouterr()
        assert "RN TRACEABILITY MATRIX" in captured.out
        assert "RN-001" in captured.out
        assert "RN-002" in captured.out
        assert "FULL: 1" in captured.out
        assert "DECLARED_ONLY: 1" in captured.out
        assert "Coverage: 50%" in captured.out


# ─── DP10: catálogo explícito, pistas y evidencia suficiente ────────────────


class TestCatalogoExplicito:
    """Escenarios de la ficha DP10 sobre rn_traceability."""

    def test_proyecto_ajeno_sin_catalogo_no_emite_ids_espurios(
        self, project: Path
    ) -> None:
        """Proyecto sin catálogo ni REGISTRO: solo IDs canónicos, sin espurios."""
        _write_file(
            project / "src" / "app.py",
            """\
            def validar():
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                pass
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_validar():\n    assert 1 + 1 == 2\n",
        )
        matrix = build_traceability(project)
        assert set(matrix) == {"RN-001"}
        assert matrix["RN-001"]["status"] == "FULL"

    def test_nombre_de_archivo_es_pista_no_autoridad(self, project: Path) -> None:
        """test_rn_bit_001.py resuelve a RN-BIT-001 (catálogo), no a RN-bit_001."""
        _write_catalogo(
            project,
            {
                "RN-BIT-001": {
                    "code": "RN-BIT-001",
                    "domain": "BIT",
                    "must": "Bitácora interna",
                    "files": ["src/app.py"],
                    "test_file": "tests/rn/test_rn_bit_001.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        _write_file(
            project / "src" / "app.py",
            """\
            def bitacora():
                \"\"\"
                CONTRATO:
                rn: [RN-BIT-001]
                \"\"\"
                pass
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_bit_001.py",
            "def test_bitacora():\n    assert 1 + 1 == 2\n",
        )
        matrix = build_traceability(project)
        assert "RN-BIT-001" in matrix
        assert "RN-bit_001" not in matrix
        assert matrix["RN-BIT-001"]["status"] == "FULL"

    def test_pista_sin_catalogo_no_emite_clave_espuria(self, project: Path) -> None:
        """Sin catalogo, si el archivo trae el ID canonico no se duplica la pista."""
        _write_file(
            project / "tests" / "rn" / "test_rn_bit_001.py",
            '# RN-BIT-001\ndef test_bit():\n    assert 1 + 1 == 2\n'
        )
        matrix = build_traceability(project)
        assert "RN-BIT-001" in matrix
        assert "RN-bit_001" not in matrix

    def test_pista_sin_catalogo_se_usa_sin_id_canonico(self, project: Path) -> None:
        """Sin catalogo ni ID canonico en el archivo, la pista si se usa."""
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            'def test_validar():\n    assert 1 + 1 == 2\n'
        )
        matrix = build_traceability(project)
        assert "RN-001" in matrix

    def test_catalogo_trae_rn_que_solo_existe_en_catalogo(self, project: Path) -> None:
        """RN declarada solo en el catálogo aparece igual en la matriz."""
        _write_catalogo(
            project,
            {
                "RN-GAS-013": {
                    "code": "RN-GAS-013",
                    "must": "Tecnicos restringidos a sus propios gastos",
                    "files": ["src/views_gastos.py"],
                    "test_file": "tests/gotchas/test_compliance.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        _write_file(
            project / "src" / "views_gastos.py",
            "def gastos():\n    # RN-GAS-013\n    pass\n",
        )
        _write_file(
            project / "tests" / "gotchas" / "test_compliance.py",
            "def test_gastos():\n    assert 1 + 1 == 2\n",
        )
        matrix = build_traceability(project)
        assert "RN-GAS-013" in matrix
        assert matrix["RN-GAS-013"]["catalog_registered"] is True
        assert matrix["RN-GAS-013"]["status"] == "FULL"

    def test_test_file_del_catalogo_fuera_de_tests_rn(self, project: Path) -> None:
        """El test_file declarado en el catálogo se consume aunque no viva en tests/rn/."""
        _write_catalogo(
            project,
            {
                "RN-MAN-001": {
                    "must": "Mantenciones exigen ownership",
                    "files": ["src/views_mantenciones.py"],
                    "test_file": "tests/gotchas/test_compliance.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        _write_file(
            project / "src" / "views_mantenciones.py",
            "def mantenciones():\n    pass\n",
        )
        _write_file(
            project / "tests" / "gotchas" / "test_compliance.py",
            "def test_mantencion():\n    assert 1 + 1 == 2\n",
        )
        matrix = build_traceability(project)
        assert "RN-MAN-001" in matrix
        archivos = [t["file"] for t in matrix["RN-MAN-001"]["test_files"]]
        assert "tests/gotchas/test_compliance.py" in archivos

    def test_referencias_inline_filtradas_por_catalogo(self, project: Path) -> None:
        """Sin catálogo se mantienen las referencias inline; con catálogo, solo IDs canónicos."""
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_x():\n    # RN-BIT\n    assert 1 + 1 == 2\n",
        )
        matrix = build_traceability(project)
        assert "RN-BIT" in matrix  # sin catálogo: comportamiento histórico

        _write_catalogo(
            project,
            {
                "RN-BIT-001": {
                    "must": "Bitácora interna",
                    "files": ["src/app.py"],
                    "test_file": "tests/rn/test_rn_001.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        matrix = build_traceability(project)
        assert "RN-BIT" not in matrix  # prefijo no canónico: no es una RN


class TestEvidenciaSuficiente:
    """FULL solo con evidencia real: nunca con evidencia insuficiente."""

    def test_prueba_trivial_no_es_full(self, project: Path) -> None:
        """Prueba trivial (assert True) → PARTIAL, nunca FULL."""
        _write_file(
            project / "src" / "app.py",
            """\
            def validar():
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                pass
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_trivial():\n    assert True\n",
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "PARTIAL"
        assert "trivial" in matrix["RN-001"]["reason"]

    def test_setup_previo_no_salva_assert_trivial(self, project: Path) -> None:
        """'x = 1; assert True' sigue siendo trivial -> PARTIAL, nunca FULL."""
        _write_file(
            project / "src" / "app.py",
            'def validar():\n    """CONTRATO:\n    rn: [RN-001]\n    """\n    pass\n'
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            'def test_fake():\n    x = 1\n    assert True\n'
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "PARTIAL"
        assert "trivial" in matrix["RN-001"]["reason"]

    def test_setup_sin_verificacion_no_es_prueba(self, project: Path) -> None:
        """'x = 1; y = 2' no verifica nada -> PARTIAL, nunca FULL."""
        _write_file(
            project / "src" / "app.py",
            'def validar():\n    """CONTRATO:\n    rn: [RN-001]\n    """\n    pass\n'
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            'def test_sin_assert():\n    x = 1\n    y = 2\n'
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "PARTIAL"
        assert "trivial" in matrix["RN-001"]["reason"]

    def test_pytest_raises_es_verificacion_real(self, project: Path) -> None:
        """pytest.raises cuenta como verificacion real -> FULL."""
        _write_file(
            project / "src" / "app.py",
            'def validar():\n    """CONTRATO:\n    rn: [RN-001]\n    """\n    pass\n'
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            'import pytest\n\ndef test_error():\n    with pytest.raises(ValueError):\n        raise ValueError(\'x\')\n'
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "FULL"

    def test_prueba_vacia_no_es_full(self, project: Path) -> None:
        """Archivo de test sin funciones test_* → PARTIAL."""
        _write_file(
            project / "src" / "app.py",
            """\
            def validar():
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                pass
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "# sin pruebas\n",
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "PARTIAL"
        assert "test_*" in matrix["RN-001"]["reason"]

    def test_trivial_al_lado_de_otra_valida(self, project: Path) -> None:
        """Una prueba trivial junto a otra válida → FULL (no todas son triviales)."""
        _write_file(
            project / "src" / "app.py",
            """\
            def validar():
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                pass
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            """\
            def test_trivial():
                assert True

            def test_real():
                assert 1 + 1 == 2
            """,
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "FULL"

    def test_trivial_en_un_archivo_y_valida_en_otro(self, project: Path) -> None:
        # Semantica: las pruebas triviales no bloquean por si solas; solo si
        # TODAS las funciones de prueba de la RN son triviales el estado baja
        # a PARTIAL. Una prueba trivial junto a otra real no impide FULL.
        """Misma RN con prueba trivial y otra real -> FULL."""
        _write_file(
            project / "src" / "app.py",
            'def validar():\n    """CONTRATO:\n    rn: [RN-002]\n    """\n    pass\n'
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            '# RN-002\ndef test_trivial():\n    pass\n'
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_002.py",
            '# RN-002\ndef test_real():\n    assert 1 + 1 == 2\n'
        )
        matrix = build_traceability(project)
        archivos = [t["file"] for t in matrix["RN-002"]["test_files"]]
        assert len(archivos) == 2
        assert matrix["RN-002"]["status"] == "FULL"

    def test_archivo_ilegible_bloquea_full(self, project: Path) -> None:
        """Una evidencia rota (ilegible) bloquea FULL aunque otra sea real."""
        # El catalogo declara que la RN-002 se prueba en test_rn_001.py.
        _write_catalogo(
            project,
            {
                "RN-002": {
                    "must": "Regla con evidencia rota",
                    "files": ["src/app.py"],
                    "test_file": "tests/rn/test_rn_001.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        _write_file(
            project / "src" / "app.py",
            'def validar():\n    """CONTRATO:\n    rn: [RN-002]\n    """\n    pass\n'
        )
        roto = _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            'def test_real():\n    assert 1 + 1 == 2\n'
        )
        original = Path.read_text

        def fake_read_text(self: Path, *args, **kwargs):
            if self == roto:
                raise PermissionError(13, "Permission denied")
            return original(self, *args, **kwargs)

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(Path, "read_text", fake_read_text)
            matrix = build_traceability(project)

        assert matrix["RN-002"]["status"] == "PARTIAL"
        assert "legible" in matrix["RN-002"]["reason"]

    def test_marcador_sin_prueba(self, project: Path) -> None:
        """Marcador # RN-XXX sin prueba asociada → DECLARED_ONLY, nunca FULL."""
        _write_catalogo(
            project,
            {
                "RN-001": {
                    "must": "Regla declarada en el catálogo",
                    "files": [],
                    "test_file": None,
                    "has_test": False,
                    "status": "PENDING",
                }
            },
        )
        _write_file(
            project / "src" / "app.py",
            "def validar():\n    # RN-001\n    pass\n",
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "DECLARED_ONLY"
        assert "sin pruebas" in matrix["RN-001"]["reason"]

    def test_marcador_no_crea_reglas_nuevas(self, project: Path) -> None:
        """Un comentario con un RN desconocido no inventa una regla en la matriz."""
        _write_file(
            project / "src" / "app.py",
            "def validar():\n    # RN-999\n    pass\n",
        )
        matrix = build_traceability(project)
        assert "RN-999" not in matrix

    def test_test_file_declarado_que_no_existe(self, project: Path) -> None:
        """El catálogo declara un test_file inexistente → PARTIAL, nunca FULL."""
        _write_catalogo(
            project,
            {
                "RN-TKT-006": {
                    "must": "Ticket en terreno encadenado",
                    "files": ["src/models.py"],
                    "test_file": "tests/rn/test_rn_tkt_006.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        _write_file(project / "src" / "models.py", "def modelo():\n    pass\n")
        matrix = build_traceability(project)
        assert "RN-TKT-006" in matrix
        assert matrix["RN-TKT-006"]["status"] == "PARTIAL"
        assert "no existe" in matrix["RN-TKT-006"]["reason"]

    def test_archivo_de_prueba_ilegible_no_es_full(
        self, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Archivo de prueba ilegible → PARTIAL, nunca FULL."""
        _write_file(
            project / "src" / "app.py",
            """\
            def validar():
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                pass
            """,
        )
        test_file = _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_real():\n    assert 1 + 1 == 2\n",
        )
        original = Path.read_text

        def fake_read_text(self: Path, *args, **kwargs):
            if self == test_file:
                raise PermissionError(13, "Permission denied")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fake_read_text)
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "PARTIAL"
        assert "legible" in matrix["RN-001"]["reason"]

class TestResolucionDeRutas:
    """Las rutas siempre se resuelven contra project_root, nunca contra cwd."""

    def test_cwd_distinto_de_project_root(
        self, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ejecutar desde otro directorio no cambia el resultado."""
        _write_file(
            project / "src" / "app.py",
            """\
            def validar():
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                pass
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_real():\n    assert 1 + 1 == 2\n",
        )
        otro = tmp_path / "otro"
        otro.mkdir()
        monkeypatch.chdir(otro)
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "FULL"
        assert matrix["RN-001"]["test_files"][0]["file"] == "tests/rn/test_rn_001.py"

    def test_ruta_absoluta_se_respeta(self, project: Path) -> None:
        """Una ruta absoluta en la entrada de test se usa tal cual."""
        test_file = _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_real():\n    assert 1 + 1 == 2\n",
        )
        status = _determine_status(
            "RN-001",
            [{"file": "src/app.py", "line": 1, "function": "foo"}],
            [
                {
                    "file": str(test_file),
                    "functions": ["test_real"],
                    "exists": True,
                    "readable": True,
                }
            ],
            toml_registered=False,
            project_root=project,
        )
        assert status == CoverageStatus.FULL


class TestSalidaLegible:
    def test_full_no_es_aprobacion_funcional(
        self, capsys: pytest.CaptureFixture
    ) -> None:
        """La salida aclara que FULL es trazabilidad, no aprobación funcional."""
        matrix = {
            "RN-001": {
                "status": "FULL",
                "declarations": [{"file": "src/app.py", "function": "foo"}],
                "test_files": [{"file": "tests/rn/test_rn_001.py"}],
                "toml_registered": True,
                "catalog_registered": False,
                "reason": "declarada y con pruebas reales",
            }
        }
        print_traceability(matrix)
        captured = capsys.readouterr()
        assert "aprobacion funcional" in captured.out

    def test_motivo_se_muestra_para_estados_no_full(
        self, capsys: pytest.CaptureFixture
    ) -> None:
        """PARTIAL muestra el motivo del por qué."""
        matrix = {
            "RN-002": {
                "status": "PARTIAL",
                "declarations": [{"file": "src/app.py", "function": "foo"}],
                "test_files": [{"file": "tests/rn/test_rn_002.py"}],
                "toml_registered": False,
                "catalog_registered": False,
                "reason": "las pruebas de 'tests/rn/test_rn_002.py' son triviales",
            }
        }
        print_traceability(matrix)
        captured = capsys.readouterr()
        assert "motivo:" in captured.out
        assert "triviales" in captured.out
