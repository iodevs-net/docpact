"""RN Traceability Matrix — cross-references declarations, implementations, and tests.

For each RN in the project, shows:
- Where declared (CONTRATO in code, o catalogo explicito del proyecto)
- Where tested (tests/rn/ files, o test_file declarado en el catalogo)
- Coverage status: FULL | PARTIAL | DECLARED_ONLY | TEST_ONLY | ORPHAN

Reglas de interpretacion:
- FULL significa TRAZABILIDAD (declaracion + prueba real), nunca aprobacion funcional.
- Un nombre de archivo de test es una PISTA, no una autoridad: se resuelve contra
  el catalogo explicito (o las referencias canonicas del propio archivo).
- Las rutas relativas se resuelven siempre contra project_root, nunca contra cwd.
- Evidencia insuficiente (archivo ausente/ilegible, sin funciones test_*, pruebas
  triviales) NUNCA puede producir FULL.

CONTRATO:
input:
  project_root: Path — Raiz del proyecto docpact.
output: dict[str, dict] — Matriz de trazabilidad por RN.
side_effects: ninguno
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from pathlib import Path, PurePosixPath

from docpact.checker.rn_registry import (
    cargar_catalogo_detalle,
    catalogo_existe,
    descripcion_catalogo,
    tokens_rn_id,
)
from docpact.checker.rn_test_checker import (
    AnalisisPrueba,
    analizar_archivo_de_pruebas,
    es_funcion_de_prueba_trivial,
    simbolos_de_importaciones,
    tiene_verificacion_real,
)
from docpact.checker.rn_vinculo import (
    IndiceProyecto,
    construir_indice,
    modulos_de_ruta,
    paquete_de_ruta,
)

# Directorios que nunca se escanean (ruido, dependencias, artefactos).
_EXCLUDE_DIRS = frozenset(
    {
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
    }
)

# Prefijo de los archivos de prueba de RN dentro de tests/rn/.
_TEST_FILE_PATTERN = re.compile(r"^test_rn_(.+)\.py$")

# Referencias a RNs dentro de un archivo (comentarios, docstrings, codigo).
_RN_REFERENCE_PATTERN = re.compile(r"RN-[\w-]+")

# Metodos HTTP que delatan una peticion a la aplicacion.
_METODOS_HTTP = frozenset({"delete", "get", "head", "options", "patch", "post", "put"})

# Raices de un receptor HTTP del proyecto ('client.get', 'self.client.post').
_RAICES_CLIENTE = frozenset({
    "api_client",
    "auth_client",
    "client",
    "http_client",
    "self",
    "test_client",
})

# Funciones que fabrican o invocan la aplicacion bajo prueba.
_FABRICAS_INTEGRACION = frozenset({
    "APIClient",
    "AsyncClient",
    "Client",
    "TestClient",
    "call_command",
    "make_auth_client",
    "override_settings",
})

# Marcas en el nombre del archivo que lo anclan a la aplicacion.
_MARCAS_DE_ANCLA = (
    "command",
    "config",
    "form",
    "middleware",
    "setting",
    "template",
    "url",
    "view",
)

# Extensiones de plantilla.
_EXTENSIONES_PLANTILLA = frozenset({".html", ".j2", ".jinja", ".jinja2", ".tmpl"})

# Stack de la aplicacion web (integracion HTTP).
_STACK_APLICACION = frozenset({"django", "rest_framework"})


class CoverageStatus(Enum):
    """Estado de cobertura de una RN."""

    FULL = "FULL"
    PARTIAL = "PARTIAL"
    DECLARED_ONLY = "DECLARED_ONLY"
    TEST_ONLY = "TEST_ONLY"
    ORPHAN = "ORPHAN"


@dataclass
class RNTraceEntry:
    """Entrada de trazabilidad para una RN."""

    rn_id: str
    status: CoverageStatus
    declarations: list[dict] = field(default_factory=list)
    test_files: list[dict] = field(default_factory=list)
    toml_registered: bool = False


# ── Utilidades de rutas ─────────────────────────────────────────────────────


def _es_excluido(path: Path, root: Path) -> bool:
    """True si alguna parte de la ruta relativa esta en la lista de exclusión."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts
    return any(p in _EXCLUDE_DIRS for p in parts)


