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
        src = "def test_foo():\n    assert validar(1) == 2"
        assert _is_test_trivial(src, "test_foo") is False

    def test_assert_constante_es_trivial(self) -> None:
        """'assert 1 + 1 == 2' ya no acredita: es una expresion constante."""
        src = "def test_foo():\n    assert 1 + 1 == 2"
        assert _is_test_trivial(src, "test_foo") is True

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
            project / "src" / "app.py",
            "def foo(valor):\n    return valor * 2\n",
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import foo\n\ndef test_foo():\n    assert foo(5) == 10\n",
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
            def validar(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                return valor * 2
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\ndef test_validar():\n"
            "    assert validar(5) == 10\n",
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
            def foo(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-010]
                \"\"\"
                return valor * 2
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
            def validar(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                return valor * 2
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\ndef test_validar():\n"
            "    assert validar(5) == 10\n",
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
            def bitacora(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-BIT-001]
                \"\"\"
                return valor * 2
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_bit_001.py",
            "from app import bitacora\n\ndef test_bitacora():\n"
            "    assert bitacora(3) == 6\n",
        )
        matrix = build_traceability(project)
        assert "RN-BIT-001" in matrix
        assert "RN-bit_001" not in matrix
        assert matrix["RN-BIT-001"]["status"] == "FULL"

    def test_pista_sin_catalogo_no_emite_clave_espuria(self, project: Path) -> None:
        """Sin catalogo, si el archivo trae el ID canonico no se duplica la pista."""
        _write_file(
            project / "tests" / "rn" / "test_rn_bit_001.py",
            '# RN-BIT-001\nfrom app import validar\n\n'
            'def test_bit():\n    assert validar(5) == 10\n'
        )
        matrix = build_traceability(project)
        assert "RN-BIT-001" in matrix
        assert "RN-bit_001" not in matrix

    def test_pista_sin_catalogo_se_usa_sin_id_canonico(self, project: Path) -> None:
        """Sin catalogo ni ID canonico en el archivo, la pista si se usa."""
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            'from app import validar\n\n'
            'def test_validar():\n    assert validar(5) == 10\n'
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
            "def gastos(valor):\n    # RN-GAS-013\n    return valor * 2\n",
        )
        _write_file(
            project / "tests" / "gotchas" / "test_compliance.py",
            "from views_gastos import gastos\n\ndef test_gastos():\n"
            "    assert gastos(2) == 4\n",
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
            "def mantenciones(valor):\n    return valor * 2\n",
        )
        _write_file(
            project / "tests" / "gotchas" / "test_compliance.py",
            "from views_mantenciones import mantenciones\n\n"
            "def test_mantencion():\n    assert mantenciones(2) == 4\n",
        )
        matrix = build_traceability(project)
        assert "RN-MAN-001" in matrix
        archivos = [t["file"] for t in matrix["RN-MAN-001"]["test_files"]]
        assert "tests/gotchas/test_compliance.py" in archivos

    def test_referencias_inline_filtradas_por_catalogo(self, project: Path) -> None:
        """Sin catálogo se mantienen las referencias inline; con catálogo, solo IDs canónicos."""
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\ndef test_x():\n"
            "    # RN-BIT\n    assert validar(5) == 10\n",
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
            def validar(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                return valor * 2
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
            'def validar(valor):\n    """CONTRATO:\n    rn: [RN-001]\n    """\n'
            '    if valor < 0:\n        raise ValueError("negativo")\n    return valor * 2\n'
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            'import pytest\n\nfrom app import validar\n\ndef test_error():\n'
            '    with pytest.raises(ValueError):\n        validar(-1)\n'
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "FULL"

    def test_prueba_vacia_no_es_full(self, project: Path) -> None:
        """Archivo de test sin funciones test_* → PARTIAL."""
        _write_file(
            project / "src" / "app.py",
            """\
            def validar(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                return valor * 2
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
            def validar(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                return valor * 2
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            """\
            from app import validar

            def test_trivial():
                assert True

            def test_real():
                assert validar(5) == 10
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
            '# RN-002\nfrom app import validar\n\n'
            'def test_real():\n    assert validar(5) == 10\n'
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
            'from app import validar\n\ndef test_real():\n    assert validar(5) == 10\n'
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
            def validar(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                return valor * 2
            """,
        )
        test_file = _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\ndef test_real():\n"
            "    assert validar(5) == 10\n",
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
            def validar(valor):
                \"\"\"
                CONTRATO:
                rn: [RN-001]
                \"\"\"
                return valor * 2
            """,
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\ndef test_real():\n    assert validar(5) == 10\n",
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
            "from app import foo\n\ndef test_real():\n    assert foo(5) == 10\n",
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


# ─── DP10-v2: evidencia real y vinculo con lo declarado ───────────────────


def _proyecto_con_rn(
    project: Path,
    rn_id: str = "RN-001",
    funcion: str = "validar",
    modulo: str = "app",
) -> None:
    """Escribe un modulo con una funcion que declara la RN en su CONTRATO."""
    _write_file(
        project / "src" / f"{modulo}.py",
        f"""\
def {funcion}(valor):
    \"""
    CONTRATO:
    rn: [{rn_id}]
    \"""
    if valor < 0:
        raise ValueError("negativo")
    return valor * 2
""",
    )


def _proyecto_con_paquete(project: Path, rn_id: str = "RN-001") -> None:
    """Paquete 'app' con 'core' declarando la RN y un subpaquete 'sub' equivalente."""
    modulo = f"""\
def validar(valor):
    '''
    CONTRATO:
    rn: [{rn_id}]
    '''
    if valor < 0:
        raise ValueError("negativo")
    return valor * 2
"""
    _write_file(project / "src" / "app" / "__init__.py", "from .core import validar\n")
    _write_file(project / "src" / "app" / "core.py", modulo)
    _write_file(project / "src" / "app" / "otro.py", "def validar(valor):\n    return valor\n")
    _write_file(project / "src" / "app" / "sub" / "__init__.py", "from .core import validar\n")
    _write_file(project / "src" / "app" / "sub" / "core.py", modulo)


def _estado(project: Path, rn_id: str = "RN-001") -> str:
    """Estado de cobertura de la RN en la matriz de trazabilidad."""
    return build_traceability(project)[rn_id]["status"]


class TestEvidenciaRealYVinculo:
    """FULL exige verificacion real Y vinculo demostrable con lo declarado."""

    @pytest.mark.parametrize(
        "cuerpo",
        [
            "assert 1 + 1 == 2",
            'assert len("abc") == 3',
            "a = 1\nb = 1\nassert a == b",
            "assert x == x",
            "assert validar(5) or True",
            "return\nassert validar(5) == 10",
            "if True:\n    return\nassert validar(5) == 10",
            "if False:\n    assert validar(5) == 10",
            "for _ in []:\n    assert validar(5) == 10",
            "def inner():\n    assert validar(5) == 10",
            "try:\n    assert validar(5) == 10\nexcept Exception:\n    pass",
            "with pytest.raises(ValueError):\n    raise ValueError('x')",
        ],
    )
    def test_evidencia_insuficiente_es_partial(
        self, project: Path, cuerpo: str
    ) -> None:
        """Sin verificacion real la RN queda PARTIAL, nunca FULL."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import pytest\n\nfrom app import validar\n\n\n"
            "def test_algo():\n" + textwrap.indent(cuerpo, "    ") + "\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_assert_unittest_trivial_es_partial(self, project: Path) -> None:
        """self.assertEqual(1 + 1, 2) es tautologico -> PARTIAL."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "class TestAlgo:\n"
            "    def test_algo(self):\n"
            "        self.assertEqual(1 + 1, 2)\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_skip_omitido_es_partial(self, project: Path) -> None:
        """@pytest.mark.skip no acredita -> PARTIAL."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import pytest\n\nfrom app import validar\n\n\n"
            "@pytest.mark.skip\n"
            "def test_algo():\n"
            "    assert validar(5) == 10\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_pytest_skip_antes_del_assert_es_partial(self, project: Path) -> None:
        """pytest.skip() antes del assert deja el assert muerto -> PARTIAL."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import pytest\n\nfrom app import validar\n\n\n"
            "def test_algo():\n"
            "    pytest.skip('x')\n"
            "    assert validar(5) == 10\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_pytest_raises_con_llamada_real_es_full(self, project: Path) -> None:
        """with pytest.raises(ValueError): validar(-1) si acredita."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import pytest\n\nfrom app import validar\n\n\n"
            "def test_algo():\n"
            "    with pytest.raises(ValueError):\n"
            "        validar(-1)\n",
        )
        assert _estado(project) == "FULL"

    def test_prueba_inutil_y_prueba_ajena_es_partial(self, project: Path) -> None:
        """Prueba inutil + prueba ajena -> PARTIAL: ninguna esta vinculada."""
        _proyecto_con_rn(project)
        _write_file(project / "otro.py", "def otra_fn():\n    return 1\n")
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from otro import otra_fn\n\n\n"
            "def test_inutil():\n"
            "    assert True\n\n\n"
            "def test_ajena():\n"
            "    assert otra_fn() == 1\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_solo_prueba_ajena_es_partial(self, project: Path) -> None:
        """Una unica prueba ajena a lo declarado -> PARTIAL."""
        _proyecto_con_rn(project)
        _write_file(project / "otro.py", "def otra_fn():\n    return 1\n")
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from otro import otra_fn\n\n\n"
            "def test_ajena():\n"
            "    assert otra_fn() == 1\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_prueba_real_vinculada_es_full(self, project: Path) -> None:
        """Una prueba que ejercita la funcion declarada -> FULL."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_algo():\n"
            "    assert validar(5) == 10\n",
        )
        assert _estado(project) == "FULL"

    def test_trivial_y_real_vinculada_es_full(self, project: Path) -> None:
        """Una prueba trivial no impide FULL si hay otra vinculada y real."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_inutil():\n"
            "    assert True\n\n\n"
            "def test_real():\n"
            "    assert validar(5) == 10\n",
        )
        assert _estado(project) == "FULL"

    def test_archivo_compartido_por_dos_rn(self, project: Path) -> None:
        """Archivo compartido: RN-001 trivial -> PARTIAL, RN-002 real -> FULL."""
        _proyecto_con_rn(project, "RN-001", "validar", "app")
        _proyecto_con_rn(project, "RN-002", "validar2", "seguro")
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_rn_001_trivial():\n"
            "    assert True\n\n\n"
            "def test_rn_002_real():\n"
            '    """RN-002."""\n'
            "    from seguro import validar2\n"
            "    assert validar2(5) == 10\n",
        )
        matrix = build_traceability(project)
        assert matrix["RN-001"]["status"] == "PARTIAL"
        assert matrix["RN-002"]["status"] == "FULL"


class TestTransparenciaDelCatalogo:
    """Las RNs declaradas fuera del catalogo siguen visibles y explicadas."""

    def test_rn_fuera_del_catalogo_lo_reporta(self, project: Path) -> None:
        """Una RN en CONTRATO pero ausente del catalogo se explica en el motivo."""
        _write_catalogo(
            project,
            {
                "RN-BIT-001": {
                    "must": "Bitacora interna",
                    "files": ["src/bitacora.py"],
                    "test_file": "tests/rn/test_rn_bit_001.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        _write_file(
            project / "src" / "audit.py",
            'def registrar_accion():\n    """CONTRATO:\n    rn: [RN-AUD-001]\n    """\n'
            "    pass\n",
        )
        matrix = build_traceability(project)
        assert "RN-AUD-001" in matrix
        assert matrix["RN-AUD-001"]["status"] == "DECLARED_ONLY"
        assert "ausente del catalogo explicito" in matrix["RN-AUD-001"]["reason"]

    def test_resumen_desglosa_el_catalogo(
        self, project: Path, capsys: pytest.CaptureFixture
    ) -> None:
        """El resumen separa las RNs del catalogo de las que solo estan en codigo."""
        _write_catalogo(
            project,
            {
                "RN-BIT-001": {
                    "must": "Bitacora interna",
                    "files": ["src/bitacora.py"],
                    "test_file": "tests/rn/test_rn_bit_001.py",
                    "has_test": True,
                    "status": "IMPLEMENTED",
                }
            },
        )
        _write_file(
            project / "src" / "audit.py",
            'def registrar_accion():\n    """CONTRATO:\n    rn: [RN-AUD-001]\n    """\n'
            "    pass\n",
        )
        matrix = build_traceability(project)
        print_traceability(matrix)
        salida = capsys.readouterr().out
        assert "Catalogo explicito:" in salida
        assert "Solo en codigo:" in salida


class TestVinculoSinEvasion:
    """Mencionar la RN no es vinculo: la prueba debe tocar lo declarado."""

    def _proyecto_con_app(self, project: Path) -> None:
        """RN-001 declarada en 'validar' dentro de src/app.py."""
        _write_file(
            project / "src" / "app.py",
            """
def validar(valor):
    '''
    CONTRATO:
    rn: [RN-001]
    '''
    return valor * 2


def otra_en_mismo_modulo(valor):
    return valor
""",
        )
        _write_file(
            project / "otro.py",
            """
def otra_funcion(valor):
    return valor
""",
        )

    def test_mencion_en_comentario_no_es_full(self, project: Path) -> None:
        """Un comentario '# RN-001' en una prueba ajena NO acredita la RN."""
        self._proyecto_con_app(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from otro import otra_funcion\n\n\n"
            "def test_ajena():\n"
            "    # RN-001\n"
            "    assert otra_funcion(1) == 2\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_mencion_en_docstring_no_es_full(self, project: Path) -> None:
        """Un docstring 'RN-001' en una prueba ajena NO acredita la RN."""
        self._proyecto_con_app(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from otro import otra_funcion\n\n\n"
            "def test_ajena():\n"
            '    """RN-001."""\n'
            "    assert otra_funcion(1) == 2\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_archivo_dedicado_con_prueba_ajena_no_es_full(self, project: Path) -> None:
        """Archivo dedicado a la RN con prueba inutil + prueba ajena -> PARTIAL."""
        self._proyecto_con_app(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            '"""RN-001."""\n\nfrom otro import otra_funcion\n\n\n'
            "def test_inutil():\n"
            "    assert True\n\n\n"
            "def test_ajena():\n"
            "    assert otra_funcion(1) == 2\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_otro_simbolo_del_modulo_declarado_no_es_full(self, project: Path) -> None:
        """'from app import otra_en_mismo_modulo' no acredita 'app:validar'."""
        self._proyecto_con_app(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import otra_en_mismo_modulo\n\n\n"
            "def test_ajena():\n"
            '    """RN-001."""\n'
            "    assert otra_en_mismo_modulo(1) == 2\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_simbolo_declarado_si_es_full(self, project: Path) -> None:
        """'from app import validar' (la funcion declarada) si acredita."""
        self._proyecto_con_app(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_real():\n"
            "    assert validar(5) == 10\n",
        )
        assert _estado(project) == "FULL"

    def test_integracion_de_aplicacion_es_full(self, project: Path) -> None:
        """Un test de integracion que maneja la app e importa codigo propio es FULL."""
        _write_file(
            project / "src" / "views.py",
            """
def ticket_create():
    '''
    CONTRATO:
    rn: [RN-001]
    '''
    pass
""",
        )
        _write_file(
            project / "conftest.py",
            """
def make_auth_client(user):
    return user
""",
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            '"""RN-001."""\n\nfrom conftest import make_auth_client\n\n\n'
            "def test_algo():\n"
            "    client = make_auth_client('u')\n"
            "    resp = client.get('/x')\n"
            "    assert resp == 200\n",
        )
        assert _estado(project) == "FULL"

# ─── DP10-v2 fix v3: el vinculo exige dependencia real ───────────────────────


class TestVinculoPorDependenciaReal:
    """Importar cualquier simbolo del paquete NO acredita la RN declarada."""

    def _proyecto_con_paquete(self, project: Path) -> None:
        """RN-001 declarada en 'crear_notificacion' (src/servicios/notificaciones.py)."""
        _write_file(
            project / "src" / "servicios" / "notificaciones.py",
            """
def crear_notificacion(texto):
    '''
    CONTRATO:
    rn: [RN-001]
    '''
    return texto
""",
        )
        _write_file(
            project / "src" / "servicios" / "ayuda.py",
            """
def otra_cosa(valor):
    return valor
""",
        )

    def _proyecto_con_call_chain(self, project: Path) -> None:
        """El simbolo ejercitado USA de verdad a la funcion declarada."""
        _write_file(
            project / "src" / "servicios" / "notificaciones.py",
            """
def crear_notificacion(texto):
    '''
    CONTRATO:
    rn: [RN-001]
    '''
    return texto


def _reexporta():
    from servicios.ayuda import otra_cosa
    return otra_cosa
""",
        )
        _write_file(
            project / "src" / "servicios" / "ayuda.py",
            """
from servicios.notificaciones import crear_notificacion


def otra_cosa(valor):
    return crear_notificacion(valor)
""",
        )

    def _proyecto_con_unidad_que_usa(self, project: Path) -> None:
        """La funcion declarada INVOCA al simbolo ejercitado."""
        _write_file(
            project / "src" / "servicios" / "notificaciones.py",
            """
from servicios.ayuda import otra_cosa


def crear_notificacion(texto):
    '''
    CONTRATO:
    rn: [RN-001]
    '''
    return otra_cosa(texto)
""",
        )
        _write_file(
            project / "src" / "servicios" / "ayuda.py",
            """
def otra_cosa(valor):
    return valor
""",
        )

    def test_simbolo_cualquiera_del_paquete_no_es_full(self, project: Path) -> None:
        """'from servicios.ayuda import otra_cosa' no acredita la RN declarada."""
        self._proyecto_con_paquete(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from servicios.ayuda import otra_cosa\n\n\n"
            "def test_ajena():\n"
            '    """RN-001."""\n'
            "    assert otra_cosa(1) == 2\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_import_del_modulo_del_paquete_no_es_full(self, project: Path) -> None:
        """'import servicios; servicios.ayuda.otra_cosa(1)' tampoco acredita."""
        self._proyecto_con_paquete(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import servicios\n\n\n"
            "def test_ajena():\n"
            '    """RN-001."""\n'
            "    assert servicios.ayuda.otra_cosa(1) == 2\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_import_sin_call_chain_no_es_full(self, project: Path) -> None:
        """Importar el simbolo no basta: la unidad declarada debe usarlo."""
        self._proyecto_con_paquete(project)
        _write_file(
            project / "src" / "servicios" / "notificaciones.py",
            """
from servicios.ayuda import otra_cosa


def crear_notificacion(texto):
    '''
    CONTRATO:
    rn: [RN-001]
    '''
    return texto
""",
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from servicios.ayuda import otra_cosa\n\n\n"
            "def test_ajena():\n"
            '    """RN-001."""\n'
            "    assert otra_cosa(1) == 1\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_call_chain_desde_el_simbolo_es_full(self, project: Path) -> None:
        """El simbolo ejercitado usa de verdad a la funcion declarada: FULL."""
        self._proyecto_con_call_chain(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from servicios.ayuda import otra_cosa\n\n\n"
            "def test_real():\n"
            '    """RN-001."""\n'
            "    assert otra_cosa(1) == 1\n",
        )
        assert _estado(project) == "FULL"

    def test_call_chain_hacia_el_simbolo_es_full(self, project: Path) -> None:
        """La funcion declarada invoca al simbolo ejercitado: FULL."""
        self._proyecto_con_unidad_que_usa(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from servicios.ayuda import otra_cosa\n\n\n"
            "def test_real():\n"
            '    """RN-001."""\n'
            "    assert otra_cosa(1) == 1\n",
        )
        assert _estado(project) == "FULL"

    def test_trivial_y_vinculada_por_call_chain_es_full(self, project: Path) -> None:
        """Un test trivial no impide FULL si hay otro vinculado de verdad."""
        self._proyecto_con_call_chain(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from servicios.ayuda import otra_cosa\n\n\n"
            "def test_inutil():\n"
            "    assert True\n\n\n"
            "def test_real():\n"
            '    """RN-001."""\n'
            "    assert otra_cosa(1) == 1\n",
        )
        assert _estado(project) == "FULL"

# ─── DP10-v2 fix v4: shadowing ──────────────────────────────────────────────


class TestSinShadowing:
    """Un stub local con el nombre de la unidad NO acredita la RN."""

    def _proyecto(self, project: Path) -> None:
        """RN-001 declarada en 'validar' (src/app.py)."""
        _write_file(
            project / "src" / "app.py",
            """
def validar(valor):
    '''
    CONTRATO:
    rn: [RN-001]
    '''
    return valor * 2
""",
        )

    def test_stub_local_sin_import_no_es_full(self, project: Path) -> None:
        """Un stub local, sin importar la app, no acredita la RN."""
        self._proyecto(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def test_x():\n"
            "    def validar(valor):\n"
            "        return valor * 2\n"
            "    assert validar(2) == 4\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_stub_local_con_import_no_es_full(self, project: Path) -> None:
        """El stub local tapa al import: el test nunca toco la unidad real."""
        self._proyecto(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_x():\n"
            "    def validar(valor):\n"
            "        return valor * 2\n"
            "    assert validar(2) == 4\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_stub_local_a_nivel_de_modulo_no_es_full(self, project: Path) -> None:
        """Un stub a nivel de modulo del archivo de prueba tampoco acredita."""
        self._proyecto(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "def validar(valor):\n"
            "    return valor * 2\n\n\n"
            "def test_x():\n"
            "    assert validar(2) == 4\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_import_real_si_es_full(self, project: Path) -> None:
        """Sin shadowing, el import real de la unidad si acredita."""
        self._proyecto(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_x():\n"
            "    assert validar(2) == 4\n",
        )
        assert _estado(project) == "FULL"

    def test_import_con_alias_si_es_full(self, project: Path) -> None:
        """El alias resuelve a la unidad: 'from app import validar as v'."""
        self._proyecto(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar as v\n\n\n"
            "def test_x():\n"
            "    assert v(2) == 4\n",
        )
        assert _estado(project) == "FULL"


# ─── DP10-v2 fix v4: assert con valor efectivo constante ─────────────────────


class TestAssertConValorEfectivoConstante:
    """Un assert cuyo valor efectivo no depende del resultado no acredita."""

    @pytest.mark.parametrize(
        "cuerpo",
        [
            "assert (validar(2), True)[1]",
            "assert [validar(2), 'ok'][1] == 'ok'",
            "assert (validar(2), True)[1:]",
            "assert [*[validar(2)]]",
            "assert bool([validar(2)])",
            "assert len([validar(2)]) == 1",
            "assert any([True, validar(2)])",
            "assert sorted([validar(2)])",
        ],
    )
    def test_assert_con_valor_efectivo_constante_es_partial(
        self, project: Path, cuerpo: str
    ) -> None:
        """Un assert cuyo valor efectivo es constante no acredita la RN."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import pytest\n\nfrom app import validar\n\n\n"
            "def test_algo():\n" + textwrap.indent(cuerpo, "    ") + "\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_raises_con_raise_manual_es_partial(self, project: Path) -> None:
        """Un raise manual de la excepcion esperada tautologiza el bloque."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import pytest\n\nfrom app import validar\n\n\n"
            "def test_algo():\n"
            "    with pytest.raises(ValueError):\n"
            "        validar(2)\n"
            "        raise ValueError('x')\n",
        )
        assert _estado(project) == "PARTIAL"


# ─── DP10-v2 fix v5: verdad invariante y alias de modulo ─────────────────────


class TestVerdadInvariante:
    """Un assert cuya verdad es invariante no acredita la RN."""

    @pytest.mark.parametrize(
        "cuerpo",
        [
            "assert isinstance(validar(2), object)",
            "assert isinstance(validar(2), (int, object))",
            "assert repr(validar(2))",
            "assert bool(repr(validar(2)))",
            "assert 'x' + str(validar(2))",
            "assert str(validar(2)) + 'x'",
            "assert f'x{validar(2)}'",
            "assert [validar(2)] == [validar(2)]",
            "assert (validar(2),) == (validar(2),)",
            "assert {'k': validar(2)} == {'k': validar(2)}",
            "assert validar(2) == validar(2)",
        ],
    )
    def test_assert_con_verdad_invariante_es_partial(
        self, project: Path, cuerpo: str
    ) -> None:
        """La verdad del assert no depende del valor real de la llamada."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_algo():\n" + textwrap.indent(cuerpo, "    ") + "\n",
        )
        assert _estado(project) == "PARTIAL"

    @pytest.mark.parametrize(
        "cuerpo",
        [
            "assert isinstance(validar(2), (int, str))",
            "assert repr(validar(2)) == '4'",
            "assert '4' in str(validar(2))",
            "assert validar(2) == validar(3)",
            "assert [validar(2)] == [validar(3)]",
            "assert [validar(2)] == [4]",
        ],
    )
    def test_assert_que_no_es_invariante_es_full(
        self, project: Path, cuerpo: str
    ) -> None:
        """La verdad depende del valor real: el assert si acredita."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_algo():\n" + textwrap.indent(cuerpo, "    ") + "\n",
        )
        assert _estado(project) == "FULL"


class TestAliasDeModulo:
    """'import app as x' resuelve al modulo declarado."""

    def test_import_de_modulo_con_alias_es_full(self, project: Path) -> None:
        """El alias del modulo se resuelve: el atributo si es la unidad."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app as x\n\n\n"
            "def test_algo():\n"
            "    assert x.validar(2) == 4\n",
        )
        assert _estado(project) == "FULL"

    def test_alias_de_modulo_shadowed_no_es_full(self, project: Path) -> None:
        """Un local que tapa al alias del modulo no acredita la RN."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app as x\n\n\n"
            "def test_algo():\n"
            "    x = object()\n"
            "    assert x.validar(2) == 4\n",
        )
        assert _estado(project) == "PARTIAL"


# ─── DP10-v2 fix v6: identidad semantica de llamadas ────────────────────────


class TestIdentidadDeLlamada:
    """Dos llamadas con la misma identidad tienen verdad constante."""

    @pytest.mark.parametrize(
        "cuerpo",
        [
            "a = validar(2)\nb = validar(2)\nassert a == b",
            "resultado = validar(2)\nassert resultado == validar(2)",
            "assert validar(2) == validar(2 + 0)",
            "assert validar(2) == validar(4 // 2)",
            "assert validar(2) in [validar(2)]",
            "assert validar(2) in (validar(2),)",
            "assert validar(2) in [validar(2), 1, 2]",
            "assert validar(2) in {validar(2): 1}",
        ],
    )
    def test_assert_con_identidad_de_llamada_es_partial(
        self, project: Path, cuerpo: str
    ) -> None:
        """La verdad no depende del valor: el assert no acredita la RN."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_algo():\n" + textwrap.indent(cuerpo, "    ") + "\n",
        )
        assert _estado(project) == "PARTIAL"

    @pytest.mark.parametrize(
        "cuerpo",
        [
            "a = validar(2)\nb = validar(3)\nassert a == b",
            "assert validar(2) == validar(3)",
            "assert validar(2) in [validar(3)]",
            "assert validar(2) in [4, 6]",
            "resultado = validar(2)\nesperado = otra_funcion(2)\nassert resultado == esperado",
        ],
    )
    def test_assert_que_depende_del_valor_es_full(
        self, project: Path, cuerpo: str
    ) -> None:
        """La verdad depende del valor real: el assert si acredita."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_algo():\n" + textwrap.indent(cuerpo, "    ") + "\n",
        )
        assert _estado(project) == "FULL"


class TestShadowingDeAliasAModulo:
    """Una definicion a nivel de modulo tapa al alias del modulo importado."""

    def test_alias_shadowed_a_nivel_de_modulo_no_es_full(self, project: Path) -> None:
        """'def x()' a nivel de modulo tapa a 'import app as x'."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app as x\n\n\n"
            "def x():\n"
            "    return None\n\n\n"
            "def test_algo():\n"
            "    assert x.validar(2) == 4\n",
        )
        assert _estado(project) == "PARTIAL"


