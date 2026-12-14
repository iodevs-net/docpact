"""Verificador de tests de RN (reglas de negocio).

Para cada RN-XXX declarada en un CONTRATO, debe existir un archivo
tests/rn/test_rn_XXX.py Y debe pasar.

SRP: El CONTRATO documenta la RN, el test verifica, docpact conecta ambos.

Este modulo es ademas el motor SSOT de evidencia real: decide si una funcion
de prueba verifica algo o es un placebo. rn_traceability.py y doctor.py
consumen estas helpers para no duplicar (y divergir) la heuristica.
"""

from __future__ import annotations

import ast
import builtins
import operator
import re
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from docpact.checker.rn_eval import (
    Ambiguo,
    Opa,
    Valor,
    assert_depende_del_resultado,
    evaluar_expresion,
    identidad_de,
)
from docpact.models.contrato import ErrorParser


def _normalizar_rn_id(rn_id: str, prefijo: str = "RN-") -> str | None:
    rn_id = rn_id.strip()
    if rn_id.startswith(prefijo):
        return rn_id[len(prefijo) :]
    return None


def check_rn_tests(
    rn_ids: list[str],
    proyecto_root: Path | None,
    nombre_funcion: str = "",
    prefijo: str = "RN-",
) -> list[ErrorParser]:
    """Verifica que exista tests/rn/test_rn_{XXX}.py para cada RN."""
    errores: list[ErrorParser] = []
    if not rn_ids or proyecto_root is None:
        return errores

    test_dir = proyecto_root / "tests" / "rn"
    if not test_dir.is_dir():
        return errores

    for rn_id in rn_ids:
        numero = _normalizar_rn_id(rn_id, prefijo)
        if numero is None:
            continue
        test_file = test_dir / f"test_rn_{numero}.py"
        if not test_file.exists():
            errores.append(
                ErrorParser(
                    "rn_tests",
                    f"'{nombre_funcion}': RN '{rn_id}' declarada en CONTRATO "
                    f"pero no existe test en {test_file}",
                    sugerencia=f"Crea {test_file} con Hypothesis PBT "
                    f"y escribe # {rn_id} en el docstring del test.",
                )
            )
    return errores


def check_rn_tests_pasan(
    rn_ids: list[str],
    proyecto_root: Path | None,
    nombre_funcion: str = "",
    prefijo: str = "RN-",
) -> list[ErrorParser]:
    """Ejecuta pytest para cada test RN y reporta fallos."""
    errores: list[ErrorParser] = []
    if not rn_ids or proyecto_root is None:
        return errores

    test_dir = proyecto_root / "tests" / "rn"
    if not test_dir.is_dir():
        return errores

    for rn_id in rn_ids:
        numero = _normalizar_rn_id(rn_id, prefijo)
        if numero is None:
            continue
        test_file = test_dir / f"test_rn_{numero}.py"
        if not test_file.exists():
            continue

        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    str(test_file),
                    "-q",
                    "--tb=line",
                    "--no-header",
                    "--reuse-db",
                ],
                capture_output=True,
                text=True,
                timeout=120,
                cwd=str(proyecto_root),
                check=False,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError):
            continue

        if result.returncode != 0:
            output = result.stdout + result.stderr
            # Errores de entorno (no del test): skip
            if any(
                x in output
                for x in ("No tests collected", "Traceback", "ModuleNotFoundError")
            ):
                continue
            fallo = ""
            for line in output.splitlines():
                if "FAILED" in line or "AssertionError" in line:
                    fallo = line.strip()[:120]
                    break
            if not fallo:
                lines = result.stdout.strip().splitlines()
                fallo = lines[-1] if lines else "fallo desconocido"
            errores.append(
                ErrorParser(
                    "rn_tests",
                    f"'{nombre_funcion}': RN '{rn_id}' — test FALLÓ: {fallo[:200]}",
                    sugerencia=f"Corrige la regla o el test en {test_file}",
                )
            )
    return errores


# ── Motor SSOT de evidencia real en pruebas ────────────────────────────────
#
# Este modulo es la UNICA fuente de verdad sobre si una funcion de prueba
# verifica algo real o es un placebo. rn_traceability.py y doctor.py consumen
# estas helpers: duplicar la heuristica en dos lugares es la forma segura de
# divergir y volver a producir falsos positivos.


class _ValorDesconocido:
    """Marca un valor constante cuyo valor exacto se desconoce."""


_DESCONOCIDO = _ValorDesconocido()

# Builtins puros: su resultado depende solo de sus argumentos.
_PURE_BUILTINS: frozenset[str] = frozenset({
    "abs", "all", "any", "bool", "bytes", "chr", "dict", "float", "frozenset",
    "int", "isinstance", "len", "list", "max", "min", "ord", "repr", "round",
    "set", "sorted", "str", "sum", "tuple", "type",
})

_OPERADORES_BINARIOS: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_OPERADORES_COMPARACION: dict[type, Callable[[Any, Any], Any]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}

# Referencias a RNs dentro de un archivo (comentarios, docstrings, codigo).
_RN_REFERENCE_PATTERN = re.compile(r"RN-[\w-]+")

# Extensiones que delatan una referencia a un archivo del proyecto.
_EXTENSIONES_ARCHIVO = (".py", ".html", ".json", ".md", ".txt", ".csv", ".yaml", ".yml")


@dataclass(frozen=True)
class AnalisisPrueba:
    """Analisis de una funcion de prueba: evidencia real y vinculo con lo declarado."""

    nombre: str
    lineno: int
    clase: str
    tiene_evidencia_real: bool
    es_trivial: bool
    omitida: bool
    motivo: str
    rn_refs: frozenset[str] = frozenset()
    simbolos_llamados: frozenset[str] = frozenset()
    cadenas_llamadas: frozenset[str] = frozenset()
    importaciones: tuple[tuple[str, str], ...] = ()
    referencias_archivo: frozenset[str] = frozenset()
    atributos_usados: frozenset[str] = frozenset()
    nombres_locales: frozenset[str] = frozenset()
    alias_originales: Mapping[str, str] = field(default_factory=dict)
    alias_modulos: Mapping[str, str] = field(default_factory=dict)
    nombres_modulo: frozenset[str] = frozenset()


# ── Utilidades AST ──────────────────────────────────────────────────────────


def _nombre_de_llamada(node: ast.Call) -> str:
    """Nombre de la funcion llamada (Attribute.attr o Name.id)."""
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _cadena_de_atributo(node: ast.AST) -> str:
    """Nombre punteado de un atributo o decorador ('pytest.mark.skip')."""
    partes: list[str] = []
    actual = node
    while isinstance(actual, ast.Attribute):
        partes.append(actual.attr)
        actual = actual.value
    if isinstance(actual, ast.Name):
        partes.append(actual.id)
        return ".".join(reversed(partes))
    return ""