def _ruta_relativa(root: Path, path: Path) -> str:
    """Devuelve la ruta relativa a root (posix) o la ruta absoluta si es externa."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _resolver_ruta(root: Path | None, relative: str) -> Path | None:
    """Resuelve una ruta contra root. Devuelve None si no se puede resolver.

    Nunca usa Path.cwd(): las rutas relativas son relativas al project_root.
    """
    candidate = Path(relative)
    if candidate.is_absolute():
        return candidate
    if root is None:
        return None
    return root / candidate


def _leer_fuente(path: Path) -> tuple[str | None, str]:
    """Lee un archivo de texto. Devuelve (contenido, motivo_del_error)."""
    try:
        return path.read_text(encoding="utf-8"), ""
    except FileNotFoundError:
        return None, "el archivo no existe"
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"el archivo no es legible ({type(exc).__name__})"


# ── Fuentes de registro ─────────────────────────────────────────────────────


def _load_toml_registered_rns(project_root: Path) -> dict[str, dict]:
    """Parse docpact.toml for [docpact.rn_patrones] to find registered RNs.

    Returns dict mapping RN-ID to its config spec (e.g. patron, type, archivos).
    """
    toml_path = project_root / "docpact.toml"
    if not toml_path.exists():
        return {}

    try:
        import tomllib  # type: ignore[import-not-found]
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ImportError:
            return {}

    try:
        with open(toml_path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, ValueError):  # TOMLDecodeError hereda de ValueError
        return {}

    docpact_cfg = data.get("docpact", {})
    rn_patrones = docpact_cfg.get("rn_patrones", {})

    result: dict[str, dict] = {}
    for rn_id, cfg in rn_patrones.items():
        if isinstance(cfg, dict):
            result[rn_id] = cfg
        else:
            result[rn_id] = {}
    return result


def _scan_contrato_rn_references(project_root: Path) -> dict[str, list[dict]]:
    """Scan all .py files for 'rn: [RN-XXX]' in docstrings to find CONTRATO declarations.

    Returns dict mapping RN-ID to list of {file, line, function}.
    """
    result: dict[str, list[dict]] = {}

    for py_file in project_root.rglob("*.py"):
        if _es_excluido(py_file, project_root):
            continue

        source, _error = _leer_fuente(py_file)
        if source is None:
            continue

        # Quick pre-filter: skip files with no rn: references at all
        if "rn:" not in source:
            continue

        try:
            tree = ast.parse(source, filename=str(py_file))
        except SyntaxError:
            continue

        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue

            docstring = ast.get_docstring(node)
            if not docstring:
                continue
            if "rn:" not in docstring:
                continue

            # Extract RN IDs from the docstring's rn: line
            for line in docstring.split("\n"):
                stripped = line.strip()
                if not stripped.startswith("rn:"):
                    continue
                # Match rn: [RN-001, RN-002] or rn: RN-001
                ids = re.findall(r"RN-[\w-]+", stripped)
                for rn_id in ids:
                    entry = {
                        "file": _ruta_relativa(project_root, py_file),
                        "line": node.lineno,
                        "function": node.name,
                    }
                    result.setdefault(rn_id, []).append(entry)

    return result


def _resolver_pista_archivo(hint: str, catalogo: dict[str, dict]) -> str | None:
    """Resuelve la pista del nombre de archivo a un ID canonico del catalogo.

    'bit_001' -> 'RN-BIT-001' si el catalogo lo declara. Devuelve None si la
    pista no se puede resolver de forma univoca (nunca inventa IDs).
    """
    if not catalogo:
        return None
    tokens_pista = tokens_rn_id(hint)
    if not tokens_pista:
        return None

    exactas = [
        rn_id
        for rn_id in catalogo
        if tokens_rn_id(rn_id) == tokens_pista
    ]
    if len(exactas) == 1:
        return exactas[0]
    if exactas:
        return None

    # Prefijo: 'hor_003' podria ser 'RN-HOR-003' si es unico.
    prefijas = [
        rn_id
        for rn_id in catalogo
        if len(tokens_rn_id(rn_id)) > len(tokens_pista)
        and tokens_rn_id(rn_id)[: len(tokens_pista)] == tokens_pista
    ]
    if len(prefijas) == 1:
        return prefijas[0]
    return None


def _scan_test_files(
    project_root: Path,
    catalogo: dict[str, dict] | None = None,
) -> dict[str, list[dict]]:
    """Scan de archivos de prueba de RN del proyecto.

    Cubre dos fuentes:
    1. tests/rn/test_rn_*.py (pista por nombre de archivo)
    2. test_file declarado en el catalogo explicito (puede vivir fuera de tests/rn/)

    Returns dict mapping RN-ID to list of {file, functions, exists, readable}.
    """
    catalogo = catalogo or {}
    result: dict[str, list[dict]] = {}

    candidatos: dict[str, Path] = {}

    rn_dir = project_root / "tests" / "rn"
    if rn_dir.is_dir():
        for test_file in sorted(rn_dir.glob("test_rn_*.py")):
            candidatos[_ruta_relativa(project_root, test_file)] = test_file

    # test_file declarado en el catalogo explicito (puede no existir en disco:
    # esa ausencia es evidencia insuficiente, no cobertura).
    catalogo_por_test_file: dict[str, list[str]] = {}
    for rn_id, entry in catalogo.items():
        test_file = str(entry.get("test_file") or "")
        if not test_file:
            continue
        declared = _resolver_ruta(project_root, test_file)
        if declared is None:
            continue
        key = _ruta_relativa(project_root, declared)
        catalogo_por_test_file.setdefault(key, []).append(rn_id)
        candidatos.setdefault(key, declared)

    for rel, path in sorted(candidatos.items()):
        existe = path.is_file()
        source, _error = _leer_fuente(path) if existe else (None, "el archivo no existe")
        legible = source is not None
        funciones = _extract_test_functions(source) if legible else []

        rn_ids: set[str] = set()
        refs_inline = set(_RN_REFERENCE_PATTERN.findall(source or ""))

        # (a) catalogo explicito: test_file declarado para esa RN
        rn_ids.update(catalogo_por_test_file.get(rel, []))

        # (b) nombre del archivo: es una PISTA, no una autoridad
        match = _TEST_FILE_PATTERN.match(Path(rel).name)
        if match:
            hint = match.group(1)
            resuelta = _resolver_pista_archivo(hint, catalogo)
            if resuelta:
                rn_ids.add(resuelta)
            elif not catalogo:
                # Sin catalogo la pista se usa solo si el archivo no contiene
                # ya un ID canonico equivalente (mismos tokens): evita claves
                # espurias como 'RN-bit_001' junto a 'RN-BIT-001'.
                tokens_pista = tokens_rn_id(hint)
                equivalente = any(
                    tokens_rn_id(ref) == tokens_pista for ref in refs_inline
                )
                if not equivalente:
                    rn_ids.add(f"RN-{hint}")

        # (c) referencias canonicas dentro del propio archivo
        for ref in refs_inline:
            if catalogo:
                # Con catalogo, solo cuentan los IDs declarados en el.
                if ref in catalogo:
                    rn_ids.add(ref)
            else:
                rn_ids.add(ref)

        for rn_id in sorted(rn_ids):
            result.setdefault(rn_id, []).append(
                {
                    "file": rel,
                    "functions": funciones,
                    "exists": existe,
                    "readable": legible,
                }
            )

    return result


def _extraer_comentarios(source: str) -> list[tuple[int, str]]:
    """Extrae (linea, texto) de los comentarios del código."""
    comentarios: list[tuple[int, str]] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                comentarios.append((tok.start[0], tok.string))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return comentarios
    return comentarios


def _rangos_de_funciones(source: str) -> list[tuple[int, int, str]]:
    """Extrae (inicio, fin, nombre) de cada funcion definida en el código."""
    rangos: list[tuple[int, int, str]] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return rangos
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fin = getattr(node, "end_lineno", None) or node.lineno
            rangos.append((node.lineno, fin, node.name))
    return rangos


def _funcion_en_linea(
    rangos: list[tuple[int, int, str]],
    linea: int,
) -> str:
    """Nombre de la funcion mas interna que contiene la linea (o "")."""
    candidatos = [r for r in rangos if r[0] <= linea <= r[1]]
    if not candidatos:
        return ""
    return min(candidatos, key=lambda r: r[1] - r[0])[2]


def _scan_marker_references(
    project_root: Path,
    known_ids: set[str],
) -> dict[str, list[dict]]:
    """Escanea marcadores '# RN-XXX' en comentarios del código.

    Solo se consideran los RN IDs conocidos por el proyecto (catálogo
    explícito, docpact.toml o CONTRATOs): un comentario suelto no crea
    reglas nuevas, solo aporta evidencia de declaración para reglas que ya
    existen. Un marcador nunca implica cobertura: la prueba sigue siendo
    obligatoria para alcanzar FULL.
    """
    result: dict[str, list[dict]] = {}
    if not known_ids:
        return result

    for py_file in project_root.rglob("*.py"):
        if _es_excluido(py_file, project_root):
            continue

        source, _error = _leer_fuente(py_file)
        if source is None or "RN-" not in source:
            continue

        if not any("#" in linea and "RN-" in linea for linea in source.splitlines()):
            continue
        ids_en_archivo = set(_RN_REFERENCE_PATTERN.findall(source)) & known_ids
        if not ids_en_archivo:
            continue

        rangos = _rangos_de_funciones(source)
        rel = _ruta_relativa(project_root, py_file)
        for linea, texto in _extraer_comentarios(source):
            for rn_id in set(_RN_REFERENCE_PATTERN.findall(texto)) & known_ids:
                result.setdefault(rn_id, []).append(
                    {
                        "file": rel,
                        "line": linea,
                        "function": _funcion_en_linea(rangos, linea),
                        "source": "marcador",
                    }
                )

    return result


def _catalog_declarations(
    project_root: Path,
    catalogo: dict[str, dict],
) -> dict[str, list[dict]]:
    """Declaraciones derivadas del catalogo explicito (archivos implementadores)."""
    decls: dict[str, list[dict]] = {}
    for rn_id, entry in catalogo.items():
        for rel_file in entry.get("files", []):
            path = _resolver_ruta(project_root, str(rel_file))
            if path is None or not path.is_file():
                continue
            decls.setdefault(rn_id, []).append(
                {
                    "file": _ruta_relativa(project_root, path),
                    "line": 0,
                    "function": "",
                    "source": "catalogo",
                }
            )
    return decls


def _extract_test_functions(source: str) -> list[str]:
    """Extract test function names from source code."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    functions = []
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef)
        ) and node.name.startswith("test_"):
            functions.append(node.name)
    return functions


