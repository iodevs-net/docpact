"""Evaluacion diferencial de aserciones (motor SSOT de evidencia real).

Un assert solo acredita una RN si su VERDAD depende del resultado de la unidad
bajo prueba. Para decidirlo, este modulo evalua la expresion del assert con un
evaluador AST RESTRINGIDO (lista blanca de nodos y builtins puros) en el que
cada llamada no modelada se sustituye por un CENTINELA opaco.

SEMANTICA
---------
El evaluador devuelve un valor simbolico, nunca un bool:

- CONSTANTE: la verdad queda determinada sin conocer el valor real de la
  llamada (p.ej. 'bool([f(x)])', 'len([f(x)]) == 1', '(f(x), True)[1:]').
  El assert NO depende del resultado -> es trivial.
- SECUENCIA / MAPA: contenedores con longitud conocida (los elementos pueden
  ser opacos). Su verdad depende solo de la longitud.
- OPA(existe=False): resultado de una llamada. Puede ser None: cualquier
  comparacion con el es INDETERMINADA -> el assert SI depende del resultado.
- OPA(existe=True): un nombre que existe (funcion, clase, modulo). No es None,
  pero su valor se desconoce: compararlo con otro valor es indeterminado.
- INDETERMINADO: el nodo no se puede modelar (nodo desconocido o builtins sin
  semantica pura) -> el assert SI depende del resultado.

La evaluacion se hace con DOS centinelas distintos (S1 y S2). Si la verdad
resultante es decidible e IDENTICA con ambos, el assert no depende del
resultado de la unidad -> TRIVIAL. Si la verdad cambia entre centinelas, o si
no se puede decidir porque el resultado de la llamada fluye a una operacion
opaca real (comparacion con otro valor, atributo, llamada externa), el assert
acredita: puede fallar cuando la unidad cambie.

INVARIANCIAS
------------
Hay aserciones cuya verdad NO depende del valor de la llamada porque la
semantica del lenguaje la fija. El evaluador las reconoce por regla general:

- isinstance(expr, object) (o una tupla que incluya object) es siempre True.
- repr(expr) siempre devuelve una cadena NO vacia: su verdad es True, pero su
  contenido se desconoce (repr(x) == '4' sigue siendo INDETERMINADO).
- La concatenacion de textos con al menos un fragmento constante no vacio
  ("lit" + texto, texto + "lit", f"lit{expr}") siempre es una cadena no vacia:
  verdad True, contenido desconocido. Solo se afirma cuando el otro operando
  es de tipo texto conocido; si puede lanzar TypeError, no se decide.
- La comparacion reflexiva estructural (misma expresion en ambos lados, o
  contenedores cuyos elementos coinciden 1 a 1 en clave/posicion) tiene verdad
  constante: True para ==, <= y >=; para is entre llamadas distintas es False
  (dos llamadas producen objetos distintos).

Todas ellas siguen siendo TRIVIALES: la verdad es identica con los dos
centinelas, asi que el assert no acredita la RN.

IDENTIDAD SEMANTICA
-------------------
Dos llamadas con la MISMA funcion y los MISMOS argumentos deterministas
comparten una clave canonica de llamada: representan la misma invocacion y,
por lo tanto, el mismo valor. La clave se construye con el nombre resuelto
de la funcion y los argumentos normalizados a constantes ('2 + 0' y '4 // 2'
son el mismo 2). Si los argumentos no son deterministas, cada call-site tiene
su propia clave para no confundir dos llamadas distintas.

Con esa identidad:
- Dos valores con la misma clave comparados entre si tienen verdad constante
  ('==' , '<=', '>=', 'is' -> True; '!=', '<', '>', 'is not' -> False), asi que
  el assert es TRIVIAL.
- Un contenedor (lista, tupla, set, dict) cuyos elementos coinciden 1 a 1 por
  valor constante o por misma clave de llamada tambien es TRIVIAL.
- La pertenencia ('in' / 'not in') a una coleccion que contiene un miembro
  estructuralmente identico al lado izquierdo es TRIVIAL.

Los valores propagados por una asignacion conservan su clave: 'a = f(2)' y
'b = f(2)' comparten la identidad de la llamada. Si la variable se reasigna o
pasa por una rama o loop ambiguo, su valor se invalida y deja de ser
comparable.

CONTRATO:
input:
  test: ast.AST — expresion del assert.
  env: dict[str, Valor] — valores simbolicos de los nombres ya asignados.
  centinela: str — identificador del centinela usado.
output:
  Valor — valor simbolico de la expresion.
side_effects: ninguno
"""