def _cadena_de_llamada(node: ast.Call) -> str:
    """Cadena punteada de la llamada ('soporte.services.audit.registrar')."""
    return _cadena_de_atributo(node.func)


def _nombres_objetivo(target: ast.AST) -> list[str]:
    """Nombres asignados por un target de asignacion."""
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        nombres: list[str] = []
        for elemento in target.elts:
            nombres.extend(_nombres_objetivo(elemento))
        return nombres
    return []


def _es_mismo_simbolo(izquierda: ast.AST, derecha: ast.AST) -> bool:
    """True si ambos lados son el mismo simbolo ('x' y 'x')."""
    if isinstance(izquierda, ast.Name) and isinstance(derecha, ast.Name):
        return izquierda.id == derecha.id
    if isinstance(izquierda, ast.Attribute) and isinstance(derecha, ast.Attribute):
        return izquierda.attr == derecha.attr and _es_mismo_simbolo(
            izquierda.value, derecha.value
        )
    return False


# ── Evaluacion de constantes ────────────────────────────────────────────────


def _valor_estatico(
    node: ast.AST,
    const_locals: Collection[str] = frozenset(),
) -> tuple[bool, Any]:
    """Evalua una expresion constante. Devuelve (ok, valor).

    'ok' es False cuando la expresion depende de estado externo. El valor
    puede ser _DESCONOCIDO cuando la expresion es constante pero su valor
    no se conoce (variable local asignada con una constante).
    """
    if isinstance(node, ast.Constant):
        return True, node.value
    if isinstance(node, ast.Name):
        if node.id in const_locals:
            return True, _DESCONOCIDO
        return False, None
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        elementos: list[Any] = []
        for elemento in node.elts:
            ok, valor = _valor_estatico(elemento, const_locals)
            if not ok or valor is _DESCONOCIDO:
                return False, None
            elementos.append(valor)
        if isinstance(node, ast.List):
            return True, list(elementos)
        if isinstance(node, ast.Tuple):
            return True, tuple(elementos)
        try:
            return True, set(elementos)
        except TypeError:
            return False, None
    if isinstance(node, ast.Dict):
        claves: list[Any] = []
        for clave in node.keys:
            if clave is None:
                return False, None
            ok, valor = _valor_estatico(clave, const_locals)
            if not ok or valor is _DESCONOCIDO:
                return False, None
            claves.append(valor)
        valores: list[Any] = []
        for valor_node in node.values:
            ok, valor = _valor_estatico(valor_node, const_locals)
            if not ok or valor is _DESCONOCIDO:
                return False, None
            valores.append(valor)
        return True, dict(zip(claves, valores))
    if isinstance(node, ast.UnaryOp):
        ok, valor = _valor_estatico(node.operand, const_locals)
        if not ok or valor is _DESCONOCIDO:
            return False, None
        try:
            if isinstance(node.op, ast.Not):
                return True, not bool(valor)
            if isinstance(node.op, ast.USub):
                return True, -valor
            if isinstance(node.op, ast.UAdd):
                return True, +valor
        except TypeError:
            return False, None
        return False, None
    if isinstance(node, ast.BinOp):
        ok_izq, valor_izq = _valor_estatico(node.left, const_locals)
        ok_der, valor_der = _valor_estatico(node.right, const_locals)
        if not (ok_izq and ok_der):
            return False, None
        if valor_izq is _DESCONOCIDO or valor_der is _DESCONOCIDO:
            return False, None
        operacion = _OPERADORES_BINARIOS.get(type(node.op))
        if operacion is None:
            return False, None
        try:
            return True, operacion(valor_izq, valor_der)
        except (TypeError, ValueError, ZeroDivisionError):
            return False, None
    if isinstance(node, ast.BoolOp):
        valores: list[bool] = []
        for valor_node in node.values:
            ok, valor = _valor_estatico(valor_node, const_locals)
            if not ok or valor is _DESCONOCIDO:
                return False, None
            valores.append(bool(valor))
        if isinstance(node.op, ast.And):
            return True, all(valores)
        return True, any(valores)
    if isinstance(node, ast.Compare):
        ok, actual = _valor_estatico(node.left, const_locals)
        if not ok or actual is _DESCONOCIDO:
            return False, None
        for operacion, comparador in zip(node.ops, node.comparators):
            ok_comp, valor_comp = _valor_estatico(comparador, const_locals)
            if not ok_comp or valor_comp is _DESCONOCIDO:
                return False, None
            comparar = _OPERADORES_COMPARACION.get(type(operacion))
            if comparar is None:
                return False, None
            try:
                if not comparar(actual, valor_comp):
                    return True, False
            except TypeError:
                return False, None
            actual = valor_comp
        return True, True
    if isinstance(node, ast.IfExp):
        ok, condicion = _valor_estatico(node.test, const_locals)
        if not ok or condicion is _DESCONOCIDO:
            return False, None
        rama = node.body if bool(condicion) else node.orelse
        return _valor_estatico(rama, const_locals)
    if isinstance(node, ast.Subscript):
        ok_indice, indice = _valor_estatico(node.slice, const_locals)
        if not ok_indice or indice is _DESCONOCIDO:
            return False, None
        # La verdad de un subscript puede estar en el elemento que selecciona:
        # '(validar(2), True)[1]' vale True aunque el contenedor tenga llamadas.
        if isinstance(node.value, (ast.Tuple, ast.List)) and isinstance(indice, int):
            elementos = node.value.elts
            if not isinstance(indice, bool) and -len(elementos) <= indice < len(elementos):
                ok_sel, valor_sel = _valor_estatico(elementos[indice], const_locals)
                if ok_sel and valor_sel is not _DESCONOCIDO:
                    return True, valor_sel
        if isinstance(node.value, ast.Dict):
            for clave, valor_node in zip(node.value.keys, node.value.values):
                if clave is None:
                    continue
                ok_clave, valor_clave = _valor_estatico(clave, const_locals)
                if ok_clave and valor_clave == indice:
                    ok_sel, valor_sel = _valor_estatico(valor_node, const_locals)
                    if ok_sel and valor_sel is not _DESCONOCIDO:
                        return True, valor_sel
        ok_valor, valor = _valor_estatico(node.value, const_locals)
        if not ok_valor:
            return False, None
        if valor is _DESCONOCIDO:
            return True, _DESCONOCIDO
        try:
            return True, valor[indice]
        except (TypeError, KeyError, IndexError):
            return False, None
    if isinstance(node, ast.JoinedStr):
        partes: list[str] = []
        for valor_node in node.values:
            if isinstance(valor_node, ast.FormattedValue):
                ok, valor = _valor_estatico(valor_node.value, const_locals)
                if not ok or valor is _DESCONOCIDO:
                    return False, None
                partes.append(str(valor))
            elif isinstance(valor_node, ast.Constant):
                partes.append(str(valor_node.value))
            else:
                return False, None
        return True, "".join(partes)
    if isinstance(node, ast.FormattedValue):
        return _valor_estatico(node.value, const_locals)
    if isinstance(node, ast.Call):
        func = node.func
        if not (isinstance(func, ast.Name) and func.id in _PURE_BUILTINS):
            return False, None
        argumentos: list[Any] = []
        for argumento in node.args:
            ok, valor = _valor_estatico(argumento, const_locals)
            if not ok or valor is _DESCONOCIDO:
                return False, None
            argumentos.append(valor)
        claves: dict[str, Any] = {}
        for keyword in node.keywords:
            if keyword.arg is None:
                return False, None
            ok, valor = _valor_estatico(keyword.value, const_locals)
            if not ok or valor is _DESCONOCIDO:
                return False, None
            claves[keyword.arg] = valor
        try:
            builtin = getattr(builtins, func.id)
            return True, builtin(*argumentos, **claves)
        except (TypeError, ValueError, KeyError, IndexError, AttributeError):
            return False, None
    return False, None