@dataclass(frozen=True)
class _UnidadDeclarada:
    """Simbolos, modulos, archivos y paquetes declarados para una RN."""

    functions: frozenset[str] = frozenset()
    modules: frozenset[str] = frozenset()
    files: frozenset[str] = frozenset()
    packages: frozenset[str] = frozenset()
    funciones_por_modulo: tuple[tuple[str, frozenset[str]], ...] = ()

    @property
    def declara_archivos(self) -> bool:
        """True si la RN declara archivos de codigo concretos."""
        return bool(self.files)

    def funciones_de(self, modulo: str) -> frozenset[str]:
        """Funciones declaradas en ese modulo concreto (no en otro)."""
        for nombre, funciones in self.funciones_por_modulo:
            if nombre == modulo:
                return funciones
        return frozenset()


def _unidad_declarada(declarations: list[dict]) -> _UnidadDeclarada:
    """Extrae de las declaraciones los simbolos y archivos de la RN.

    'functions' excluye los dunders. 'modules' quita el prefijo 'src/'
    (src/app.py -> 'app'; soporte/services/horas.py -> 'soporte.services.horas'
    y 'horas'). 'files' son las rutas relativas y sus nombres de archivo.
    'packages' son los paquetes raiz, excluidos los contenedores genericos.
    'funciones_por_modulo' dice que funcion declara cada modulo: sin eso no
    se puede distinguir 'from app import validar' (la unidad declarada) de
    'from app import otra_en_mismo_modulo' (un simbolo cualquiera).
    """
    functions: set[str] = set()
    modules: set[str] = set()
    files: set[str] = set()
    packages: set[str] = set()
    por_modulo: dict[str, set[str]] = {}

    for declaration in declarations:
        funcion = str(declaration.get("function") or "").strip()
        archivo = str(declaration.get("file") or "").strip()

        if not archivo:
            if funcion and not funcion.startswith("__"):
                functions.add(funcion)
            continue

        ruta = PurePosixPath(archivo)
        files.add(ruta.as_posix())
        files.add(ruta.name)

        modulos_de_archivo = modulos_de_ruta(ruta)
        if not modulos_de_archivo:
            continue
        modules |= modulos_de_archivo
        paquete = paquete_de_ruta(ruta)
        if paquete:
            packages.add(paquete)
        if funcion and not funcion.startswith("__"):
            functions.add(funcion)
            for modulo in modulos_de_archivo:
                por_modulo.setdefault(modulo, set()).add(funcion)

    return _UnidadDeclarada(
        functions=frozenset(functions),
        modules=frozenset(modules),
        files=frozenset(files),
        packages=frozenset(packages),
        funciones_por_modulo=tuple(
            (modulo, frozenset(funciones))
            for modulo, funciones in sorted(por_modulo.items())
        ),
    )