from __future__ import annotations

import ast
import builtins
import operator
from dataclasses import dataclass
from typing import Any

# Valor cuyo valor exacto se desconoce (constante opaca).
_DESCONOCIDO = object()


class Valor:
    """Valor simbolico devuelto por el evaluador."""


@dataclass(frozen=True)
class Constante(Valor):
    """Valor conocido en tiempo de analisis."""

    valor: Any


@dataclass(frozen=True)
class Secuencia(Valor):
    """Contenedor con longitud conocida (los elementos pueden ser opacos)."""

    elementos: tuple[Valor, ...]


@dataclass(frozen=True)
class Mapa(Valor):
    """Mapa con longitud conocida."""

    entradas: tuple[tuple[Valor, Valor], ...]


@dataclass(frozen=True)
class Cadena(Valor):
    """Texto cuyo contenido se desconoce.

    'puede_vacia' distingue un texto que puede estar vacio (verdad
    indeterminada: 'str(x)') de uno que se garantiza no vacio (verdad True:
    'repr(x)' o '"lit" + texto').
    """

    puede_vacia: bool = True


@dataclass(frozen=True)
class Ambiguo(Valor):
    """Valor que puede ser una de varias identidades segun el camino tomado.

    'claves' son las identidades posibles; 'sin-unir' indica que la variable
    puede no estar definida. Un valor ambiguo nunca acredita por comparacion:
    su verdad depende del camino ejecutado, no del valor de la unidad.
    """

    claves: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Opa(Valor):
    """Valor opaco: no se conoce su contenido.

    'existe' distingue un nombre (un objeto que existe y no es None) del
    resultado de una llamada (puede ser None).

    'clave' es la identidad semantica del valor: dos llamadas con la misma
    clave (misma funcion y mismos argumentos deterministas) son la MISMA
    llamada y valen lo mismo. Sin clave, el valor no tiene identidad
    comparable.

    'llamada' marca el valor como resultado de una llamada: su contenido
    depende de lo que la unidad devuelva.
    """

    existe: bool
    centinela: str = ""
    clave: str = ""
    llamada: bool = False


@dataclass(frozen=True)
class Indeterminado(Valor):
    """El nodo no se puede modelar: el valor se desconoce."""


# Builtins puros cuya semantica se modela.
_BUILTINS_PUROS = frozenset({
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "float",
    "int",
    "len",
    "list",
    "repr",
    "round",
    "set",
    "sorted",
    "str",
    "tuple",
})

# Builtins que dependen del valor real: nunca se pueden decidir.
_BUILTINS_OPACOS = frozenset({
    "isinstance",
    "max",
    "min",
    "reversed",
    "sum",
    "type",
})


def verdad(valor: Valor) -> bool | None:
    """Verdad de un valor simbolico: True/False si se decide, None si no."""
    if isinstance(valor, Constante):
        if valor.valor is _DESCONOCIDO:
            return None
        return bool(valor.valor)
    if isinstance(valor, Secuencia):
        return len(valor.elementos) > 0
    if isinstance(valor, Mapa):
        return len(valor.entradas) > 0
    if isinstance(valor, Cadena):
        if valor.puede_vacia:
            return None
        return True
    if isinstance(valor, Opa):
        if valor.existe:
            return True
        return None
    return None