def _es_expresion_constante(
    node: ast.AST,
    const_locals: Collection[str] = frozenset(),
) -> bool:
    """True si la expresion es constante (no depende de estado externo)."""
    ok, _valor = _valor_estatico(node, const_locals)
    return ok


def _constante_booleana(
    node: ast.AST,
    const_locals: Collection[str] = frozenset(),
) -> bool | None:
    """Truthiness de una expresion. None cuando no se puede determinar."""
    ok, valor = _valor_estatico(node, const_locals)
    if not ok or valor is _DESCONOCIDO:
        return None
    return bool(valor)


def _es_comparacion_reflexiva(node: ast.AST) -> bool:
    """True para comparaciones que nunca pueden fallar ('x == x')."""
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return False
    if not isinstance(node.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE)):
        return False
    comparador = node.comparators[0]
    if isinstance(comparador, ast.Call) or isinstance(node.left, ast.Call):
        return False
    return _es_mismo_simbolo(node.left, comparador)


def _es_comparacion_constante(node: ast.AST, const_locals: Collection[str]) -> bool:
    """True si todos los operandos de la comparacion son constantes."""
    if not isinstance(node, ast.Compare):
        return False
    if not _es_expresion_constante(node.left, const_locals):
        return False
    return all(_es_expresion_constante(c, const_locals) for c in node.comparators)


def _es_operando_trivial(node: ast.AST, const_locals: Collection[str]) -> bool:
    """True si el operando no aporta verificacion real."""
    return _es_expresion_constante(node, const_locals) or _es_comparacion_reflexiva(node)


def _es_assert_trivial(
    node: ast.Assert,
    const_locals: Collection[str] = frozenset(),
) -> bool:
    """True si el assert es un placebo (no prueba nada).

    Compatibilidad historica: 'assert None' y 'assert False' NO son triviales
    (devuelven False) y 'assert x == y' sin constantes locales tampoco.
    Ademas se detectan constantes truthy, expresiones constantes,
    auto-comparaciones y disyunciones con operando constante truthy.
    """
    test = node.test
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if isinstance(test, ast.BoolOp):
        if isinstance(test.op, ast.Or):
            for valor in test.values:
                if _constante_booleana(valor, const_locals) is True:
                    return True
        return all(_es_operando_trivial(valor, const_locals) for valor in test.values)
    if _es_comparacion_reflexiva(test):
        return True
    if isinstance(test, ast.Compare) and _es_comparacion_constante(test, const_locals):
        return True
    return _es_expresion_constante(test, const_locals)


# ── Analisis de flujo de control alcanzable ────────────────────────────────


@dataclass
class _Contexto:
    """Estado mutable del analisis de una funcion de prueba."""

    const_locals: set[str] = field(default_factory=set)
    evidencia: bool = False
    terminador: str = ""
    llamadas: set[str] = field(default_factory=set)
    cadenas: set[str] = field(default_factory=set)
    definiciones_locales: dict[str, ast.AST] = field(default_factory=dict)
    analizadas: set[str] = field(default_factory=set)
    simbolos: dict[str, Valor] = field(default_factory=dict)
    nombres_locales: set[str] = field(default_factory=set)


def _es_terminador(node: ast.Call) -> str:
    """Nombre del terminador si la llamada corta el flujo de la prueba."""
    func = node.func
    if isinstance(func, ast.Attribute):
        cadena = _cadena_de_atributo(func)
        if func.attr in ("skip", "xfail") and cadena.startswith("pytest."):
            return func.attr
        if func.attr == "skipTest":
            return "skipTest"
        if func.attr == "exit" and cadena.startswith("sys."):
            return "sys.exit"
    return ""


def _es_contexto_raises(node: ast.AST) -> bool:
    """True si el nodo es un contexto 'pytest.raises(...)' o 'pytest.warns(...)'."""
    if not isinstance(node, ast.Call):
        return False
    return _nombre_de_llamada(node) in ("raises", "warns")


def _bloque_raises_tautologico(body: list[ast.stmt]) -> bool:
    """True si el bloque de un raises/warns no hace nada verificable.

    Un bloque vacio, con 'pass' o cuyo unico efecto es un 'raise' directo
    (sin llamar codigo del proyecto) es tautologico. Tambien lo es un bloque
    que contiene un 'raise' manual: la excepcion la produce el propio test y
    no el codigo bajo prueba, aunque haya llamadas antes del raise.
    """
    for stmt in body:
        for sub in ast.walk(stmt):
            if isinstance(sub, ast.Raise):
                return True
    for stmt in body:
        if isinstance(stmt, ast.Assert):
            return False
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            nombre = _nombre_de_llamada(stmt.value)
            if not nombre.endswith(("Error", "Exception")):
                return False
    return True


def _es_callable_real(node: ast.AST) -> bool:
    """True si el nodo es un callable no trivial (funcion, metodo, atributo)."""
    if isinstance(node, ast.Lambda):
        return False
    if isinstance(node, ast.Constant):
        return False
    return isinstance(node, (ast.Name, ast.Attribute))