def _nodos_de_prueba(
    arbol: ast.Module,
) -> dict[str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, ast.ClassDef | None]]:
    """Mapa nombre -> (nodo de la funcion, clase contenedora)."""
    nodos: dict[
        str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, ast.ClassDef | None]
    ] = {}
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.ClassDef):
            for sub in nodo.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    nodos.setdefault(sub.name, (sub, nodo))
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            nodos.setdefault(nodo.name, (nodo, None))
    return nodos


def _es_archivo_de_prueba(ruta: str) -> bool:
    """True si la ruta apunta a un archivo de prueba (no a la unidad declarada)."""
    camino = PurePosixPath(ruta)
    return camino.name.startswith("test_") or "tests" in camino.parts


def _es_archivo_de_ancla(ruta: str) -> bool:
    """True si el archivo participa en la aplicacion (vista, config, comando...).

    Se mira la ruta completa, no solo el nombre: un comando vive en
    'soporte/management/commands/verificar_sla.py'.
    """
    camino = PurePosixPath(ruta)
    if camino.suffix.lower() in _EXTENSIONES_PLANTILLA:
        return True
    ubicacion = camino.as_posix().lower()
    return any(marca in ubicacion for marca in _MARCAS_DE_ANCLA)


def _simbolo_resuelto(prueba: AnalisisPrueba, simbolo: str) -> str:
    """Nombre original del simbolo (resuelve el alias: 'v' -> 'validar')."""
    return prueba.alias_originales.get(simbolo, simbolo)


def _resuelve_a_unidad(
    prueba: AnalisisPrueba,
    simbolo: str,
    modulo: str,
    unidad: _UnidadDeclarada,
) -> bool:
    """True si el simbolo que usa la prueba RESUELVE a la unidad declarada.

    Un nombre solo cuenta si resuelve a lo declarado: por import real (con o
    sin alias) desde un modulo declarado. Los nombres definidos localmente
    (stub, parametro, asignacion) TAPAN al import: nunca cuentan.
    """
    if simbolo in prueba.nombres_locales or simbolo in prueba.nombres_modulo:
        return False
    original = _simbolo_resuelto(prueba, simbolo)
    if modulo in unidad.modules:
        funciones = unidad.funciones_de(modulo)
        if not funciones:
            return True
        return simbolo in funciones or original in funciones
    if _es_del_paquete_declarado(modulo, unidad):
        return simbolo in unidad.functions or original in unidad.functions
    return False


def _invoca_funcion_declarada(prueba: AnalisisPrueba, unidad: _UnidadDeclarada) -> bool:
    """True si la prueba invoca una funcion declarada que resuelve a la unidad.

    Un nombre local con el mismo nombre que la funcion declarada NO cuenta:
    el stub tapa al import y el test nunca toco la unidad real.
    """
    for simbolo, modulo in prueba.importaciones:
        if _resuelve_a_unidad(prueba, simbolo, modulo, unidad):
            return True
    for cadena in prueba.cadenas_llamadas:
        modulo, _, atributo = cadena.rpartition(".")
        if not modulo or not atributo:
            continue
        if modulo in prueba.nombres_locales or modulo in prueba.nombres_modulo:
            # Un local (de la funcion o del modulo) tapa al import: no cuenta.
            continue
        modulo_resuelto = prueba.alias_modulos.get(modulo, modulo)
        if modulo_resuelto not in unidad.modules:
            continue
        funciones = unidad.funciones_de(modulo_resuelto)
        if not funciones or atributo in funciones:
            return True
    return False


def _importa_modulo_declarado(prueba: AnalisisPrueba, unidad: _UnidadDeclarada) -> bool:
    """True si la prueba importa del modulo declarado lo que la RN declara.

    Si el modulo declara funciones concretas, el simbolo importado debe ser
    una de ellas: importar OTRO simbolo del mismo modulo no acredita la RN
    porque el test nunca toco la unidad declarada.
    """
    for simbolo, modulo in prueba.importaciones:
        if simbolo in prueba.nombres_locales:
            continue
        if modulo not in unidad.modules:
            continue
        funciones = unidad.funciones_de(modulo)
        if not funciones:
            return True
        if simbolo in funciones or _simbolo_resuelto(prueba, simbolo) in funciones:
            return True
    return False


@lru_cache(maxsize=4)
def _indice_del_proyecto(project_root: Path | None) -> IndiceProyecto | None:
    """Indice de dependencias del proyecto (cacheado por raiz)."""
    if project_root is None:
        return None
    return construir_indice(project_root)