def _constante(valor: Any) -> Constante:
    return Constante(valor)


def _secuencia(elementos: list[Valor]) -> Secuencia:
    return Secuencia(tuple(elementos))


def _indeterminado() -> Indeterminado:
    return Indeterminado()


def _evaluar_argumentos(
    node: ast.Call,
    env: dict[str, Valor],
    centinela: str,
) -> list[Valor]:
    return [_evaluar(argumento, env, centinela) for argumento in node.args]


def _longitud_de(valor: Valor) -> int | None:
    """Longitud de un valor simbolico, si se conoce."""
    if isinstance(valor, Secuencia):
        return len(valor.elementos)
    if isinstance(valor, Mapa):
        return len(valor.entradas)
    if isinstance(valor, Constante) and isinstance(valor.valor, (str, bytes, list, tuple, dict, set, frozenset)):
        return len(valor.valor)
    return None


def _elementos_de(valor: Valor) -> tuple[Valor, ...] | None:
    """Elementos de un valor simbolico, si se conocen."""
    if isinstance(valor, Secuencia):
        return valor.elementos
    if isinstance(valor, Constante) and isinstance(valor.valor, (list, tuple, set, frozenset, str, bytes)):
        return tuple(_constante(item) for item in valor.valor)
    return None


def _agregar(elementos: tuple[Valor, ...], es_any: bool) -> Valor:
    """any()/all() sobre elementos simbolicos (con corte por cortocircuito)."""
    for elemento in elementos:
        valor = verdad(elemento)
        if es_any and valor is True:
            return _constante(True)
        if not es_any and valor is False:
            return _constante(False)
        if valor is None:
            return _indeterminado()
    return _constante(not es_any)


def _menciona_object(expr: ast.AST) -> bool:
    """True si la clase de isinstance incluye 'object'."""
    if isinstance(expr, ast.Tuple):
        return any(_menciona_object(elemento) for elemento in expr.elts)
    if isinstance(expr, ast.Name):
        return expr.id == "object"
    if isinstance(expr, ast.Attribute):
        return expr.attr == "object"
    return False


def _es_texto(valor: Valor) -> bool:
    """True si el valor simbolico es un texto (de contenido desconocido o no)."""
    if isinstance(valor, Cadena):
        return True
    return isinstance(valor, Constante) and isinstance(valor.valor, str)


def _es_texto_no_vacio(valor: Valor) -> bool:
    """True si el texto se garantiza no vacio."""
    if isinstance(valor, Cadena):
        return not valor.puede_vacia
    return (
        isinstance(valor, Constante)
        and isinstance(valor.valor, str)
        and bool(valor.valor)
    )


# Operadores aritmeticos modelados (solo con argumentos constantes).
_OPERADORES = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _es_numero(valor: Valor) -> bool:
    """True si el valor simbolico es una constante numerica."""
    return (
        isinstance(valor, Constante)
        and isinstance(valor.valor, (int, float))
        and not isinstance(valor.valor, bool)
    )


def _clave_de_constante(valor: Any) -> str:
    """Clave canonica de un valor constante (para identidades de llamada)."""
    if isinstance(valor, bool):
        return f"b:{valor}"
    if isinstance(valor, int):
        return f"i:{valor}"
    if isinstance(valor, float):
        if valor.is_integer():
            return f"i:{int(valor)}"
        return f"f:{valor!r}"
    if isinstance(valor, str):
        return f"s:{valor!r}"
    if valor is None:
        return "n:None"
    return f"o:{valor!r}"


def _cadena_de_funcional(node: ast.AST) -> str:
    """Nombre punteado de la funcion llamada ('app.validar')."""
    partes: list[str] = []
    actual = node
    while isinstance(actual, ast.Attribute):
        partes.append(actual.attr)
        actual = actual.value
    if isinstance(actual, ast.Name):
        partes.append(actual.id)
        return ".".join(reversed(partes))
    return ""