def _tipos_de_excepcion(node: ast.AST | None) -> set[str]:
    """Nombres de las excepciones capturadas por un handler."""
    if node is None:
        return set()
    if isinstance(node, ast.Tuple):
        nombres: set[str] = set()
        for elemento in node.elts:
            nombres |= _tipos_de_excepcion(elemento)
        return nombres
    if isinstance(node, ast.Name):
        return {node.id}
    if isinstance(node, ast.Attribute):
        return {node.attr}
    return set()


def _relanza(body: list[ast.stmt]) -> bool:
    """True si el cuerpo de un handler relanza incondicionalmente."""
    if not body:
        return False
    ultimo = body[-1]
    return isinstance(ultimo, ast.Raise) and ultimo.exc is None


def _try_traga_assertions(stmt: ast.Try) -> bool:
    """True si algun handler captura aserciones y no las relanza."""
    for handler in stmt.handlers:
        if handler.type is None:
            return True
        tipos = _tipos_de_excepcion(handler.type)
        if tipos & {"AssertionError", "Exception", "BaseException"} and not _relanza(
            handler.body
        ):
            return True
    return False


def _es_iterable_vacio(node: ast.AST, const_locals: Collection[str]) -> bool:
    """True si el iterable es estaticamente vacio ('[]', 'range(0)')."""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return not node.elts
    if isinstance(node, ast.Dict):
        return not node.keys
    if isinstance(node, ast.Call) and _nombre_de_llamada(node) == "range":
        if len(node.args) == 1:
            ok, valor = _valor_estatico(node.args[0], const_locals)
            if ok and valor is not _DESCONOCIDO and isinstance(valor, int):
                return valor <= 0
        elif len(node.args) >= 2:
            ok_ini, inicio = _valor_estatico(node.args[0], const_locals)
            ok_fin, fin = _valor_estatico(node.args[1], const_locals)
            if (
                ok_ini
                and ok_fin
                and inicio is not _DESCONOCIDO
                and fin is not _DESCONOCIDO
                and isinstance(inicio, int)
                and isinstance(fin, int)
            ):
                return inicio >= fin
    return False


def _decorador_omite(dec: ast.AST) -> bool:
    """True si el decorador omite la prueba (skip/xfail)."""
    objetivo = dec.func if isinstance(dec, ast.Call) else dec
    cadena = _cadena_de_atributo(objetivo)
    if not cadena:
        return False
    base = cadena.rsplit(".", 1)[-1]
    if base in ("skip", "xfail"):
        return True
    if base in ("skipif", "skipIf"):
        return (
            isinstance(dec, ast.Call)
            and bool(dec.args)
            and _constante_booleana(dec.args[0], frozenset()) is True
        )
    return False


def _esta_omitida(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_node: ast.ClassDef | None,
) -> bool:
    """True si la funcion (o su clase) esta marcada como skip/xfail."""
    nodos: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = [func_node]
    if class_node is not None:
        nodos.append(class_node)
    for nodo in nodos:
        for dec in nodo.decorator_list:
            if _decorador_omite(dec):
                return True
    return False


def _es_assert_unittest_trivial(call: ast.Call, ctx: _Contexto) -> bool:
    """True si una llamada 'self.assert*' es tautologica."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    metodo = func.attr
    argumentos = call.args
    if metodo == "assertTrue" and len(argumentos) == 1:
        valor = _constante_booleana(argumentos[0], ctx.const_locals)
        if valor is True:
            return True
        return isinstance(argumentos[0], ast.Name) and argumentos[0].id in ctx.const_locals
    if metodo == "assertFalse" and len(argumentos) == 1:
        valor = _constante_booleana(argumentos[0], ctx.const_locals)
        if valor is False:
            return True
        return isinstance(argumentos[0], ast.Name) and argumentos[0].id in ctx.const_locals
    if metodo in ("assertEqual", "assertNotEqual", "assertIs", "assertIsNot"):
        if len(argumentos) != 2:
            return False
        return _es_operador_constante(argumentos[0], argumentos[1], ctx)
    return False


def _es_operador_constante(izq: ast.AST, der: ast.AST, ctx: _Contexto) -> bool:
    """True si ambos operandos son constantes conocidas o el mismo simbolo."""
    if _es_mismo_simbolo(izq, der):
        return True
    ok_izq, valor_izq = _valor_estatico(izq, ctx.const_locals)
    ok_der, valor_der = _valor_estatico(der, ctx.const_locals)
    izq_desconocido = valor_izq is _DESCONOCIDO
    der_desconocido = valor_der is _DESCONOCIDO
    if ok_izq and ok_der and not izq_desconocido and not der_desconocido:
        return True
    if (ok_izq and izq_desconocido) and (ok_der and not der_desconocido):
        return True
    return (ok_der and der_desconocido) and (ok_izq and not izq_desconocido)


def _registrar_llamadas_de_expresion(node: ast.AST, ctx: _Contexto) -> None:
    """Registra los simbolos llamados dentro de una expresion."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            nombre = _nombre_de_llamada(sub)
            if nombre:
                ctx.llamadas.add(nombre)
            cadena = _cadena_de_llamada(sub)
            if cadena:
                ctx.cadenas.add(cadena)


def _registrar_assert(stmt: ast.Assert, ctx: _Contexto) -> None:
    """Registra un assert como evidencia real cuando corresponde.

    Un assert acredita solo si su VERDAD depende del resultado de la unidad
    bajo prueba. La evaluacion diferencial (rn_eval) decide eso: si la verdad
    se puede determinar sin el valor real de la llamada, el assert es un
    placebo y no acredita nada.
    """
    test = stmt.test
    _registrar_llamadas_de_expresion(test, ctx)
    if isinstance(test, ast.Constant):
        # 'assert False', 'assert None' o 'assert 0' nunca acreditan una RN.
        return
    if _es_assert_trivial(stmt, frozenset(ctx.const_locals)):
        return
    if not assert_depende_del_resultado(test, ctx.simbolos):
        # La verdad no depende del resultado de la llamada: es un placebo.
        return
    ctx.evidencia = True


def _registrar_llamadas(stmts: list[ast.stmt], ctx: _Contexto) -> None:
    """Registra los simbolos llamados en un bloque (sin evaluar evidencia)."""
    for stmt in stmts:
        for sub in ast.walk(stmt):
            if isinstance(sub, ast.Call):
                nombre = _nombre_de_llamada(sub)
                if nombre:
                    ctx.llamadas.add(nombre)
                cadena = _cadena_de_llamada(sub)
                if cadena:
                    ctx.cadenas.add(cadena)


