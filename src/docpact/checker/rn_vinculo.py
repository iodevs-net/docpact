"""Dependencias reales del proyecto para acreditar vinculos de trazabilidad RN.

Importar CUALQUIER simbolo de un paquete NO acredita una regla de negocio.
Este indice responde dos preguntas concretas y verificables en el codigo:

1. En QUE archivo vive el simbolo que una prueba importa y ejercita
   (puede ser un reexport dinamico: el simbolo se define en otro modulo).
2. Que modulos importa cada archivo del proyecto.

Con eso se puede exigir una RELACION REAL entre lo declarado y lo ejercido: el
archivo declarado para la RN depende del modulo donde vive el simbolo
ejercitado (lo importa, aunque sea con un import inline). Eso es muy distinto
de una mencion textual o de compartir paquete.

CONTRATO:
input:
  project_root: Path — Raiz del proyecto a indexar.
output:
  IndiceProyecto — simbolos definidos y modulos importados por archivo.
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


def modulos_de_ruta(ruta: PurePosixPath) -> set[str]:
    """Modulos que representa un archivo ('src/app.py' -> 'app')."""
    partes = [parte for parte in ruta.parts if parte not in (".", "")]
    while partes and partes[0] in PREFIJOS_GENERICOS:
        partes.pop(0)
    if not partes:
        return set()
    modulos = {ruta.stem}
    if len(partes) > 1:
        modulos.add(".".join(partes[:-1] + [ruta.stem]))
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


@dataclass(frozen=True)
class IndiceProyecto:
    """Simbolos definidos y modulos importados por archivo del proyecto."""

    project_root: Path
    definidores: Mapping[str, frozenset[str]]
    _importes: dict[str, frozenset[str]] = field(default_factory=dict, compare=False)
    _arboles: dict[str, ast.Module | None] = field(default_factory=dict, compare=False)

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
        candidatos = (ruta, (PurePosixPath(ruta) / "__init__.py").as_posix())
        for clave in candidatos:
            if clave in self._importes:
                return self._importes[clave]
        modulos: frozenset[str] = frozenset()
        for clave in candidatos:
            modulos = self._calcular_importes(clave)
            if modulos:
                break
        for clave in candidatos:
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
        return _modulos_de_imports(resolver.imports.values())


def construir_indice(project_root: Path) -> IndiceProyecto:
    """Indexa los simbolos de nivel de modulo de todos los .py del proyecto."""
    definidores: dict[str, set[str]] = {}
    for archivo in _archivos_python(project_root):
        try:
            fuente = archivo.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = _ruta_relativa(project_root, archivo)
        for simbolo in _simbolos_de_nivel_modulo(fuente):
            definidores.setdefault(simbolo, set()).add(rel)
    return IndiceProyecto(
        project_root=project_root,
        definidores=MappingProxyType(
            {simbolo: frozenset(archivos) for simbolo, archivos in definidores.items()}
        ),
    )