def _nombre_canonico_de_callee(node: ast.AST, env: dict[str, Valor]) -> str:
    """Nombre canonico de la funcion llamada, con las importaciones resueltas.

    'validar' importado de 'app' y 'app.validar' son la MISMA funcion: su
    clave de llamada debe coincidir. Un nombre local que tapa al import no se
    canoniza, porque es otra funcion.
    """
    if isinstance(node, ast.Name):
        valor = env.get(node.id)
        if isinstance(valor, Opa) and valor.clave.startswith("mod:"):
            return valor.clave
        return node.id
    if isinstance(node, ast.Attribute):
        base = _nombre_canonico_de_callee(node.value, env)
        return f"{base}.{node.attr}"
    return _cadena_de_funcional(node)


def _clave_de_llamada(
    node: ast.Call,
    env: dict[str, Valor],
    centinela: str,
) -> str:
    """Identidad canonica de una llamada: funcion + argumentos deterministas.

    Dos invocaciones con la misma funcion y los mismos argumentos constantes
    comparten la clave (son la misma llamada). Con argumentos indeterminados,
    cada call-site tiene su propia clave: no se confunden llamadas distintas.
    """
    nombre = _nombre_canonico_de_callee(node.func, env)
    partes: list[str] = []
    determinista = True
    argumentos = list(node.args) + [kw.value for kw in node.keywords]
    for argumento in argumentos:
        valor = _evaluar(argumento, env, centinela)
        if isinstance(valor, Constante) and valor.valor is not _DESCONOCIDO:
            partes.append("c:" + _clave_de_constante(valor.valor))
        else:
            determinista = False
            partes.append("?" + ast.dump(argumento))
    if not determinista:
        return f"call:{nombre}#{id(node)}"
    return f"call:{nombre}({','.join(partes)})"


def _identidad(valor: Valor) -> str | None:
    """Identidad canonica de un valor simbolico (None si no se conoce)."""
    if isinstance(valor, Constante):
        if valor.valor is _DESCONOCIDO:
            return None
        return "c:" + _clave_de_constante(valor.valor)
    if isinstance(valor, Opa):
        return valor.clave or None
    return None


def _mismo_valor(izq: Valor, der: Valor) -> bool:
    """True si ambos valores tienen la misma identidad semantica."""
    if izq is der:
        return True
    identidad_izq = _identidad(izq)
    identidad_der = _identidad(der)
    return (
        identidad_izq is not None
        and identidad_der is not None
        and identidad_izq == identidad_der
    )


def _mismo_mapa(izq: Mapa, der: Mapa) -> bool:
    """True si dos mapas coinciden clave y valor en la misma posicion."""
    if len(izq.entradas) != len(der.entradas):
        return False
    for (clave_izq, valor_izq), (clave_der, valor_der) in zip(
        izq.entradas, der.entradas
    ):
        if not _mismo_valor(clave_izq, clave_der):
            return False
        if not _mismo_valor(valor_izq, valor_der):
            return False
    return True


def _resultado_de_identidad(op: ast.cmpop) -> bool | None:
    """Verdad de comparar dos valores con la misma identidad semantica."""
    if isinstance(op, (ast.Eq, ast.LtE, ast.GtE, ast.Is)):
        return True
    if isinstance(op, (ast.NotEq, ast.Lt, ast.Gt, ast.IsNot)):
        return False
    return None


def _pertenencia(izq: Valor, der: Valor) -> bool | None:
    """True si 'izq' esta en la coleccion 'der' (None si no se puede decidir)."""
    if isinstance(der, Secuencia):
        for elemento in der.elementos:
            if _mismo_valor(izq, elemento):
                return True
        return None
    if isinstance(der, Mapa):
        for clave, _ in der.entradas:
            if _mismo_valor(izq, clave):
                return True
        return None
    if isinstance(der, Constante) and isinstance(
        der.valor, (list, tuple, set, frozenset)
    ):
        for item in der.valor:
            if _mismo_valor(izq, _constante(item)):
                return True
        return None
    return None