def _procesar_expresion(node: ast.expr, ctx: _Contexto) -> bool:
    """Procesa una expresion. True si el flujo de control termina aqui."""
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        nombre = _nombre_de_llamada(sub)
        if nombre:
            ctx.llamadas.add(nombre)
        cadena = _cadena_de_llamada(sub)
        if cadena:
            ctx.cadenas.add(cadena)
        if isinstance(sub.func, ast.Name) and sub.func.id in ctx.definiciones_locales:
            _analizar_definicion_local(sub.func.id, ctx)
        terminador = _es_terminador(sub)
        if terminador:
            ctx.terminador = terminador
            return True
        if (
            nombre in ("raises", "warns")
            and len(sub.args) >= 2
            and _es_callable_real(sub.args[1])
        ):
            # Forma funcional: pytest.raises(Exc, callable, ...).
            ctx.evidencia = True
        if (
            nombre.startswith("assert")
            and nombre != "assert"
            and not _es_assert_unittest_trivial(sub, ctx)
        ):
            ctx.evidencia = True
    return False


def _analizar_definicion_local(nombre: str, ctx: _Contexto) -> None:
    """Analiza una funcion anidada que el test SI invoca."""
    if nombre in ctx.analizadas:
        return
    nodo = ctx.definiciones_locales.get(nombre)
    if nodo is None or not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return
    ctx.analizadas.add(nombre)
    hijo = _Contexto(
        definiciones_locales=ctx.definiciones_locales,
        simbolos=ctx.simbolos,
        nombres_locales=ctx.nombres_locales,
    )
    _procesar_bloque(nodo.body, hijo)
    ctx.evidencia = ctx.evidencia or hijo.evidencia
    ctx.llamadas |= hijo.llamadas
    ctx.cadenas |= hijo.cadenas


def _procesar_asignacion(
    targets: list[ast.expr],
    value: ast.expr | None,
    ctx: _Contexto,
) -> None:
    """Actualiza las constantes locales segun el valor asignado."""
    constante = value is not None and _es_expresion_constante(value, ctx.const_locals)
    simbolo = evaluar_expresion(value, ctx.simbolos) if value is not None else None
    for target in targets:
        for nombre in _nombres_objetivo(target):
            ctx.nombres_locales.add(nombre)
            if constante:
                ctx.const_locals.add(nombre)
            else:
                ctx.const_locals.discard(nombre)
            if simbolo is not None:
                ctx.simbolos[nombre] = simbolo
            else:
                ctx.simbolos.pop(nombre, None)
    if value is not None:
        _procesar_expresion(value, ctx)


def _identidades_de(valor: Valor | None) -> frozenset[str] | None:
    """Identidades posibles de un valor simbolico (None si no se conocen)."""
    if valor is None:
        return None
    if isinstance(valor, Ambiguo):
        return valor.claves
    identidad = identidad_de(valor)
    if identidad is None:
        return None
    return frozenset({identidad})


def _fusionar_dos(
    estado_a: dict[str, Valor], estado_b: dict[str, Valor]
) -> dict[str, Valor]:
    """Fusiona dos estados alternativos de los simbolos.

    Un valor igual en ambos estados se conserva; si difiere, el nombre queda
    AMBIGUO: puede valer cualquiera de las identidades posibles (o no estar
    definido), asi que su verdad no depende del valor de la llamada.
    """
    fusion: dict[str, Valor] = {}
    for nombre in set(estado_a) | set(estado_b):
        valor_a = estado_a.get(nombre)
        valor_b = estado_b.get(nombre)
        ident_a = _identidades_de(valor_a)
        ident_b = _identidades_de(valor_b)
        if (
            valor_a is not None
            and valor_b is not None
            and ident_a is not None
            and ident_a == ident_b
        ):
            fusion[nombre] = valor_a
            continue
        claves: set[str] = set(ident_a or ()) | set(ident_b or ())
        if valor_a is None or valor_b is None:
            claves.add("sin-unir")
        if not claves:
            claves.add("sin-unir")
        fusion[nombre] = Ambiguo(frozenset(claves))
    return fusion


def _procesar_if(stmt: ast.If, ctx: _Contexto) -> bool:
    """Procesa un if. Ignora ramas estaticamente muertas."""
    valor = _constante_booleana(stmt.test, ctx.const_locals)
    if valor is False:
        return _procesar_bloque(stmt.orelse, ctx)
    if valor is True:
        return _procesar_bloque(stmt.body, ctx)
    antes = dict(ctx.simbolos)
    cuerpo_termina = _procesar_bloque(stmt.body, ctx)
    tras_cuerpo = dict(ctx.simbolos)
    ctx.simbolos.clear()
    ctx.simbolos.update(antes)
    else_termina = _procesar_bloque(stmt.orelse, ctx)
    tras_else = dict(ctx.simbolos)
    ctx.simbolos.clear()
    ctx.simbolos.update(_fusionar_dos(tras_cuerpo, tras_else))
    return cuerpo_termina and else_termina


def _procesar_while(stmt: ast.While, ctx: _Contexto) -> bool:
    """Procesa un while. Ignora el cuerpo de un while estaticamente muerto."""
    valor = _constante_booleana(stmt.test, ctx.const_locals)
    if valor is False:
        return _procesar_bloque(stmt.orelse, ctx)
    antes = dict(ctx.simbolos)
    _procesar_bloque(stmt.body, ctx)
    tras_cuerpo = dict(ctx.simbolos)
    ctx.simbolos.clear()
    ctx.simbolos.update(antes)
    termina = _procesar_bloque(stmt.orelse, ctx)
    tras_else = dict(ctx.simbolos)
    ctx.simbolos.clear()
    ctx.simbolos.update(
        _fusionar_dos(antes, _fusionar_dos(tras_cuerpo, tras_else))
    )
    return termina


def _procesar_for(stmt: ast.For | ast.AsyncFor, ctx: _Contexto) -> bool:
    """Procesa un for. Ignora el cuerpo de un for estaticamente vacio."""
    if _es_iterable_vacio(stmt.iter, ctx.const_locals):
        return _procesar_bloque(stmt.orelse, ctx)
    antes = dict(ctx.simbolos)
    for nombre in _nombres_objetivo(stmt.target):
        ctx.const_locals.discard(nombre)
    _procesar_bloque(stmt.body, ctx)
    tras_cuerpo = dict(ctx.simbolos)
    ctx.simbolos.clear()
    ctx.simbolos.update(antes)
    termina = _procesar_bloque(stmt.orelse, ctx)
    tras_else = dict(ctx.simbolos)
    ctx.simbolos.clear()
    ctx.simbolos.update(
        _fusionar_dos(antes, _fusionar_dos(tras_cuerpo, tras_else))
    )
    return termina


