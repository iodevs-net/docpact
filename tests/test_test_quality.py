"""Tests del verificador de tests de RN y del motor SSOT de evidencia real.

Cubre deteccion de tests placeholder (cuerpo vacio, sin asserts, asserts
triviales) y el motor AST de evidencia real: constantes, auto-comparaciones,
codigo inalcanzable, ramas muertas, skip/xfail, aserciones tragadas y
tautologias de pytest.raises.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import pytest

from docpact.checker.rn_test_checker import (
    _es_assert_trivial,
    analizar_archivo_de_pruebas,
    check_rn_test_quality,
    es_archivo_de_prueba_placeholder,
    es_funcion_de_prueba_trivial,
    tiene_verificacion_real,
)

# ── Helpers ──────────────────────────────────────────────────────────────────


def _nodo(source: str, name: str = "test_algo") -> tuple[ast.AST, ast.ClassDef | None]:
    """Localiza la funcion de prueba (y su clase contenedora) en el source."""
    tree = ast.parse(textwrap.dedent(source))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for sub in node.body:
                if (
                    isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and sub.name == name
                ):
                    return sub, node
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == name
        ):
            return node, None
    raise AssertionError(f"no se encontro la funcion {name}")


def _como_funcion(codigo: str, nombre: str = "test_algo") -> str:
    """Envuelve un fragmento de sentencias dentro de una funcion de prueba."""
    if "def test_" in codigo or "class Test" in codigo:
        return codigo
    return f"def {nombre}():\n" + textwrap.indent(codigo, "    ")


def _evidencia(source: str, name: str = "test_algo") -> bool:
    """True si la funcion de prueba verifica algo real."""
    nodo, clase = _nodo(_como_funcion(source, name), name)
    assert isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef))
    return tiene_verificacion_real(nodo, clase)


def _crear_test_file(tmp_path: Path, name: str, content: str) -> Path:
    test_dir = tmp_path / "tests" / "rn"
    test_dir.mkdir(parents=True, exist_ok=True)
    test_file = test_dir / name
    test_file.write_text(content)
    return test_file


# ── Tests de la funcion pura _es_assert_trivial ─────────────────────────────


def test_es_assert_trivial_detecta_true():
    """assert True es trivial."""
    node = ast.parse("assert True").body[0]
    assert _es_assert_trivial(node) is True


def test_es_assert_trivial_detecta_constante_numerica():
    """assert 1 es trivial."""
    node = ast.parse("assert 1").body[0]
    assert _es_assert_trivial(node) is True


def test_es_assert_trivial_detecta_string():
    """assert 'x' es trivial."""
    node = ast.parse("assert 'x'").body[0]
    assert _es_assert_trivial(node) is True


def test_es_assert_trivial_detecta_none():
    """assert None NO es trivial — siempre falla (None es falsy)."""
    node = ast.parse("assert None").body[0]
    assert _es_assert_trivial(node) is False


def test_es_assert_trivial_no_detecta_comparacion():
    """assert x == y NO es trivial."""
    node = ast.parse("assert x == y").body[0]
    assert _es_assert_trivial(node) is False


def test_es_assert_trivial_no_detecta_llamada():
    """assert fn(x) NO es trivial."""
    node = ast.parse("assert fn(x)").body[0]
    assert _es_assert_trivial(node) is False


def test_es_assert_trivial_detecta_lista_literal():
    """assert [1] es trivial: solo hay constantes."""
    node = ast.parse("assert [1]").body[0]
    assert _es_assert_trivial(node) is True


@pytest.mark.parametrize(
    "codigo",
    [
        "assert 1 + 1 == 2",
        "assert 2 == 2",
        'assert "a" != "b"',
        'assert len("abc") == 3',
        "assert not False",
        "assert x == x",
        "assert x is x",
        "assert x <= x",
        "assert x >= x",
        "assert fn() or True",
        "assert True or fn()",
        "assert fn() or (1 + 1 == 2)",
    ],
)
def test_es_assert_trivial_detecta_expresiones_tautologicas(codigo: str):
    """Expresiones constantes, auto-comparaciones y 'or True' son triviales."""
    node = ast.parse(codigo).body[0]
    assert _es_assert_trivial(node) is True


def test_es_assert_trivial_con_constantes_locales():
    """a = 1; b = 1; assert a == b es trivial."""
    tree = ast.parse("a = 1\nb = 1\nassert a == b")
    assert _es_assert_trivial(tree.body[2], frozenset({"a", "b"})) is True


# ── Tests de check_rn_test_quality ──────────────────────────────────────────


def test_quality_detecta_cuerpo_vacio(tmp_path):
    """Test con cuerpo vacio (solo pass) es detectado como placebo."""
    _crear_test_file(tmp_path, "test_rn_X.py", '''
def test_algo():
    pass
''')
    errores = check_rn_test_quality(tmp_path)
    assert any("placeholder" in e.mensaje.lower() for e in errores)


def test_quality_detecta_sin_asserts(tmp_path):
    """Test sin asserts (solo setup) es detectado como placebo."""
    _crear_test_file(tmp_path, "test_rn_Y.py", '''
def test_algo():
    x = 1
    y = 2
''')
    errores = check_rn_test_quality(tmp_path)
    assert any("sin asserts" in e.mensaje.lower() for e in errores)


def test_quality_detecta_assert_trivial(tmp_path):
    """Test con solo assert True es detectado como placebo."""
    _crear_test_file(tmp_path, "test_rn_Z.py", '''
def test_algo():
    assert True
''')
    errores = check_rn_test_quality(tmp_path)
    assert any("triviales" in e.mensaje.lower() for e in errores)


def test_quality_pasa_test_real(tmp_path):
    """Test con assert significativo NO es flaggeado como placebo."""
    _crear_test_file(tmp_path, "test_rn_W.py", '''
def test_algo():
    x = calcular()
    assert x == 42
''')
    errores = check_rn_test_quality(tmp_path)
    assert errores == []


def test_quality_no_detecta_ignora_funciones_no_test(tmp_path):
    """Funciones que no empiezan con test_ son ignoradas."""
    _crear_test_file(tmp_path, "test_rn_V.py", '''
def helper():
    pass

def test_algo():
    assert True
''')
    errores = check_rn_test_quality(tmp_path)
    # El helper no cuenta, pero el test_algo con assert True si
    assert any("triviales" in e.mensaje.lower() for e in errores)


def test_quality_sin_tests_dir(tmp_path):
    """Si tests/rn/ no existe, retorna lista vacia (no falla)."""
    errores = check_rn_test_quality(tmp_path)
    assert errores == []


def test_quality_detecta_assert_constante_aritmetico(tmp_path):
    """assert 1 + 1 == 2 es un placebo: no verifica nada."""
    _crear_test_file(tmp_path, "test_rn_A1.py", '''
def test_algo():
    assert 1 + 1 == 2
''')
    errores = check_rn_test_quality(tmp_path)
    assert any("triviales" in e.mensaje.lower() for e in errores)


# ── Motor SSOT: evidencia real ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "codigo",
    [
        "assert 1 + 1 == 2",
        "assert 2 == 2",
        'assert "a" != "b"',
        'assert len("abc") == 3',
        "x = 1\ny = 1\nassert x == y",
        "res = 1 + 1\nassert res == 2",
        "assert x == x",
        "assert x is x",
        "assert validar(x) or True",
        "assert True or validar(x)",
        "assert True",
        "assert 1",
        'assert "x"',
        "assert [1]",
    ],
)
def test_sin_evidencia_por_asercion_trivial(codigo: str):
    """Las aserciones constantes o tautologicas no acreditan una RN."""
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        "assert validar(x)",
        "assert validar(x) == 2",
        "assert validar(x) is not None",
        "resultado = validar(x)\nassert resultado == 2",
    ],
)
def test_con_evidencia_por_asercion_real(codigo: str):
    """Una llamada real dentro del assert si acredita."""
    assert _evidencia(codigo) is True


@pytest.mark.parametrize(
    "codigo",
    [
        "return\nassert validar(1) == 2",
        "raise ValueError('x')\nassert validar(1) == 2",
        "if True:\n    return\nassert validar(1) == 2",
        "if False:\n    assert validar(1) == 2",
        "for _ in []:\n    assert validar(1) == 2",
        "import pytest\npytest.skip('x')\nassert validar(1) == 2",
        "def inner():\n    assert validar(1) == 2",
    ],
)
def test_sin_evidencia_por_codigo_inalcanzable(codigo: str):
    """Codigo muerto o rama estatica muerta no acreditan una RN."""
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        "import pytest\n@pytest.mark.skip\ndef test_algo():\n    assert validar(1) == 2",
        "import pytest\n@pytest.mark.xfail\ndef test_algo():\n    assert validar(1) == 2",
        "import pytest\n@pytest.mark.skipif(True, reason='x')\ndef test_algo():\n    assert validar(1) == 2",
    ],
)
def test_sin_evidencia_por_skip_o_xfail(codigo: str):
    """Un test omitido por skip/xfail no acredita una RN."""
    assert _evidencia(codigo) is False


def test_skipif_no_determinable_no_omite():
    """skipif con condicion indeterminable NO omite la prueba."""
    codigo = """
    import pytest
    @pytest.mark.skipif(SALIDA == 'si', reason='x')
    def test_algo():
        assert validar(1) == 2
    """
    assert _evidencia(codigo) is True


def test_clase_con_skip_omite_la_prueba():
    """Una clase marcada con skip omite todos sus metodos de prueba."""
    codigo = """
    import pytest
    @pytest.mark.skip
    class TestAlgo:
        def test_algo(self):
            assert validar(1) == 2
    """
    assert _evidencia(codigo) is False


def test_definicion_anidada_no_invocada_no_acredita():
    """Un def anidado que nunca se llama no acredita."""
    codigo = """
    def test_algo():
        def inner():
            assert validar(1) == 2
    """
    assert _evidencia(codigo) is False


def test_definicion_anidada_invocada_si_acredita():
    """Un def anidado que SI se llama aporta su evidencia."""
    codigo = """
    def test_algo():
        def inner():
            assert validar(1) == 2
        inner()
    """
    assert _evidencia(codigo) is True


@pytest.mark.parametrize(
    "codigo",
    [
        "try:\n    assert validar(1) == 2\nexcept Exception:\n    pass",
        "try:\n    assert validar(1) == 2\nexcept AssertionError:\n    pass",
        "try:\n    assert validar(1) == 2\nexcept:\n    pass",
    ],
)
def test_asercion_tragada_no_acredita(codigo: str):
    """Una asercion tragada por un except no acredita una RN."""
    assert _evidencia(codigo) is False


def test_asercion_relanzada_si_acredita():
    """Un except que relanza no traga la asercion."""
    codigo = """
    try:
        assert validar(1) == 2
    except Exception:
        raise
    """
    assert _evidencia(codigo) is True


@pytest.mark.parametrize(
    "codigo",
    [
        "import pytest\nwith pytest.raises(ValueError):\n    pass",
        "import pytest\nwith pytest.raises(ValueError):\n    raise ValueError('x')",
    ],
)
def test_pytest_raises_tautologico_no_acredita(codigo: str):
    """Un bloque raises vacio o con raise directo es tautologico."""
    assert _evidencia(codigo) is False


def test_pytest_raises_con_llamada_real_acredita():
    """Un bloque raises que invoca codigo real si acredita."""
    codigo = """
    import pytest
    with pytest.raises(ValueError):
        validar(-1)
    """
    assert _evidencia(codigo) is True


def test_pytest_raises_forma_funcional_con_callable_acredita():
    """La forma funcional con un callable real acredita."""
    codigo = """
    import pytest
    pytest.raises(ValueError, validar, -1)
    """
    assert _evidencia(codigo) is True


def test_pytest_raises_forma_funcional_con_lambda_no_acredita():
    """La forma funcional con un lambda trivial no acredita."""
    codigo = """
    import pytest
    pytest.raises(ValueError, lambda: 1)
    """
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        "self.assertTrue(True)",
        "self.assertEqual(1 + 1, 2)",
        "self.assertEqual(x, x)",
        "a = 1\nself.assertEqual(a, 1)",
    ],
)
def test_unittest_assert_trivial_no_acredita(codigo: str):
    """Los self.assert* tautologicos no acreditan una RN."""
    fuente = "class TestAlgo:\n    def test_algo(self):\n" + textwrap.indent(
        codigo, "        "
    )
    assert _evidencia(fuente) is False


def test_unittest_assert_real_acredita():
    """Un self.assert* sobre una llamada real si acredita."""
    codigo = """
    class TestAlgo:
        def test_algo(self):
            self.assertEqual(validar(1), 2)
    """
    assert _evidencia(codigo) is True


# ── Helpers publicos ────────────────────────────────────────────────────────


def test_es_funcion_de_prueba_trivial_detecta_placebo():
    """Una funcion sin verificacion real es trivial."""
    assert es_funcion_de_prueba_trivial("def test_foo():\n    assert True", "test_foo")
    assert es_funcion_de_prueba_trivial("def test_foo():\n    pass", "test_foo")
    assert es_funcion_de_prueba_trivial("def test_foo():\n    assert 1", "test_foo")


def test_es_funcion_de_prueba_trivial_detecta_real():
    """Una funcion con verificacion real no es trivial."""
    fuente = "def test_foo():\n    assert validar(1) == 2"
    assert es_funcion_de_prueba_trivial(fuente, "test_foo") is False


def test_es_archivo_de_prueba_placeholder(tmp_path):
    """Un archivo sin pruebas reales es placeholder."""
    path = tmp_path / "test_rn_001.py"
    path.write_text("def test_algo():\n    assert True\n", encoding="utf-8")
    assert es_archivo_de_prueba_placeholder(path) is True


def test_es_archivo_de_prueba_no_placeholder(tmp_path):
    """Un archivo con una prueba real no es placeholder."""
    path = tmp_path / "test_rn_002.py"
    path.write_text("def test_algo():\n    assert validar(1) == 2\n", encoding="utf-8")
    assert es_archivo_de_prueba_placeholder(path) is False


def test_analizar_archivo_de_pruebas_reporta_simbolos_y_rns():
    """El analisis expone simbolos llamados, imports y referencias a RNs."""
    fuente = textwrap.dedent(
        """
        from app import validar

        def test_algo():
            # RN-001
            assert validar(1) == 2
        """
    )
    analisis = analizar_archivo_de_pruebas(fuente)
    assert len(analisis) == 1
    prueba = analisis[0]
    assert prueba.nombre == "test_algo"
    assert prueba.tiene_evidencia_real is True
    assert "validar" in prueba.simbolos_llamados
    assert ("validar", "app") in prueba.importaciones
    assert "RN-001" in prueba.rn_refs

# ── Contrapruebas DP10-v2 fix v3: subscript constante y raise tautologico ───


@pytest.mark.parametrize(
    "codigo",
    [
        "assert (validar(2), True)[1]",
        "assert (validar(2), 'ok')[1] == 'ok'",
        "assert [validar(2), 'ok'][1] == 'ok'",
        "assert {'a': True, 'b': validar(2)}['a']",
    ],
)
def test_subscript_que_selecciona_constante_no_acredita(codigo: str):
    """Un subscript que elige una constante nunca puede fallar: no acredita."""
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        "assert (validar(2), 'ok')[0] == 2",
        "assert [validar(2), 'ok'][0] == 2",
        "assert {'a': validar(2)}['a'] == 2",
    ],
)
def test_subscript_que_selecciona_una_llamada_si_acredita(codigo: str):
    """Si el elemento elegido depende de una llamada real, si acredita."""
    assert _evidencia(codigo) is True


@pytest.mark.parametrize(
    "codigo",
    [
        "assert (validar(2), True)[1:]",
        "assert [*[validar(2)]]",
        "assert bool([validar(2)])",
        "assert len([validar(2)]) == 1",
        "assert any([True, validar(2)])",
        "assert sorted([validar(2)])",
        "assert list([validar(2)])",
        "assert tuple([validar(2)])",
        "assert set([validar(2)])",
    ],
)
def test_assert_sobre_contenedor_no_acredita(codigo: str):
    """La verdad del assert no depende del resultado de la llamada."""
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        "assert all([validar(2)])",
        "assert validar(2) == 4",
        "assert validar(2) is not None",
        "assert str(validar(2)) == '4'",
    ],
)
def test_assert_que_si_depende_del_resultado_acredita(codigo: str):
    """Si la verdad depende del valor real de la llamada, si acredita."""
    assert _evidencia(codigo) is True


@pytest.mark.parametrize(
    "codigo",
    [
        "import pytest\nwith pytest.raises(ValueError):\n    validar(2)\n    raise ValueError('x')",
        "import pytest\nwith pytest.raises(ValueError):\n    validar(2)\n    raise ValueError",
        "import pytest\nwith pytest.raises(ValueError):\n    validar(2)\n    raise ValueError('x') from None",
    ],
)
def test_raise_manual_dentro_de_raises_no_acredita(codigo: str):
    """Un raise manual de la excepcion esperada tautologiza el bloque."""
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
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
def test_assert_con_verdad_invariante_no_acredita(codigo: str):
    """La verdad del assert es invariante: no depende del resultado."""
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        "assert isinstance(validar(2), (int, str))",
        "assert repr(validar(2)) == '4'",
        "assert '4' in str(validar(2))",
        "assert validar(2) == validar(3)",
        "assert [validar(2)] == [validar(3)]",
        "assert [validar(2)] == [4]",
    ],
)
def test_assert_que_no_es_invariante_si_acredita(codigo: str):
    """La verdad depende del valor real de la llamada: el assert si acredita."""
    assert _evidencia(codigo) is True


@pytest.mark.parametrize(
    "codigo",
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
def test_assert_con_identidad_de_llamada_no_acredita(codigo: str):
    """La verdad depende solo de la identidad de la llamada: no acredita."""
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        "a = validar(2)\nb = validar(3)\nassert a == b",
        "assert validar(2) == validar(3)",
        "assert validar(2) in [validar(3)]",
        "assert validar(2) in [4, 6]",
        "resultado = validar(2)\nesperado = otra_funcion(2)\nassert resultado == esperado",
    ],
)
def test_assert_que_depende_del_valor_si_acredita(codigo: str):
    """La verdad depende del valor real de la llamada: el assert si acredita."""
    assert _evidencia(codigo) is True


@pytest.mark.parametrize(
    "codigo",
    [
        "if condicion:\n    a = validar(2)\nassert a == validar(2)",
        "for item in items:\n    a = validar(2)\nassert a == validar(2)",
    ],
)
def test_valor_ambiguo_por_rama_o_loop_no_acredita(codigo: str):
    """Un valor reasignado en una rama o loop es ambiguo: no acredita."""
    assert _evidencia(codigo) is False


# ─── DP10-v2 fix v7: comparaciones encadenadas y canonizacion del callee ───


def _evidencia_de_modulo(source: str) -> bool:
    """Evidencia real de un archivo de prueba, con sus imports canonizados."""
    analisis = analizar_archivo_de_pruebas(source)
    return any(caso.tiene_evidencia_real for caso in analisis)


@pytest.mark.parametrize(
    "codigo",
    [
        "assert validar(2) == validar(2) == validar(2)",
        "assert validar(2) == 4 == 5",
    ],
)
def test_cadena_de_comparaciones_invariante_no_acredita(codigo: str):
    """'a == b == c' es '(a == b) and (b == c)': si la cadena entera es
    invariante, el assert no acredita nada."""
    assert _evidencia(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        "assert validar(2) == validar(2) == 4",
        "assert 0 <= validar(2) <= 10",
    ],
)
def test_cadena_de_comparaciones_discriminante_si_acredita(codigo: str):
    """La verdad de la cadena depende del valor real de la llamada."""
    assert _evidencia(codigo) is True


def test_cadena_de_tres_llamadas_depende_del_valor_si_acredita():
    """La segunda comparacion de la cadena depende del valor retornado."""
    assert _evidencia("assert validar(2) == validar(2) == validar(3)") is True


def test_misma_funcion_por_import_y_ruta_punteada_no_acredita():
    """'validar' importado y 'app.validar' son la MISMA funcion."""
    assert (
        _evidencia_de_modulo(
            "import app\n"
            "from app import validar\n"
            "\n"
            "def test_algo():\n"
            "    assert validar(2) == app.validar(2)\n"
        )
        is False
    )


def test_misma_funcion_por_alias_de_modulo_no_acredita():
    """'import app as a' + 'from app import validar': misma funcion."""
    assert (
        _evidencia_de_modulo(
            "import app as a\n"
            "from app import validar\n"
            "\n"
            "def test_algo():\n"
            "    assert validar(2) == a.validar(2)\n"
        )
        is False
    )


def test_funciones_distintas_si_acreditan():
    """'app.validar' y 'otro.validar' son funciones distintas."""
    assert (
        _evidencia_de_modulo(
            "import app\n"
            "import otro\n"
            "\n"
            "def test_algo():\n"
            "    assert app.validar(2) == otro.validar(2)\n"
        )
        is True
    )


def test_definicion_local_que_tapa_al_import_no_se_canoniza():
    """Una definicion local homonima es otra funcion: no se canoniza."""
    assert (
        _evidencia_de_modulo(
            "import app\n"
            "from app import validar\n"
            "\n"
            "def test_algo():\n"
            "    def validar(valor):\n"
            "        return valor * 3\n"
            "\n"
            "    assert validar(2) == app.validar(2)\n"
        )
        is True
    )


# ─── DP10-v2 fix v8: 'import app.core' liga la raiz del paquete ───


@pytest.mark.parametrize(
    "codigo",
    [
        (
            "import app.core\n"
            "from app.core import validar\n"
            "\n"
            "def test_algo():\n"
            "    assert app.core.validar(2) == validar(2)\n"
        ),
        (
            "import app.core\n"
            "import app.core as c\n"
            "\n"
            "def test_algo():\n"
            "    assert app.core.validar(2) == c.validar(2)\n"
        ),
        (
            "import app.sub\n"
            "from app.sub import validar\n"
            "\n"
            "def test_algo():\n"
            "    assert app.sub.validar(2) == validar(2)\n"
        ),
    ],
)
def test_submodulo_importado_y_ruta_punteada_no_acreditan(codigo: str):
    """'import app.core' liga 'app' a la raiz: la ruta punteada es la MISMA
    funcion que el simbolo importado, asi que la igualdad no acredita."""
    assert _evidencia_de_modulo(codigo) is False


@pytest.mark.parametrize(
    "codigo",
    [
        (
            "import app.core\n"
            "\n"
            "def test_algo():\n"
            "    assert app.core.validar(2) == 4\n"
        ),
        (
            "import app.core\n"
            "import app.otro\n"
            "\n"
            "def test_algo():\n"
            "    assert app.core.validar(2) == app.otro.validar(2)\n"
        ),
    ],
)
def test_submodulo_importado_si_acredita(codigo: str):
    """El submodulo se canoniza sin duplicar el sufijo: la evidencia es real."""
    assert _evidencia_de_modulo(codigo) is True