def _evaluar_llamada(
    node: ast.Call,
    env: dict[str, Valor],
    centinela: str,
) -> Valor:
    """Evalua una llamada: whitelist de builtins puros, resto opaco."""
    func = node.func
    nombre = ""
    if isinstance(func, ast.Name):
        nombre = func.id
    elif isinstance(func, ast.Attribute):
        nombre = func.attr

    argumentos = _evaluar_argumentos(node, env, centinela)

    if isinstance(func, ast.Name):
        if nombre == "isinstance":
            if len(argumentos) != 2:
                return _indeterminado()
            if _menciona_object(node.args[1]):
                # Todo objeto es instancia de object: siempre True.
                return _constante(True)
            return _indeterminado()
        if nombre in _BUILTINS_OPACOS:
            return _indeterminado()
        if nombre == "len":
            if len(argumentos) != 1:
                return _indeterminado()
            longitud = _longitud_de(argumentos[0])
            return _constante(longitud) if longitud is not None else _indeterminado()
        if nombre == "bool":
            if len(argumentos) != 1:
                return _indeterminado()
            valor = verdad(argumentos[0])
            return _constante(valor) if valor is not None else _indeterminado()
        if nombre in ("any", "all"):
            if len(argumentos) != 1:
                return _indeterminado()
            elementos = _elementos_de(argumentos[0])
            if elementos is None:
                return _indeterminado()
            return _agregar(elementos, nombre == "any")
        if nombre in ("sorted", "list", "tuple", "set"):
            if len(argumentos) != 1:
                return _indeterminado()
            elementos = _elementos_de(argumentos[0])
            if elementos is None:
                return _indeterminado()
            return _secuencia(list(elementos))
        if nombre == "dict":
            if len(argumentos) != 1:
                return _indeterminado()
            argumento = argumentos[0]
            if isinstance(argumento, Mapa):
                return argumento
            if isinstance(argumento, Constante) and isinstance(argumento.valor, dict):
                return Mapa(
                    tuple(
                        (_constante(clave), _constante(valor))
                        for clave, valor in argumento.valor.items()
                    )
                )
            if isinstance(argumento, Secuencia):
                entradas: list[tuple[Valor, Valor]] = []
                for elemento in argumento.elementos:
                    if not isinstance(elemento, Secuencia) or len(elemento.elementos) != 2:
                        return _indeterminado()
                    entradas.append((elemento.elementos[0], elemento.elementos[1]))
                return Mapa(tuple(entradas))
            return _indeterminado()
        if nombre == "str":
            if len(argumentos) != 1:
                return _indeterminado()
            if isinstance(argumentos[0], Constante):
                try:
                    return _constante(str(argumentos[0].valor))
                except (TypeError, ValueError, OverflowError):
                    return _indeterminado()
            # str(x) es un texto que puede estar vacio: verdad indeterminada.
            return Cadena(puede_vacia=True)
        if nombre == "repr":
            if len(argumentos) != 1:
                return _indeterminado()
            # repr(x) siempre devuelve una cadena no vacia.
            return Cadena(puede_vacia=False)
        if nombre in ("abs", "round", "int", "float"):
            if len(argumentos) != 1 or not isinstance(argumentos[0], Constante):
                return _indeterminado()
            try:
                return _constante(getattr(builtins, nombre)(argumentos[0].valor))
            except (TypeError, ValueError, OverflowError):
                return _indeterminado()
        if nombre in _BUILTINS_PUROS:
            # Builtin puro todavia sin modelo exacto: no se puede decidir.
            return _indeterminado()

    # Llamada no modelada: su resultado es opaco (puede ser None).
    return Opa(
        existe=False,
        centinela=centinela,
        clave=_clave_de_llamada(node, env, centinela),
        llamada=True,
    )