def _es_del_paquete_declarado(modulo: str, unidad: _UnidadDeclarada) -> bool:
    """True si el modulo pertenece al paquete o a los modulos declarados."""
    if modulo in unidad.modules:
        return True
    for paquete in unidad.packages:
        if modulo == paquete or modulo.startswith(paquete + "."):
            return True
    return False


def _archivos_declarados(unidad: _UnidadDeclarada, project_root: Path | None) -> list[str]:
    """Rutas de los archivos declarados que existen en el proyecto."""
    rutas: list[str] = []
    for ruta in sorted(unidad.files):
        if "/" in ruta:
            rutas.append(ruta)
            continue
        if project_root is not None and (project_root / ruta).is_file():
            rutas.append(ruta)
    return rutas


def _vinculo_por_dependencia_real(
    prueba: AnalisisPrueba,
    unidad: _UnidadDeclarada,
    project_root: Path | None = None,
) -> bool:
    """True si lo ejercido por la prueba depende de lo declarado para la RN.

    Importar CUALQUIER simbolo del paquete no acredita la RN. El simbolo
    importado y ejercido por la prueba tiene que estar relacionado con lo
    declarado de forma REAL:

    a) es una funcion declarada con esa RN (y viene del paquete declarado); o
    b) vive en un archivo del proyecto del que depende un archivo declarado
       para la RN: ese archivo lo importa (tambien con un import inline).

    La relacion (b) es visible en el codigo, no en una mencion textual ni en
    la simple pertenencia a un paquete.
    """
    if not unidad.functions and not unidad.files:
        return False
    indice = _indice_del_proyecto(project_root)
    if indice is None:
        return False
    declarados: list[str] = []
    for ruta in _archivos_declarados(unidad, project_root):
        declarados.extend(indice.archivos_de_ruta(ruta))
    nombres_declarados = set(unidad.functions)
    for simbolo, modulo in prueba.importaciones:
        if simbolo in prueba.nombres_locales:
            continue
        if simbolo not in prueba.simbolos_llamados:
            continue
        if simbolo in nombres_declarados and _es_del_paquete_declarado(modulo, unidad):
            return True
        definidor = indice.definidor_de(simbolo, modulo)
        if definidor is None:
            continue
        modulos_del_definidor = indice.modulos_del_definidor(definidor)
        vinculados = [
            archivo
            for archivo in declarados
            if indice.depende_de(archivo, modulos_del_definidor)
        ]
        if not vinculados:
            continue
        # El simbolo ejercitado usa de verdad a la unidad declarada.
        if indice.invoca_en_transito(definidor, simbolo, nombres_declarados):
            return True
        # O la unidad declarada (el archivo que la implementa) lo invoca.
        if any(indice.alcanza_simbolo(archivo, simbolo) for archivo in vinculados):
            return True
    return False


def _referencia_archivo_declarado(prueba: AnalisisPrueba, unidad: _UnidadDeclarada) -> bool:
    """True si la prueba referencia un archivo declarado (plantilla, ruta, vista)."""
    declarados = {ruta for ruta in unidad.files if not _es_archivo_de_prueba(ruta)}
    for referencia in prueba.referencias_archivo:
        if referencia in declarados:
            return True
        if PurePosixPath(referencia).name in declarados:
            return True
    return False


def _modulo_es_del_proyecto(project_root: Path, modulo: str) -> bool:
    """True si el modulo importado pertenece al proyecto."""
    partes = [parte for parte in modulo.split(".") if parte]
    if not partes:
        return False
    raiz = partes[0]
    return (project_root / raiz).exists() or (project_root / "src" / raiz).exists()


def _usa_settings_django(prueba: AnalisisPrueba) -> bool:
    """True si la prueba usa la configuracion de Django."""
    if "override_settings" in prueba.simbolos_llamados:
        return True
    for simbolo, modulo in prueba.importaciones:
        if modulo == "django.conf" and simbolo == "settings":
            return True
    for cadena in prueba.atributos_usados:
        if cadena.split(".")[0] == "settings":
            return True
    return False


def _usa_harness_de_aplicacion(prueba: AnalisisPrueba) -> bool:
    """True si la prueba conduce la aplicacion (cliente HTTP/CLI o settings)."""
    for simbolo in prueba.simbolos_llamados:
        if simbolo in _FABRICAS_INTEGRACION:
            return True
    for cadena in prueba.cadenas_llamadas | prueba.atributos_usados:
        partes = cadena.split(".")
        if partes[-1] in _METODOS_HTTP and partes[0] in _RAICES_CLIENTE:
            return True
    return _usa_settings_django(prueba)


def _ancla_de_integracion(unidad: _UnidadDeclarada, archivo_dedicado: bool) -> bool:
    """True si la RN se ancla en la aplicacion (archivo dedicado o de entrada)."""
    if archivo_dedicado:
        return True
    if not unidad.functions and unidad.files:
        return True
    return any(_es_archivo_de_ancla(ruta) for ruta in unidad.files)


def _toca_la_aplicacion(prueba: AnalisisPrueba, project_root: Path | None) -> bool:
    """True si la prueba importa codigo del proyecto (o el stack de la app)."""
    if project_root is None:
        return False
    for _simbolo, modulo in prueba.importaciones:
        if modulo == "conftest":
            return True
        if modulo.split(".")[0] in _STACK_APLICACION:
            return True
        if _modulo_es_del_proyecto(project_root, modulo):
            return True
    return False


def _es_test_de_integracion(
    prueba: AnalisisPrueba,
    unidad: _UnidadDeclarada,
    project_root: Path | None,
    archivo_dedicado: bool,
) -> bool:
    """True si la prueba es una integracion de la aplicacion."""
    if not _usa_harness_de_aplicacion(prueba):
        return False
    if not _ancla_de_integracion(unidad, archivo_dedicado):
        return False
    return _toca_la_aplicacion(prueba, project_root)