def _procesar_with(stmt: ast.With | ast.AsyncWith, ctx: _Contexto) -> bool:
    """Procesa un with. Un contexto raises/warns no propaga terminadores."""
    contexto_raises = False
    for item in stmt.items:
        if _es_contexto_raises(item.context_expr):
            contexto_raises = True
            continue
        _procesar_expresion(item.context_expr, ctx)
    for item in stmt.items:
        if item.optional_vars is not None:
            for nombre in _nombres_objetivo(item.optional_vars):
                ctx.const_locals.discard(nombre)
    if contexto_raises:
        if not _bloque_raises_tautologico(stmt.body):
            ctx.evidencia = True
        _registrar_llamadas(stmt.body, ctx)
        return False
    return _procesar_bloque(stmt.body, ctx)


def _procesar_try(stmt: ast.Try, ctx: _Contexto) -> bool:
    """Procesa un try. Las aserciones tragadas por los handlers no acreditan."""
    traga = _try_traga_assertions(stmt)
    hijo = _Contexto(
        const_locals=ctx.const_locals,
        definiciones_locales=ctx.definiciones_locales,
        simbolos=ctx.simbolos,
        nombres_locales=ctx.nombres_locales,
    )
    cuerpo_termina = _procesar_bloque(stmt.body, hijo)
    tras_cuerpo = dict(ctx.simbolos)
    estados: list[dict[str, Valor]] = []
    for handler in stmt.handlers:
        ctx.simbolos.clear()
        ctx.simbolos.update(tras_cuerpo)
        _procesar_bloque(handler.body, hijo)
        estados.append(dict(ctx.simbolos))
    fusionado = tras_cuerpo
    for estado in estados:
        fusionado = _fusionar_dos(fusionado, estado)
    ctx.simbolos.clear()
    ctx.simbolos.update(fusionado)
    if stmt.finalbody:
        _procesar_bloque(stmt.finalbody, ctx)
    ctx.llamadas |= hijo.llamadas
    ctx.cadenas |= hijo.cadenas
    if not traga:
        ctx.evidencia = ctx.evidencia or hijo.evidencia
    if cuerpo_termina:
        terminador = hijo.terminador
        if terminador != "Raise" or not stmt.handlers:
            ctx.terminador = terminador
            return True
    return False


def _procesar_sentencia(stmt: ast.stmt, ctx: _Contexto) -> bool:
    """Procesa una sentencia en orden de ejecucion. True si el flujo termina."""
    if isinstance(stmt, ast.Assert):
        _registrar_assert(stmt, ctx)
        return False
    if isinstance(stmt, ast.Expr):
        return _procesar_expresion(stmt.value, ctx)
    if isinstance(stmt, ast.Assign):
        _procesar_asignacion(stmt.targets, stmt.value, ctx)
        return False
    if isinstance(stmt, ast.AnnAssign):
        _procesar_asignacion([stmt.target], stmt.value, ctx)
        return False
    if isinstance(stmt, ast.AugAssign):
        _procesar_asignacion([stmt.target], stmt.value, ctx)
        return False
    if isinstance(stmt, ast.If):
        return _procesar_if(stmt, ctx)
    if isinstance(stmt, ast.While):
        return _procesar_while(stmt, ctx)
    if isinstance(stmt, (ast.For, ast.AsyncFor)):
        return _procesar_for(stmt, ctx)
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        return _procesar_with(stmt, ctx)
    if isinstance(stmt, ast.Try):
        return _procesar_try(stmt, ctx)
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        # No se desciende: una definicion anidada solo cuenta si se invoca.
        ctx.definiciones_locales[stmt.name] = stmt
        # La definicion local tapa al import homonimo: es otra funcion.
        ctx.simbolos.pop(stmt.name, None)
        return False
    if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
        ctx.terminador = type(stmt).__name__
        return True
    if isinstance(stmt, ast.Match):
        for caso in stmt.cases:
            if _procesar_bloque(caso.body, ctx):
                return True
        return False
    return False


def _procesar_bloque(stmts: list[ast.stmt], ctx: _Contexto) -> bool:
    """Procesa sentencias en orden de ejecucion. True si el flujo termina."""
    for stmt in stmts:
        if _procesar_sentencia(stmt, ctx):
            return True
    return False


def _argumentos_de(
    nodo: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda,
) -> list[str]:
    """Nombres de los parametros de una funcion o de un lambda."""
    argumentos = nodo.args
    nombres = [arg.arg for arg in argumentos.posonlyargs]
    nombres += [arg.arg for arg in argumentos.args]
    nombres += [arg.arg for arg in argumentos.kwonlyargs]
    if argumentos.vararg is not None:
        nombres.append(argumentos.vararg.arg)
    if argumentos.kwarg is not None:
        nombres.append(argumentos.kwarg.arg)
    return nombres


def _nombres_locales_de(nodo: ast.AST) -> set[str]:
    """Nombres ligados localmente dentro de la funcion de prueba.

    Un nombre definido localmente (parametro, asignacion, def, clase, lambda,
    comprehension, for/with/except) TAPA cualquier simbolo importado: jamas
    puede contar como la unidad declarada. Un import NO tapa: es una
    resolucion real del simbolo.
    """
    nombres: set[str] = set()
    if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        nombres.update(_argumentos_de(nodo))
    for sub in ast.walk(nodo):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
            nombres.add(sub.id)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            nombres.add(sub.name)
        elif isinstance(sub, ast.Lambda):
            nombres.update(_argumentos_de(sub))
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            nombres.add(sub.name)
    return nombres


def _simbolos_de_importaciones(
    importaciones: Mapping[str, str],
    alias_originales: Mapping[str, str],
    alias_modulos: Mapping[str, str],
) -> dict[str, Valor]:
    """Valor simbolico de cada nombre importado, para canonizar las llamadas.

    Un modulo importado se representa como 'mod:<modulo>' y un simbolo
    importado como 'mod:<modulo>.<simbolo>'. Asi 'validar' (importado de
    'app') y 'app.validar' comparten la misma clave de llamada.
    """
    simbolos: dict[str, Valor] = {}
    for alias, modulo in importaciones.items():
        if alias in alias_modulos:
            simbolos[alias] = Opa(existe=True, clave=f"mod:{alias_modulos[alias]}")
            continue
        original = alias_originales.get(alias, alias)
        simbolos[alias] = Opa(existe=True, clave=f"mod:{modulo}.{original}")
    return simbolos


def simbolos_de_importaciones(tree: ast.Module) -> dict[str, Valor]:
    """Valor simbolico de cada nombre importado por el modulo de prueba.

    Permite canonizar las llamadas en cualquier consumidor del motor: sin
    esto, 'validar' (importado) y 'app.validar' (ruta punteada) serían dos
    funciones distintas y su igualdad no se detectaría.
    """
    return _simbolos_de_importaciones(
        _importaciones(tree), _alias_originales(tree), _alias_modulos(tree)
    )