def _comparar(izq: Valor, op: ast.cmpop, der: Valor) -> bool | None:
    """Compara dos valores simbolicos: None si no se puede decidir."""
    if isinstance(izq, Indeterminado) or isinstance(der, Indeterminado):
        return None
    if isinstance(izq, Ambiguo) or isinstance(der, Ambiguo):
        # Un valor ambiguo no depende del valor de la llamada: no acredita.
        return not isinstance(
            op, (ast.NotEq, ast.NotIn, ast.Lt, ast.Gt, ast.IsNot)
        )
    if isinstance(izq, Cadena) or isinstance(der, Cadena):
        # Texto de contenido desconocido: la comparacion no se puede decidir.
        return None
    izquierda_es_none = isinstance(izq, Constante) and izq.valor is None
    derecha_es_none = isinstance(der, Constante) and der.valor is None
    if isinstance(op, (ast.Is, ast.IsNot)) and (
        izquierda_es_none or derecha_es_none
    ):
        otro = der if izquierda_es_none else izq
        if isinstance(otro, Opa):
            if not otro.existe:
                # El resultado de una llamada puede ser None: no se decide.
                return None
            return isinstance(op, ast.IsNot)
    if isinstance(izq, Constante) and isinstance(der, Constante):
        if izq.valor is _DESCONOCIDO or der.valor is _DESCONOCIDO:
            return None
        try:
            if isinstance(op, ast.Eq):
                return bool(izq.valor == der.valor)
            if isinstance(op, ast.NotEq):
                return bool(izq.valor != der.valor)
            if isinstance(op, ast.Is):
                return bool(izq.valor is der.valor)
            if isinstance(op, ast.IsNot):
                return bool(izq.valor is not der.valor)
            if isinstance(op, ast.In):
                return bool(izq.valor in der.valor)
            if isinstance(op, ast.NotIn):
                return bool(izq.valor not in der.valor)
            if isinstance(op, ast.Lt):
                return bool(izq.valor < der.valor)
            if isinstance(op, ast.LtE):
                return bool(izq.valor <= der.valor)
            if isinstance(op, ast.Gt):
                return bool(izq.valor > der.valor)
            if isinstance(op, ast.GtE):
                return bool(izq.valor >= der.valor)
        except TypeError:
            return None
    if isinstance(op, (ast.In, ast.NotIn)):
        pertenencia = _pertenencia(izq, der)
        if pertenencia is None:
            return None
        return pertenencia if isinstance(op, ast.In) else not pertenencia
    if _mismo_valor(izq, der):
        # Misma identidad semantica: la verdad es constante.
        return _resultado_de_identidad(op)
    if isinstance(izq, Secuencia) and isinstance(der, Secuencia):
        if len(izq.elementos) != len(der.elementos):
            return None
        if all(
            _mismo_valor(uno, otro)
            for uno, otro in zip(izq.elementos, der.elementos)
        ):
            return _resultado_de_identidad(op)
        return None
    if isinstance(izq, Mapa) and isinstance(der, Mapa):
        if _mismo_mapa(izq, der):
            return _resultado_de_identidad(op)
        return None
    return None


def _recortar(
    elementos: tuple[Valor, ...],
    node: ast.Slice,
    env: dict[str, Valor],
    centinela: str,
) -> tuple[Valor, ...]:
    """Aplica un slice con limites constantes (o None)."""

    def limite(expresion: ast.expr | None) -> int | None:
        if expresion is None:
            return None
        valor = _evaluar(expresion, env, centinela)
        if isinstance(valor, Constante) and isinstance(valor.valor, int):
            return int(valor.valor)
        raise ValueError("limite no determinable")

    inicio = limite(node.lower)
    fin = limite(node.upper)
    paso = limite(node.step)
    if paso == 0:
        raise ValueError("slice con paso cero")
    if inicio is None:
        inicio = 0 if (paso or 1) > 0 else -1
    if fin is None:
        fin = len(elementos) if (paso or 1) > 0 else -1
    return tuple(elementos[inicio:fin:paso])