def _inspecciona_catalogo(prueba: AnalisisPrueba) -> bool:
    """True si la prueba lee el catalogo explicito de reglas."""
    for referencia in prueba.referencias_archivo:
        if PurePosixPath(referencia).name == "rules.json":
            return True
    return False


def _nombra_otras_rns(prueba: AnalisisPrueba, rn_id: str) -> bool:
    """True si la funcion etiqueta otras RNs distintas de esta."""
    return any(otra != rn_id for otra in prueba.rn_refs)


def _tiene_vinculo(
    prueba: AnalisisPrueba,
    unidad: _UnidadDeclarada,
    rn_id: str,
    project_root: Path | None,
    archivo_dedicado: bool = False,
    catalogo_registrada: bool = False,
) -> bool:
    """True si la prueba se vincula de forma demostrable con lo declarado.

    Mencionar la RN (en la funcion o en el archivo) es un FILTRO DE ALCANCE:
    dice que prueba corresponde a que regla, pero NUNCA prueba el vinculo por
    si sola. El vinculo exige tocar la unidad declarada:

    a) invocar o referenciar una funcion declarada;
    b) referenciar un archivo declarado (plantilla, ruta, vista);
    c) importar del modulo declarado; si ese modulo declara funciones
       concretas, el simbolo importado debe ser una de ellas;
    d) inspeccionar el catalogo explicito que declara la RN.

    Aceptados esos vinculos, una funcion que etiqueta OTRAS RNs no puede
    acreditar esta con reglas laxas. Si no etiqueta otras RNs, tambien
    cuentan:

    e) importar de un modulo del paquete declarado (patron Django). El
       simbolo importado y ejercido tiene que ser el declarado con esa RN, o
       vivir en un modulo del que depende un archivo declarado para la RN
       (dependencia real visible en el codigo, no pertenencia a un paquete);
    f) ser una integracion de la aplicacion (cliente HTTP/CLI + ancla).
    """
    if _invoca_funcion_declarada(prueba, unidad):
        return True
    if _referencia_archivo_declarado(prueba, unidad):
        return True
    if _importa_modulo_declarado(prueba, unidad):
        return True
    if catalogo_registrada and _inspecciona_catalogo(prueba):
        return True
    if _es_test_de_integracion(prueba, unidad, project_root, archivo_dedicado):
        return True
    if _nombra_otras_rns(prueba, rn_id):
        return False
    return _vinculo_por_dependencia_real(prueba, unidad, project_root)


def _is_test_trivial(source: str, function_name: str) -> bool:
    """True si la funcion de prueba no verifica nada real.

    Delega en el motor SSOT de rn_test_checker: una prueba es trivial si no
    tiene verificacion real (assert constante, codigo inalcanzable, rama
    muerta, raises tautologico, omitida por skip/xfail).
    """
    return es_funcion_de_prueba_trivial(source, function_name)


def _en_alcance(
    prueba: AnalisisPrueba,
    unidad: _UnidadDeclarada,
    rn_id: str,
    archivo_dedicado: bool,
) -> bool:
    """True si la prueba corresponde a esta RN (filtro de alcance).

    Mencionar la RN, o que el archivo este dedicado a ella, es lo que hace
    que una prueba sea la evidencia de esta RN. Mencionarla NO prueba el
    vinculo: eso lo decide _tiene_vinculo.
    """
    if rn_id and rn_id in prueba.rn_refs:
        return True
    if archivo_dedicado:
        return True
    return (
        _invoca_funcion_declarada(prueba, unidad)
        or _importa_modulo_declarado(prueba, unidad)
        or _referencia_archivo_declarado(prueba, unidad)
    )