# ─── DP10-v2 fix v7: comparaciones encadenadas y canonizacion del callee ───


class TestCadenaDeComparaciones:
    """'a == b == c' se evalua como '(a == b) and (b == c)'."""

    @pytest.mark.parametrize(
        "cuerpo",
        [
            "assert validar(2) == validar(2) == validar(2)",
            "assert validar(2) == 4 == 5",
        ],
    )
    def test_cadena_invariante_es_partial(self, project: Path, cuerpo: str) -> None:
        """Cadena cuya verdad no depende del valor: la RN queda PARTIAL."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_algo():\n" + textwrap.indent(cuerpo, "    ") + "\n",
        )
        assert _estado(project) == "PARTIAL"

    @pytest.mark.parametrize(
        "cuerpo",
        [
            "assert validar(2) == validar(2) == 4",
            "assert 0 <= validar(2) <= 10",
        ],
    )
    def test_cadena_discriminante_es_full(self, project: Path, cuerpo: str) -> None:
        """Cadena cuya verdad depende del valor: la RN queda FULL."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_algo():\n" + textwrap.indent(cuerpo, "    ") + "\n",
        )
        assert _estado(project) == "FULL"

    def test_cadena_de_tres_llamadas_es_full(self, project: Path) -> None:
        """La segunda comparacion de la cadena depende del valor retornado."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "from app import validar\n\n\n"
            "def test_algo():\n"
            "    assert validar(2) == validar(2) == validar(3)\n",
        )
        assert _estado(project) == "FULL"


class TestCanonizacionDelCallee:
    """El callee se canoniza con los imports resueltos del archivo de prueba."""


class TestImportDeSubmodulo:
    """'import app.core' liga 'app' a la raiz del paquete, no a 'app.core'."""

    @pytest.mark.parametrize(
        "imports, cuerpo",
        [
            (
                "import app.core\nfrom app.core import validar",
                "assert app.core.validar(2) == validar(2)",
            ),
            (
                "import app.core\nimport app.core as c",
                "assert app.core.validar(2) == c.validar(2)",
            ),
            (
                "import app.sub\nfrom app.sub import validar",
                "assert app.sub.validar(2) == validar(2)",
            ),
        ],
    )
    def test_misma_funcion_por_ruta_punteada_es_partial(
        self, project: Path, imports: str, cuerpo: str
    ) -> None:
        """La ruta punteada y el simbolo importado son la misma funcion."""
        _proyecto_con_paquete(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            imports + "\n\n\ndef test_algo():\n    " + cuerpo + "\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_control_valor_real_es_full(self, project: Path) -> None:
        """'app.core.validar(2) == 4' depende del valor: la RN queda FULL."""
        _proyecto_con_paquete(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app.core\n\n\n"
            "def test_algo():\n"
            "    assert app.core.validar(2) == 4\n",
        )
        assert _estado(project) == "FULL"

    def test_control_modulos_distintos_es_full(self, project: Path) -> None:
        """'app.core.validar' y 'app.otro.validar' son funciones distintas."""
        _proyecto_con_paquete(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app.core\n"
            "import app.otro\n\n\n"
            "def test_algo():\n"
            "    assert app.core.validar(2) == app.otro.validar(2)\n",
        )
        assert _estado(project) == "FULL"

    def test_misma_funcion_por_import_y_ruta_punteada_es_partial(
        self, project: Path
    ) -> None:
        """'validar' importado y 'app.validar' son la misma funcion."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app\n"
            "from app import validar\n\n\n"
            "def test_algo():\n"
            "    assert validar(2) == app.validar(2)\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_misma_funcion_por_alias_de_modulo_es_partial(self, project: Path) -> None:
        """'import app as a' + 'from app import validar': misma funcion."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app as a\n"
            "from app import validar\n\n\n"
            "def test_algo():\n"
            "    assert validar(2) == a.validar(2)\n",
        )
        assert _estado(project) == "PARTIAL"

    def test_funciones_distintas_siguen_dando_full(self, project: Path) -> None:
        """'app.validar' y 'otro.validar' son funciones distintas: FULL."""
        _proyecto_con_rn(project)
        _write_file(
            project / "src" / "otro.py",
            "def validar(valor):\n    return valor\n",
        )
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app\n"
            "import otro\n\n\n"
            "def test_algo():\n"
            "    assert app.validar(2) == otro.validar(2)\n",
        )
        assert _estado(project) == "FULL"

    def test_definicion_local_que_tapa_al_import_no_se_canoniza(
        self, project: Path
    ) -> None:
        """Una definicion local homonima es otra funcion: no se canoniza."""
        _proyecto_con_rn(project)
        _write_file(
            project / "tests" / "rn" / "test_rn_001.py",
            "import app\n"
            "from app import validar\n\n\n"
            "def test_algo():\n"
            "    def validar(valor):\n"
            "        return valor * 3\n\n"
            "    assert validar(2) == app.validar(2)\n",
        )
        assert _estado(project) == "FULL"