def _evaluar(node: ast.AST, env: dict[str, Valor], centinela: str) -> Valor:
    """Evalua una expresion a un valor simbolico."""
    if isinstance(node, ast.Constant):
        return _constante(node.value)
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        # Un nombre no ligado sigue siendo el MISMO objeto en ambos lados.
        return Opa(existe=True, centinela=centinela, clave=f"name:{node.id}")
    if isinstance(node, ast.Attribute):
        base = _evaluar(node.value, env, centinela)
        if isinstance(base, Opa) and base.existe:
            # Un atributo de un objeto existente: valor desconocido.
            return Opa(
                existe=False,
                centinela=centinela,
                clave=f"attr:{ast.dump(node)}",
            )
        return _indeterminado()
    if isinstance(node, ast.Call):
        return _evaluar_llamada(node, env, centinela)
    if isinstance(node, ast.BinOp):
        izquierda = _evaluar(node.left, env, centinela)
        derecha = _evaluar(node.right, env, centinela)
        if isinstance(node.op, ast.Add):
            if (
                isinstance(izquierda, Constante)
                and isinstance(izquierda.valor, str)
                and isinstance(derecha, Constante)
                and isinstance(derecha.valor, str)
            ):
                return _constante(izquierda.valor + derecha.valor)
            if (_es_texto_no_vacio(izquierda) and _es_texto(derecha)) or (
                _es_texto_no_vacio(derecha) and _es_texto(izquierda)
            ):
                # Un fragmento constante no vacio garantiza un texto no vacio.
                return Cadena(puede_vacia=False)
        if _es_numero(izquierda) and _es_numero(derecha):
            try:
                return _constante(
                    _OPERADORES[type(node.op)](izquierda.valor, derecha.valor)
                )
            except (
                KeyError,
                TypeError,
                ValueError,
                ZeroDivisionError,
                OverflowError,
            ):
                return _indeterminado()
        return _indeterminado()
    if isinstance(node, ast.JoinedStr):
        fragmentos: list[str] = []
        dinamico = False
        for parte in node.values:
            if isinstance(parte, ast.Constant) and isinstance(parte.value, str):
                fragmentos.append(parte.value)
            else:
                dinamico = True
        if not dinamico:
            return _constante("".join(fragmentos))
        if any(fragmento != "" for fragmento in fragmentos):
            # Un fragmento constante no vacio garantiza un texto no vacio.
            return Cadena(puede_vacia=False)
        return Cadena(puede_vacia=True)
    if isinstance(node, ast.Compare):
        # Cadena de comparaciones: Python evalua 'a == b == c' como
        # '(a == b) and (b == c)'. Cada paso compara contra el operando
        # anterior, no contra el resultado booleano del paso anterior.
        izquierda = _evaluar(node.left, env, centinela)
        hubo_indeterminado = False
        for op, comparador in zip(node.ops, node.comparators):
            derecha = _evaluar(comparador, env, centinela)
            resultado = _comparar(izquierda, op, derecha)
            if resultado is False:
                # Una cadena con algun False es False en Python.
                return _constante(False)
            if resultado is None:
                hubo_indeterminado = True
            izquierda = derecha
        if hubo_indeterminado:
            return _indeterminado()
        return _constante(True)
    if isinstance(node, ast.BoolOp):
        es_or = isinstance(node.op, ast.Or)
        for valor in node.values:
            resultado = _evaluar(valor, env, centinela)
            decision = verdad(resultado)
            if es_or and decision is True:
                return _constante(True)
            if not es_or and decision is False:
                return _constante(False)
            if decision is None:
                return _indeterminado()
        return _constante(not es_or)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        decision = verdad(_evaluar(node.operand, env, centinela))
        return _constante(not decision) if decision is not None else _indeterminado()
    if isinstance(node, ast.IfExp):
        decision = verdad(_evaluar(node.test, env, centinela))
        if decision is None:
            return _indeterminado()
        return _evaluar(node.body if decision else node.orelse, env, centinela)
    if isinstance(node, ast.Subscript):
        contenedor = _evaluar(node.value, env, centinela)
        if isinstance(node.slice, ast.Slice):
            if not isinstance(contenedor, Secuencia):
                return _indeterminado()
            try:
                elementos = _recortar(contenedor.elementos, node.slice, env, centinela)
            except ValueError:
                return _indeterminado()
            return _secuencia(list(elementos))
        indice = _evaluar(node.slice, env, centinela)
        if isinstance(contenedor, Secuencia):
            if not isinstance(indice, Constante) or not isinstance(indice.valor, int):
                return _indeterminado()
            if isinstance(indice.valor, bool):
                return _indeterminado()
            posicion = int(indice.valor)
            if -len(contenedor.elementos) <= posicion < len(contenedor.elementos):
                return contenedor.elementos[posicion]
            return _indeterminado()
        if isinstance(contenedor, Mapa):
            if not isinstance(indice, Constante):
                return _indeterminado()
            for clave, valor in contenedor.entradas:
                if isinstance(clave, Constante) and clave.valor == indice.valor:
                    return valor
            return _indeterminado()
        return _indeterminado()
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        elementos: list[Valor] = []
        for elemento in node.elts:
            if isinstance(elemento, ast.Starred):
                valor = _evaluar(elemento.value, env, centinela)
                internos = _elementos_de(valor)
                if internos is None:
                    return _indeterminado()
                elementos.extend(internos)
                continue
            elementos.append(_evaluar(elemento, env, centinela))
        return _secuencia(elementos)
    if isinstance(node, ast.Dict):
        entradas: list[tuple[Valor, Valor]] = []
        for clave, valor in zip(node.keys, node.values):
            if clave is None:
                return _indeterminado()
            entradas.append(
                (_evaluar(clave, env, centinela), _evaluar(valor, env, centinela))
            )
        return Mapa(tuple(entradas))
    if isinstance(node, ast.Lambda):
        return Opa(existe=True, centinela=centinela)
    if isinstance(node, ast.NamedExpr):
        valor = _evaluar(node.value, env, centinela)
        env[node.target.id] = valor
        return valor
    return _indeterminado()


