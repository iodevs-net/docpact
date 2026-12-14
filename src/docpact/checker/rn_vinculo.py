"""Dependencias reales del proyecto para acreditar vinculos de trazabilidad RN.

Importar CUALQUIER simbolo de un paquete NO acredita una regla de negocio.
Este indice responde preguntas concretas y verificables en el codigo:

1. En QUE archivo vive el simbolo que una prueba importa y ejercita (puede
   ser un reexport dinamico: el simbolo se define en otro modulo).
2. Que modulos importa cada archivo del proyecto.
3. Que funciones invoca cada funcion (call-chain real).

Con eso se puede exigir una RELACION REAL entre lo declarado y lo ejercido:
el simbolo importado y ejercido por la prueba tiene que estar unido a la
unidad declarada por una cadena de llamadas (no solo por un import), y el
archivo declarado para la RN tiene que depender del modulo donde vive ese
simbolo.

CONTRATO:
input:
  project_root: Path — Raiz del proyecto a indexar.
output:
  IndiceProyecto — simbolos definidos, imports y llamadas por archivo.
side_effects: ninguno
"""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType

from docpact.checker.contract_index import ImportResolver

# Directorios que nunca se escanean (ruido, dependencias, artefactos).
_EXCLUDE_DIRS = frozenset({
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    ".git",
    "migrations",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "site-packages",
    "staticfiles",
})

# Prefijos de carpeta que no forman parte del nombre del modulo.
PREFIJOS_GENERICOS = frozenset({"src", "lib"})

# Contenedores genericos: su raiz no identifica un paquete del proyecto.
CONTENEDORES_GENERICOS = frozenset({"src", "tests", "lib", "pkg"})

# Definiciones de nivel de modulo (columna 0): funciones y clases publicas.
_DEFINICION = re.compile(
    r"^(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)",
    re.MULTILINE,
)

# Tope de nodos visitados al seguir una cadena de llamadas.
_MAX_NODOS = 200


def modulos_de_ruta(ruta: PurePosixPath) -> set[str]:
    """Modulos que representa un archivo ('src/app.py' -> 'app')."""
    partes = [parte for parte in ruta.parts if parte not in (".", "")]
    while partes and partes[0] in PREFIJOS_GENERICOS:
        partes.pop(0)
    if not partes:
        return set()
    if partes[-1] == "__init__.py":
        partes.pop()
        if not partes:
            return set()
        nombre = partes[-1]
    else:
        nombre = PurePosixPath(partes[-1]).stem
    modulos = {nombre}
    if len(partes) > 1:
        modulos.add(".".join(partes[:-1] + [nombre]))
    return modulos


def paquete_de_ruta(ruta: PurePosixPath) -> str:
    """Paquete raiz de un archivo ('' si no es un paquete del proyecto)."""
    partes = [parte for parte in ruta.parts if parte not in (".", "")]
    while partes and partes[0] in PREFIJOS_GENERICOS:
        partes.pop(0)
    if len(partes) < 2:
        return ""
    raiz = partes[0]
    if raiz in CONTENEDORES_GENERICOS:
        return ""
    return raiz


def _archivos_python(project_root: Path) -> Iterator[Path]:
    """Recorre los .py del proyecto saltando los directorios excluidos."""
    for raiz, directorios, archivos in os.walk(project_root):
        directorios[:] = [d for d in directorios if d not in _EXCLUDE_DIRS]
        for nombre in archivos:
            if nombre.endswith(".py"):
                yield Path(raiz) / nombre