def _evaluar_evidencia(
    project_root: Path | None,
    test_files: list[dict],
    declarations: list[dict] | None = None,
    rn_id: str = "",
    catalogo_registrada: bool = False,
) -> tuple[bool, list[str]]:
    """Evalua si la evidencia de prueba alcanza para declarar FULL.

    Una prueba acredita FULL solo si verifica algo real (motor SSOT de
    rn_test_checker) Y esta vinculada de forma demostrable con lo declarado
    para la RN. Una prueba trivial o ajena no acredita por si sola.
    """
    motivos: list[str] = []
    unidad = _unidad_declarada(declarations or [])
    total = 0
    triviales = 0
    sin_vinculo = 0
    fuera_de_alcance = 0
    validas = 0
    bloqueo = False

    for tf in test_files:
        rel = str(tf.get("file", ""))
        path = _resolver_ruta(project_root, rel)
        if path is None:
            bloqueo = True
            motivos.append(f"no se pudo resolver la ruta de la prueba '{rel}'")
            continue
        if not path.is_file():
            bloqueo = True
            motivos.append(f"el archivo de prueba no existe: {rel}")
            continue
        if not tf.get("readable", True):
            bloqueo = True
            motivos.append(f"el archivo de prueba no es legible: {rel}")
            continue

        funciones = list(tf.get("functions", []))
        if not funciones:
            bloqueo = True
            motivos.append(f"'{rel}' no contiene funciones test_*")
            continue

        source, error = _leer_fuente(path)
        if source is None:
            bloqueo = True
            motivos.append(f"el archivo de prueba no es legible: {rel} ({error})")
            continue

        try:
            arbol = ast.parse(source)
        except SyntaxError:
            bloqueo = True
            motivos.append(f"el archivo de prueba no se puede parsear: {rel}")
            continue

        # Los nombres importados por el archivo se canonizan para que
        # 'validar' y 'app.validar' sean la misma funcion.
        simbolos_importados = simbolos_de_importaciones(arbol)
        analisis = {
            prueba.nombre: prueba for prueba in analizar_archivo_de_pruebas(source)
        }
        nodos = _nodos_de_prueba(arbol)
        refs_archivo = set(_RN_REFERENCE_PATTERN.findall(source))
        archivo_dedicado = bool(rn_id) and refs_archivo == {rn_id}

        for nombre in funciones:
            total += 1
            entrada = nodos.get(nombre)
            if entrada is None:
                triviales += 1
                continue
            nodo, clase = entrada
            if not tiene_verificacion_real(nodo, clase, simbolos_importados):
                triviales += 1
                continue
            prueba = analisis.get(nombre)
            if prueba is None:
                sin_vinculo += 1
                continue
            if not _en_alcance(prueba, unidad, rn_id, archivo_dedicado):
                fuera_de_alcance += 1
                continue
            if not _tiene_vinculo(
                prueba,
                unidad,
                rn_id,
                project_root,
                archivo_dedicado,
                catalogo_registrada,
            ):
                sin_vinculo += 1
                continue
            validas += 1

    if total == 0:
        motivos.append("no hay funciones de prueba verificables")
    elif validas == 0:
        if fuera_de_alcance:
            motivos.append(
                "ninguna prueba corresponde a la RN: "
                f"{fuera_de_alcance} fuera de alcance, {triviales} trivial(es), "
                f"{sin_vinculo} sin vinculo"
            )
        elif sin_vinculo and triviales:
            motivos.append(
                "ninguna prueba verifica los simbolos o modulos declarados "
                f"para la RN: {triviales} trivial(es), {sin_vinculo} sin vinculo"
            )
        elif sin_vinculo:
            motivos.append(
                "ninguna prueba verifica los simbolos o modulos declarados "
                f"para la RN: {sin_vinculo} sin vinculo"
            )
        else:
            motivos.append("todas las pruebas de la RN son triviales")

    return (validas > 0 and not bloqueo), motivos


def _nota_catalogo(
    base: str,
    catalogo_presente: bool,
    catalogo_registrada: bool,
    catalogo_error: str,
) -> str:
    """Agrega al motivo la situacion frente al catalogo explicito."""
    if catalogo_error:
        return f"{base}; el catalogo explicito no se pudo leer: {catalogo_error}"
    if catalogo_presente and not catalogo_registrada:
        return f"{base}; ausente del catalogo explicito"
    return base


def _evaluar_estado(
    rn_id: str,
    declarations: list[dict],
    test_files: list[dict],
    toml_registered: bool,
    catalogo_registrada: bool,
    project_root: Path | None,
    catalogo_presente: bool = False,
    catalogo_error: str = "",
) -> tuple[CoverageStatus, str]:
    """Determina el estado de cobertura y su motivo en una sola evaluacion.

    FULL solo si hay declaracion Y evidencia de prueba suficiente (archivo
    legible con funciones test_* y al menos una verificacion real vinculada
    con lo declarado para la RN).
    """
    has_declaration = bool(declarations)
    has_tests = bool(test_files)

    if has_declaration and has_tests:
        suficiente, motivos = _evaluar_evidencia(
            project_root,
            test_files,
            declarations,
            rn_id,
            catalogo_registrada,
        )
        if suficiente:
            return (
                CoverageStatus.FULL,
                _nota_catalogo(
                    "declarada y con pruebas reales (trazabilidad, "
                    "no aprobacion funcional)",
                    catalogo_presente,
                    catalogo_registrada,
                    catalogo_error,
                ),
            )
        return (
            CoverageStatus.PARTIAL,
            _nota_catalogo(
                "; ".join(motivos) or "evidencia de prueba incompleta",
                catalogo_presente,
                catalogo_registrada,
                catalogo_error,
            ),
        )

    if has_declaration:
        if catalogo_error:
            return (
                CoverageStatus.DECLARED_ONLY,
                (
                    "declarada pero sin pruebas asociadas; el catalogo explicito "
                    f"no se pudo leer: {catalogo_error}"
                ),
            )
        if catalogo_presente and not catalogo_registrada:
            return (
                CoverageStatus.DECLARED_ONLY,
                (
                    "declarada en CONTRATO pero ausente del catalogo explicito "
                    "y sin pruebas asociadas"
                ),
            )
        return CoverageStatus.DECLARED_ONLY, "declarada pero sin pruebas asociadas"

    if has_tests:
        return (
            CoverageStatus.TEST_ONLY,
            "con pruebas pero sin declaracion en un CONTRATO",
        )

    if catalogo_registrada:
        return (
            CoverageStatus.ORPHAN,
            "declarada en el catalogo pero sin implementacion ni prueba detectada",
        )
    if toml_registered:
        return (
            CoverageStatus.ORPHAN,
            "registrada en docpact.toml pero sin declaracion ni pruebas",
        )
    return CoverageStatus.ORPHAN, "sin declaracion, pruebas ni registro"


def _determine_status(
    rn_id: str,
    declarations: list[dict],
    test_files: list[dict],
    toml_registered: bool,
    project_root: Path | None = None,
) -> CoverageStatus:
    """Determine the coverage status of an RN.

    FULL solo si hay declaracion Y evidencia de prueba suficiente (archivo
    legible con funciones test_* y al menos una verificacion real). En
    cualquier otro caso con declaracion y pruebas, el estado es PARTIAL.
    """
    status, _reason = _evaluar_estado(
        rn_id,
        declarations,
        test_files,
        toml_registered,
        False,
        project_root,
    )
    return status