def _analizar_funcion(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_node: ast.ClassDef | None = None,
    simbolos_importados: dict[str, Valor] | None = None,
) -> _Contexto:
    """Analiza el cuerpo alcanzable de una funcion de prueba."""
    ctx = _Contexto()
    if _esta_omitida(func_node, class_node):
        ctx.terminador = "omitida"
        return ctx
    ctx.nombres_locales = _nombres_locales_de(func_node)
    ctx.simbolos = dict(simbolos_importados or {})
    # Los parametros son valores desconocidos: pueden ser None.
    for nombre in _argumentos_de(func_node):
        ctx.simbolos[nombre] = Opa(existe=False)
    _procesar_bloque(func_node.body, ctx)
    return ctx


# ── API publica ─────────────────────────────────────────────────────────────


def tiene_verificacion_real(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_node: ast.ClassDef | None = None,
    simbolos_importados: dict[str, Valor] | None = None,
) -> bool:
    """True si la funcion de prueba verifica algo real (no es placebo).

    Se recorre el flujo de control alcanzable (no ast.walk plano): se
    ignoran ramas estaticamente muertas, codigo inalcanzable tras un
    terminador, definiciones anidadas no invocadas y aserciones tragadas
    por un except.

    `simbolos_importados` son los valores simbolicos de los nombres
    importados por el modulo de prueba. Sin ellos, dos rutas textuales de
    la misma funcion ('validar' y 'app.validar') se creerian distintas.
    """
    return _analizar_funcion(func_node, class_node, simbolos_importados).evidencia


def _funciones_de_prueba(
    tree: ast.Module,
) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, ast.ClassDef | None]]:
    """Funciones test_* del modulo (a nivel de modulo y dentro de clases)."""
    resultado: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, ast.ClassDef | None]] = []
    for nodo in tree.body:
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if nodo.name.startswith("test_"):
                resultado.append((nodo, None))
        elif isinstance(nodo, ast.ClassDef):
            for sub in nodo.body:
                if (
                    isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and sub.name.startswith("test_")
                ):
                    resultado.append((sub, nodo))
    return resultado


def es_funcion_de_prueba_trivial(source: str, function_name: str) -> bool:
    """True si la funcion de prueba no verifica nada real."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return True
    simbolos_importados = simbolos_de_importaciones(tree)
    for nodo, clase in _funciones_de_prueba(tree):
        if nodo.name == function_name:
            return not tiene_verificacion_real(nodo, clase, simbolos_importados)
    return True


def es_archivo_de_prueba_placeholder(path: Path) -> bool:
    """True si el archivo no contiene ninguna prueba con evidencia real."""
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return True
    analisis = analizar_archivo_de_pruebas(source)
    if not analisis:
        return True
    return all(prueba.es_trivial or prueba.omitida for prueba in analisis)


def _importaciones(tree: ast.Module) -> dict[str, str]:
    """Mapa simbolo -> modulo importado en el archivo."""
    mapa: dict[str, str] = {}
    for nodo in ast.walk(tree):
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                nombre = alias.asname or alias.name.split(".")[0]
                mapa[nombre] = alias.name
        elif isinstance(nodo, ast.ImportFrom):
            modulo = nodo.module or ""
            for alias in nodo.names:
                nombre = alias.asname or alias.name
                mapa[nombre] = modulo
    return mapa


def _alias_originales(tree: ast.Module) -> dict[str, str]:
    """Mapa alias -> simbolo original importado ('validar as v' -> 'validar')."""
    mapa: dict[str, str] = {}
    for nodo in ast.walk(tree):
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                nombre = alias.asname or alias.name.split(".")[0]
                mapa[nombre] = alias.name.split(".")[-1]
        elif isinstance(nodo, ast.ImportFrom):
            for alias in nodo.names:
                nombre = alias.asname or alias.name
                mapa[nombre] = alias.name
    return mapa


def _alias_modulos(tree: ast.Module) -> dict[str, str]:
    """Mapa alias de modulo -> modulo importado ('import app as x' -> 'app').

    Solo los 'import' directos aliasan un MODULO: 'from app import validar'
    importa un simbolo, no un modulo.

    En Python, 'import app.core' liga 'app' -> 'app' (la raiz del paquete) y
    solo 'import app.core as c' liga 'c' -> 'app.core'. Unir el submodulo
    a la raiz duplicaria el sufijo al canonizar 'app.core.validar'.
    """
    mapa: dict[str, str] = {}
    for nodo in ast.walk(tree):
        if isinstance(nodo, ast.Import):
            for alias in nodo.names:
                if alias.asname:
                    mapa[alias.asname] = alias.name
                else:
                    raiz = alias.name.split(".")[0]
                    mapa[raiz] = raiz
    return mapa


def _nombres_de_modulo(tree: ast.Module) -> set[str]:
    """Nombres definidos a nivel de modulo del archivo de prueba.

    Una definicion a nivel de modulo (def, clase, asignacion) TAPA a un
    import homonimo: el nombre ya no apunta al modulo importado. Un import
    NO tapa: es justamente el que resuelve al modulo.
    """
    nombres: set[str] = set()
    for nodo in tree.body:
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            nombres.add(nodo.name)
        elif isinstance(nodo, ast.Assign):
            for target in nodo.targets:
                nombres.update(_nombres_objetivo(target))
        elif isinstance(nodo, ast.AnnAssign):
            nombres.update(_nombres_objetivo(nodo.target))
        elif isinstance(nodo, ast.If):
            for sub in ast.walk(nodo):
                if isinstance(
                    sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                ):
                    nombres.add(sub.name)
    return nombres


def _referencias_de_archivo(nodo: ast.AST) -> frozenset[str]:
    """Strings del test que parecen rutas o archivos del proyecto."""
    referencias: set[str] = set()
    for sub in ast.walk(nodo):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            valor = sub.value
            if "/" in valor or "\\" in valor or valor.endswith(_EXTENSIONES_ARCHIVO):
                referencias.add(valor)
    return frozenset(referencias)


def _atributos_de_cadena(nodo: ast.AST) -> frozenset[str]:
    """Cadenas punteadas de los accesos a atributo ('settings.MIDDLEWARE')."""
    resultado: set[str] = set()
    for sub in ast.walk(nodo):
        if isinstance(sub, ast.Attribute):
            cadena = _cadena_de_atributo(sub)
            if cadena:
                resultado.add(cadena)
    return frozenset(resultado)


def _funciones_de_modulo(
    tree: ast.Module,
) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Helpers definidos a nivel de modulo (todo lo que no sea test_*)."""
    mapa: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for nodo in tree.body:
        if (
            isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef))
            and not nodo.name.startswith("test_")
        ):
            mapa[nodo.name] = nodo
    return mapa