def _ruta_relativa(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _simbolos_de_nivel_modulo(fuente: str) -> frozenset[str]:
    """Nombres definidos a nivel de modulo (heuristica textual, se confirma con AST)."""
    return frozenset(m.group(1) for m in _DEFINICION.finditer(fuente))


def _modulos_de_imports(valores: Iterable[str]) -> frozenset[str]:
    """Modulos referenciados por un archivo a partir de sus imports resueltos."""
    modulos: set[str] = set()
    for valor in valores:
        if not valor:
            continue
        modulos.add(valor)
        if "." in valor:
            modulos.add(valor.rsplit(".", 1)[0])
    return frozenset(modulos)


def _nombres_llamados(nodo: ast.AST) -> set[str]:
    """Nombres de las funciones invocadas dentro de un nodo (llamadas simples)."""
    nombres: set[str] = set()
    for sub in ast.walk(nodo):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
            nombres.add(sub.func.id)
    return nombres


@dataclass(frozen=True)
class IndiceProyecto:
    """Simbolos definidos, imports y llamadas por archivo del proyecto."""

    project_root: Path
    definidores: Mapping[str, frozenset[str]]
    archivos_proyecto: tuple[str, ...] = ()
    _importes: dict[str, frozenset[str]] = field(default_factory=dict, compare=False)
    _alias_por_archivo: dict[str, Mapping[str, str]] = field(
        default_factory=dict, compare=False
    )
    _arboles: dict[str, ast.Module | None] = field(default_factory=dict, compare=False)
    _invocaciones: dict[tuple[str, str], frozenset[str]] = field(
        default_factory=dict, compare=False
    )
    _modulos_cache: dict[str, tuple[str, ...]] = field(default_factory=dict, compare=False)

    def definidor_de(self, simbolo: str, modulo: str = "") -> str | None:
        """Archivo que define el simbolo a nivel de modulo (None si es ambiguo).

        'modulo' es el modulo desde el que la prueba importa el simbolo: sirve
        para desambiguar cuando el nombre existe en mas de un archivo.
        """
        candidatos = self.definidores.get(simbolo)
        if not candidatos:
            return None
        ordenados = sorted(candidatos)
        if len(ordenados) > 1 and modulo:
            filtrados = [
                archivo
                for archivo in ordenados
                if self._representa_modulo(archivo, modulo)
            ]
            if len(filtrados) == 1:
                return filtrados[0]
        confirmados = [
            archivo
            for archivo in ordenados
            if self._define_en_modulo(archivo, simbolo)
        ]
        if len(confirmados) == 1:
            return confirmados[0]
        return None

    def modulos_del_definidor(self, archivo: str) -> frozenset[str]:
        """Modulos que representa el archivo que define el simbolo."""
        return frozenset(modulos_de_ruta(PurePosixPath(archivo)))

    def modulos_importados(self, ruta: str) -> frozenset[str]:
        """Modulos que importa el archivo (o el __init__.py del paquete)."""
        for clave in self._claves_de(ruta):
            if clave in self._importes:
                return self._importes[clave]
        modulos: frozenset[str] = frozenset()
        for clave in self._claves_de(ruta):
            modulos = self._calcular_importes(clave)
            if modulos:
                break
        for clave in self._claves_de(ruta):
            self._importes.setdefault(clave, modulos)
        return modulos

    def depende_de(self, ruta: str, modulos: Iterable[str]) -> bool:
        """True si el archivo (o su paquete) importa alguno de esos modulos."""
        importados = self.modulos_importados(ruta)
        for objetivo in modulos:
            for importado in importados:
                if importado == objetivo or importado.startswith(objetivo + "."):
                    return True
        return False

    def archivos_de_modulo(self, modulo: str) -> tuple[str, ...]:
        """Archivos del proyecto que pertenecen al modulo (o a un submodulo)."""
        if not modulo:
            return ()
        if modulo in self._modulos_cache:
            return self._modulos_cache[modulo]
        prefijo = modulo + "."
        resultado = tuple(
            archivo
            for archivo in self.archivos_proyecto
            if any(
                propio == modulo or propio.startswith(prefijo)
                for propio in modulos_de_ruta(PurePosixPath(archivo))
            )
        )
        self._modulos_cache[modulo] = resultado
        return resultado

    def archivos_de_ruta(self, ruta: str) -> tuple[str, ...]:
        """Archivos que representa una ruta declarada por el proyecto.

        Una ruta como 'soporte/models.py' puede nombrar un modulo O el
        paquete homonimo ('soporte/models/'). Se devuelven ambos: el
        archivo y los archivos del directorio homonimo.
        """
        if ruta in self._modulos_cache:
            return self._modulos_cache[ruta]
        archivos: list[str] = []
        if (self.project_root / ruta).is_file():
            archivos.append(ruta)
        directorio = ruta.removesuffix(".py")
        prefijo = directorio + "/"
        for archivo in self.archivos_proyecto:
            if archivo.startswith(prefijo) and archivo not in archivos:
                archivos.append(archivo)
        resultado = tuple(archivos)
        self._modulos_cache[ruta] = resultado
        return resultado

    def invocaciones_de(self, archivo: str, funcion: str) -> frozenset[str]:
        """Nombres de funciones que 'funcion' invoca dentro de 'archivo'."""
        clave = (archivo, funcion)
        if clave in self._invocaciones:
            return self._invocaciones[clave]
        nombres: set[str] = set()
        arbol = self._arbol(archivo)
        if arbol is not None:
            for nodo in ast.walk(arbol):
                if (
                    isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and nodo.name == funcion
                ):
                    nombres |= _nombres_llamados(nodo)
                    break
        resultado = frozenset(nombres)
        self._invocaciones[clave] = resultado
        return resultado

    def invocaciones_de_modulo(self, archivo: str) -> frozenset[str]:
        """Nombres de funciones invocadas en cualquier punto del archivo."""
        arbol = self._arbol(archivo)
        if arbol is None:
            return frozenset()
        return frozenset(_nombres_llamados(arbol))

    def destino_de(self, archivo: str, nombre: str) -> tuple[str, str] | None:
        """(archivo, funcion) a los que apunta un nombre llamado desde 'archivo'."""
        modulo = self._alias_por_archivo.get(archivo, {}).get(nombre)
        if modulo:
            for destino in self.archivos_de_modulo(modulo):
                if nombre in self.definidores.get(nombre, frozenset()):
                    return (destino, nombre)
        definiciones = self.definidores.get(nombre)
        if definiciones and len(definiciones) == 1:
            return (next(iter(definiciones)), nombre)
        return None

    def invoca_en_transito(
        self,
        archivo: str,
        funcion: str,
        objetivos: Iterable[str],
    ) -> bool:
        """True si desde (archivo, funcion) se invoca alguna funcion de 'objetivos'."""
        objetivos = set(objetivos)
        pendientes = [(archivo, funcion)]
        visitados: set[tuple[str, str]] = set()
        while pendientes and len(visitados) < _MAX_NODOS:
            actual = pendientes.pop()
            if actual in visitados:
                continue
            visitados.add(actual)
            for nombre in self.invocaciones_de(*actual):
                if nombre in objetivos:
                    return True
                destino = self.destino_de(actual[0], nombre)
                if destino is not None:
                    pendientes.append(destino)
        return False

    def alcanza_simbolo(self, archivo: str, simbolo: str) -> bool:
        """True si el archivo, o los modulos que importa, invocan 'simbolo'.

        Es el call-chain desde un archivo declarado: el archivo puede no
        invocar el simbolo directamente (p.ej. lo delega a un modelo), pero
        el modulo del que depende si lo invoca.
        """
        if simbolo in self.invocaciones_de_modulo(archivo):
            return True
        for modulo in self.modulos_importados(archivo):
            for destino in self.archivos_de_modulo(modulo):
                if destino == archivo:
                    continue
                if simbolo in self.invocaciones_de_modulo(destino):
                    return True
        return False

    def _claves_de(self, ruta: str) -> tuple[str, ...]:
        return (ruta, (PurePosixPath(ruta) / "__init__.py").as_posix())

    def _representa_modulo(self, archivo: str, modulo: str) -> bool:
        for propio in modulos_de_ruta(PurePosixPath(archivo)):
            if propio == modulo or modulo.startswith(propio + "."):
                return True
        return False

    def _arbol(self, archivo: str) -> ast.Module | None:
        if archivo in self._arboles:
            return self._arboles[archivo]
        arbol: ast.Module | None = None
        ruta = self.project_root / archivo
        try:
            arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            arbol = None
        self._arboles[archivo] = arbol
        return arbol

    def _define_en_modulo(self, archivo: str, simbolo: str) -> bool:
        arbol = self._arbol(archivo)
        if arbol is None:
            return False
        for nodo in arbol.body:
            if (
                isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and nodo.name == simbolo
            ):
                return True
        return False

    def _calcular_importes(self, clave: str) -> frozenset[str]:
        ruta = self.project_root / clave
        if not ruta.is_file():
            return frozenset()
        try:
            arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            return frozenset()
        resolver = ImportResolver(ruta, self.project_root)
        resolver.visit(arbol)
        alias: dict[str, str] = {}
        for nombre, valor in resolver.imports.items():
            if "." in valor:
                alias[nombre] = valor.rsplit(".", 1)[0]
        self._alias_por_archivo.setdefault(clave, MappingProxyType(alias))
        return _modulos_de_imports(resolver.imports.values())


def construir_indice(project_root: Path) -> IndiceProyecto:
    """Indexa los simbolos de nivel de modulo de todos los .py del proyecto."""
    definidores: dict[str, set[str]] = {}
    archivos: list[str] = []
    for archivo in _archivos_python(project_root):
        try:
            fuente = archivo.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = _ruta_relativa(project_root, archivo)
        archivos.append(rel)
        for simbolo in _simbolos_de_nivel_modulo(fuente):
            definidores.setdefault(simbolo, set()).add(rel)
    return IndiceProyecto(
        project_root=project_root,
        definidores=MappingProxyType(
            {simbolo: frozenset(archivos) for simbolo, archivos in definidores.items()}
        ),
        archivos_proyecto=tuple(sorted(archivos)),
    )