def build_traceability(project_root: Path) -> dict[str, dict]:
    """Build traceability matrix for all RNs found in the project.

    Collects RNs from four sources:
    1. Catalogo explicito (.agents/registry/rules.json) — reglas declaradas
    2. docpact.toml [docpact.rn_patrones] — registered RNs
    3. Python source files — rn: [RN-XXX] in CONTRATO docstrings
    4. Archivos de prueba (tests/rn/test_rn_*.py y test_file del catalogo)

    Cross-references to determine coverage status per RN.

    Returns dict mapping RN-ID to traceability info dict with keys:
        status, declarations, test_files, toml_registered,
        catalog_registered, description, reason
    """
    root = Path(project_root)

    # 0. Catalogo explicito del proyecto
    catalogo, catalogo_error = cargar_catalogo_detalle(root)
    catalogo_presente = catalogo_existe(root)

    # 1. Registered RNs from docpact.toml
    toml_rns = _load_toml_registered_rns(root)

    # 2. CONTRATO declarations in code
    code_declarations = _scan_contrato_rn_references(root)

    # 3. Declaraciones derivadas del catalogo explicito
    catalog_declarations = _catalog_declarations(root, catalogo)

    # 4. Test files (tests/rn/ + test_file declarado en el catalogo)
    test_refs = _scan_test_files(root, catalogo)

    # 5. Marcadores '# RN-XXX' en comentarios (solo para RNs ya conocidos)
    known_ids = set(catalogo) | set(toml_rns) | set(code_declarations)
    marker_declarations = _scan_marker_references(root, known_ids)

    # Collect all known RN IDs
    all_rn_ids: set[str] = set()
    all_rn_ids.update(toml_rns.keys())
    all_rn_ids.update(code_declarations.keys())
    all_rn_ids.update(catalog_declarations.keys())
    all_rn_ids.update(marker_declarations.keys())
    all_rn_ids.update(test_refs.keys())
    all_rn_ids.update(catalogo.keys())

    # Build matrix
    matrix: dict[str, dict] = {}
    for rn_id in sorted(all_rn_ids):
        declarations = list(code_declarations.get(rn_id, []))
        if not declarations:
            # Un marcador en comentario es evidencia mas debil que un CONTRATO.
            declarations.extend(marker_declarations.get(rn_id, []))
        declarations.extend(catalog_declarations.get(rn_id, []))
        test_files = test_refs.get(rn_id, [])
        toml_registered = rn_id in toml_rns
        catalog_registered = rn_id in catalogo

        status, reason = _evaluar_estado(
            rn_id,
            declarations,
            test_files,
            toml_registered,
            catalog_registered,
            root,
            catalogo_presente,
            catalogo_error,
        )

        matrix[rn_id] = {
            "status": status.value,
            "declarations": declarations,
            "test_files": test_files,
            "toml_registered": toml_registered,
            "catalog_registered": catalog_registered,
            "catalog_present": catalogo_presente,
            "catalog_error": catalogo_error,
            "description": descripcion_catalogo(catalogo, rn_id),
            "reason": reason,
        }

    return matrix


def print_traceability(matrix: dict[str, dict]) -> None:
    """Print traceability matrix to stdout in a readable table format."""
    if not matrix:
        print("No RNs found in the project.")
        return

    # Summary counts
    counts: dict[str, int] = {}
    for entry in matrix.values():
        status = entry["status"]
        counts[status] = counts.get(status, 0) + 1

    # Header
    print("=" * 72)
    print("  RN TRACEABILITY MATRIX")
    print("=" * 72)
    print()

    for rn_id in sorted(matrix.keys()):
        entry = matrix[rn_id]
        status = entry["status"]

        # Declarations: file:function format
        decls = entry["declarations"]
        if decls:
            decl_strs = [f"{d['file']}:{d['function']}" for d in decls]
            decl_display = decl_strs[0]
            if len(decl_strs) > 1:
                decl_display += f" (+{len(decl_strs) - 1})"
        else:
            decl_display = "-"

        # Tests: file names
        tests = entry["test_files"]
        if tests:
            test_strs = [t["file"] for t in tests]
            test_display = test_strs[0]
            if len(test_strs) > 1:
                test_display += f" (+{len(test_strs) - 1})"
        else:
            test_display = "-"

        # TOML / catalogo indicator
        marks = ""
        if entry.get("toml_registered"):
            marks += " [T]"
        if entry.get("catalog_registered"):
            marks += " [C]"

        print(
            f"  {rn_id:<12} {status:<16} {decl_display:<30} {test_display}{marks}"
        )
        reason = entry.get("reason")
        if reason and status != "FULL":
            print(f"     motivo: {reason}")

    print()
    print("-" * 72)
    print("  Summary:")
    for status in ["FULL", "PARTIAL", "DECLARED_ONLY", "TEST_ONLY", "ORPHAN"]:
        count = counts.get(status, 0)
        if count > 0:
            print(f"    {status}: {count}")
    if any(entry.get("catalog_present") for entry in matrix.values()):
        en_catalogo = sum(
            1 for entry in matrix.values() if entry.get("catalog_registered")
        )
        solo_codigo = len(matrix) - en_catalogo
        print(
            f"    Catalogo explicito: {en_catalogo} | Solo en codigo: {solo_codigo}"
        )
    total = len(matrix)
    full_count = counts.get("FULL", 0)
    coverage_pct = (full_count / total * 100) if total > 0 else 0
    print(f"    Total RNs: {total}  |  Coverage: {coverage_pct:.0f}%")
    print(
        "  Nota: FULL indica trazabilidad (declaracion + prueba real). "
        "No es aprobacion funcional."
    )
    print("=" * 72)