def _fusionar_helpers(
    ctx: _Contexto,
    helpers: dict[str, ast.FunctionDef | ast.AsyncFunctionDef],
    cache: dict[str, _Contexto],
) -> tuple[set[str], set[str], list[ast.AST]]:
    """Incorpora las llamadas de los helpers de modulo que el test invoca.

    Un helper del mismo archivo es codigo alcanzable de la prueba: sus
    llamadas, imports y atributos son parte de lo que la prueba ejercita.
    Devuelve (llamadas, cadenas, nodos de los helpers alcanzados).
    """
    llamadas = set(ctx.llamadas)
    cadenas = set(ctx.cadenas)
    alcanzados: list[ast.AST] = []
    pendientes = set(ctx.llamadas)
    visitados: set[str] = set()
    while pendientes:
        nombre = pendientes.pop()
        if nombre in visitados:
            continue
        visitados.add(nombre)
        nodo = helpers.get(nombre)
        if nodo is None:
            continue
        helper_ctx = cache.get(nombre)
        if helper_ctx is None:
            helper_ctx = _Contexto()
            _procesar_bloque(nodo.body, helper_ctx)
            cache[nombre] = helper_ctx
        nuevas = helper_ctx.llamadas - llamadas
        llamadas |= helper_ctx.llamadas
        cadenas |= helper_ctx.cadenas
        pendientes |= nuevas
        alcanzados.append(nodo)
    return llamadas, cadenas, alcanzados


def analizar_archivo_de_pruebas(source: str) -> list[AnalisisPrueba]:
    """Analiza todas las funciones test_* de un archivo de pruebas."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    importaciones = _importaciones(tree)
    alias_originales = _alias_originales(tree)
    alias_modulos = _alias_modulos(tree)
    nombres_modulo = _nombres_de_modulo(tree)
    helpers = _funciones_de_modulo(tree)
    cache_helpers: dict[str, _Contexto] = {}
    analisis: list[AnalisisPrueba] = []
    simbolos_importados = simbolos_de_importaciones(tree)

    for nodo, clase in _funciones_de_prueba(tree):
        ctx = _analizar_funcion(nodo, clase, simbolos_importados)
        segmento = ast.get_source_segment(source, nodo) or ""
        rn_refs = frozenset(_RN_REFERENCE_PATTERN.findall(segmento))
        llamadas, cadenas, helpers_alcanzados = _fusionar_helpers(
            ctx, helpers, cache_helpers
        )
        simbolos = frozenset(llamadas)
        atributos = set(_atributos_de_cadena(nodo))
        for helper in helpers_alcanzados:
            atributos |= _atributos_de_cadena(helper)
        atributos_conocidas = frozenset(atributos)
        referencias = set(cadenas) | atributos_conocidas
        usadas = tuple(
            (simbolo, modulo)
            for simbolo, modulo in sorted(importaciones.items())
            if simbolo in simbolos
            or simbolo in referencias
            or any(cadena.startswith(simbolo + ".") for cadena in referencias)
        )
        aliases = {
            simbolo: alias_originales[simbolo]
            for simbolo, _ in usadas
            if simbolo in alias_originales and alias_originales[simbolo] != simbolo
        }
        aliases_modulo = {
            simbolo: alias_modulos[simbolo]
            for simbolo, _ in usadas
            if simbolo in alias_modulos and alias_modulos[simbolo] != simbolo
        }
        if ctx.terminador == "omitida":
            motivo = "omitida por decorador de skip/xfail"
        elif ctx.evidencia:
            motivo = "contiene una verificacion real"
        else:
            motivo = "no contiene ninguna verificacion real"
        analisis.append(
            AnalisisPrueba(
                nombre=nodo.name,
                lineno=nodo.lineno,
                clase=clase.name if clase is not None else "",
                tiene_evidencia_real=ctx.evidencia,
                es_trivial=not ctx.evidencia,
                omitida=ctx.terminador == "omitida",
                motivo=motivo,
                rn_refs=rn_refs,
                simbolos_llamados=simbolos,
                cadenas_llamadas=frozenset(cadenas),
                importaciones=usadas,
                referencias_archivo=_referencias_de_archivo(nodo),
                atributos_usados=atributos_conocidas,
                nombres_locales=frozenset(ctx.nombres_locales),
                alias_originales=aliases,
                alias_modulos=aliases_modulo,
                nombres_modulo=frozenset(nombres_modulo),
            )
        )
    return analisis


def check_rn_test_quality(proyecto_root: Path) -> list[ErrorParser]:
    """Detecta tests placeholder en tests/rn/test_rn_*.py.

    Heuristicas:
    - Cuerpo vacio o solo 'pass' -> WARNING
    - Sin asserts en el cuerpo -> WARNING
    - Sin verificacion real (asserts triviales, codigo muerto, pruebas
      tautologicas) -> WARNING

    Es opt-in: no se ejecuta en 'docpact check' por defecto. Para correrlo:
        docpact test-quality --project-root <path>
    """
    errores: list[ErrorParser] = []
    test_dir = proyecto_root / "tests" / "rn"
    if not test_dir.is_dir():
        return errores

    for test_file in sorted(test_dir.glob("test_rn_*.py")):
        try:
            source = test_file.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue

        for nodo, clase in _funciones_de_prueba(tree):
            statements_utiles = [n for n in nodo.body if not isinstance(n, ast.Pass)]
            if not statements_utiles:
                errores.append(
                    ErrorParser(
                        "test_quality",
                        f"Test placeholder: {test_file.name}::{nodo.name} "
                        "tiene cuerpo vacio o solo 'pass'",
                        linea=nodo.lineno,
                        sugerencia="Agregar al menos 1 assert significativo",
                    )
                )
                continue

            asserts = [n for n in ast.walk(nodo) if isinstance(n, ast.Assert)]
            if _analizar_funcion(nodo, clase).evidencia:
                continue
            if not asserts:
                errores.append(
                    ErrorParser(
                        "test_quality",
                        f"Test sin asserts: {test_file.name}::{nodo.name} "
                        "no verifica ninguna condicion",
                        linea=nodo.lineno,
                        sugerencia="Agregar al menos 1 assert que verifique la regla",
                    )
                )
                continue

            errores.append(
                ErrorParser(
                    "test_quality",
                    f"Test con asserts triviales: {test_file.name}::{nodo.name} "
                    "no verifica ninguna condicion real",
                    linea=nodo.lineno,
                    sugerencia="Reemplazar con assert real (comparacion, llamada, etc.)",
                )
            )

    return errores