def identidad_de(valor: Valor) -> str | None:
    """Identidad canonica de un valor simbolico (None si no se conoce)."""
    return _identidad(valor)


def evaluar_expresion(
    node: ast.AST,
    env: dict[str, Valor] | None = None,
    centinela: str = "S1",
) -> Valor:
    """Valor simbolico de una expresion (para seguir el flujo de los datos)."""
    return _evaluar(node, dict(env or {}), centinela)


def verdad_con_centinela(
    test: ast.AST,
    env: dict[str, Valor],
    centinela: str,
) -> bool | None:
    """Verdad del assert con un centinela dado (None si no se puede decidir)."""
    return verdad(_evaluar(test, env, centinela))


def assert_depende_del_resultado(
    test: ast.AST,
    env: dict[str, Valor] | None = None,
) -> bool:
    """True si la verdad del assert depende del resultado de una llamada.

    Se evalua con DOS centinelas opacos distintos. Si la verdad es decidible
    e identica con ambos, el assert no depende del resultado (es trivial). Si
    cambia, o si no se puede decidir porque el resultado fluye a una operacion
    opaca (comparacion, atributo, llamada externa), el assert SI depende: puede
    fallar cuando la unidad bajo prueba cambie.
    """
    contexto = dict(env or {})
    verdad_s1 = verdad_con_centinela(test, contexto, "S1")
    verdad_s2 = verdad_con_centinela(test, dict(contexto), "S2")
    if verdad_s1 is None or verdad_s2 is None:
        return True
    return verdad_s1 != verdad_s2
