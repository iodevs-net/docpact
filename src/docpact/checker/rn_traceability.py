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
from pathlib import Path

from docpact.checker.rn_registry import (
    cargar_catalogo,
    descripcion_catalogo,
    tokens_rn_id,
)
from docpact.checker.rn_test_checker import _es_assert_trivial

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


def _nombre_de_llamada(call: ast.Call) -> str:
    """Nombre de la funcion llamada (Attribute.attr o Name.id)."""
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def _tiene_verificacion_real(node: ast.AST) -> bool:
    """True si la funcion contiene una verificacion que realmente prueba algo.

    Cubre:
    - asserts no triviales (reutiliza _es_assert_trivial de rn_test_checker)
    - pytest.raises / pytest.warns
    - self.assert* (unittest)
    """
    for assert_node in ast.walk(node):
        if isinstance(assert_node, ast.Assert) and not _es_assert_trivial(
            assert_node
        ):
            return True

    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        nombre = _nombre_de_llamada(call)
        if nombre in ("raises", "warns"):
            return True
        if nombre.startswith("assert") and nombre != "assert":
            return True

    return False


def _is_test_trivial(source: str, function_name: str) -> bool:
    """Check if a test function is trivial (assert True, empty, etc.).

    Una prueba es trivial si:
    (a) tiene cuerpo vacio, solo docstring o solo 'pass';
    (b) no contiene ninguna verificacion real (ni assert, ni pytest.raises,
        ni self.assert*);
    (c) sus asserts son todos triviales (assert True, assert 1, ...).

    El setup previo no la salva: 'x = 1; assert True' sigue siendo trivial.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return True

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name != function_name:
            continue

        # Check if the function body is trivial
        body = node.body
        # Skip docstring
        start = 0
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
        ):
            start = 1

        remaining = body[start:]
        if not remaining:
            return True

        if all(isinstance(stmt, ast.Pass) for stmt in remaining):
            return True

        return not _tiene_verificacion_real(node)

    return True


def _evaluar_evidencia(
    project_root: Path | None,
    test_files: list[dict],
) -> tuple[bool, list[str]]:
    """Evalua si la evidencia de prueba alcanza para declarar FULL.

    Semantica:
    - Un archivo ausente, ilegible o sin funciones test_* BLOQUEA FULL.
    - Las pruebas triviales no bloquean por si solas: solo si TODAS las
      funciones de prueba de la RN son triviales el resultado es PARTIAL.
      Una prueba trivial junto a otra real no impide FULL.
    - Una funcion con verificacion real (assert no trivial, pytest.raises,
      self.assert*) cuenta como evidencia solida.
    """
    motivos: list[str] = []
    suficiente = True
    funciones_totales = 0
    triviales = 0

    for tf in test_files:
        rel = str(tf.get("file", ""))
        path = _resolver_ruta(project_root, rel)
        if path is None:
            suficiente = False
            motivos.append(f"no se pudo resolver la ruta de la prueba '{rel}'")
            continue
        if not path.is_file():
            suficiente = False
            motivos.append(f"el archivo de prueba no existe: {rel}")
            continue
        if not tf.get("readable", True):
            suficiente = False
            motivos.append(f"el archivo de prueba no es legible: {rel}")
            continue

        funciones = list(tf.get("functions", []))
        if not funciones:
            suficiente = False
            motivos.append(f"'{rel}' no contiene funciones test_*")
            continue

        source, error = _leer_fuente(path)
        if source is None:
            suficiente = False
            motivos.append(f"el archivo de prueba no es legible: {rel} ({error})")
            continue

        for fn in funciones:
            funciones_totales += 1
            if _is_test_trivial(source, fn):
                triviales += 1

    if funciones_totales == 0:
        suficiente = False
        motivos.append("no hay funciones de prueba verificables")
    elif triviales == funciones_totales:
        suficiente = False
        motivos.append("todas las pruebas de la RN son triviales")

    return suficiente, motivos


def _evaluar_estado(
    rn_id: str,
    declarations: list[dict],
    test_files: list[dict],
    toml_registered: bool,
    catalogo_registrada: bool,
    project_root: Path | None,
) -> tuple[CoverageStatus, str]:
    """Determina el estado de cobertura y su motivo en una sola evaluacion.

    FULL solo si hay declaracion Y evidencia de prueba suficiente (archivo
    legible con funciones test_* y al menos una verificacion real).
    """
    has_declaration = bool(declarations)
    has_tests = bool(test_files)

    if has_declaration and has_tests:
        suficiente, motivos = _evaluar_evidencia(project_root, test_files)
        if suficiente:
            return (
                CoverageStatus.FULL,
                (
                    "declarada y con pruebas reales (trazabilidad, "
                    "no aprobacion funcional)"
                ),
            )
        return (
            CoverageStatus.PARTIAL,
            "; ".join(motivos) or "evidencia de prueba incompleta",
        )

    if has_declaration:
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
    catalogo = cargar_catalogo(root)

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
        )

        matrix[rn_id] = {
            "status": status.value,
            "declarations": declarations,
            "test_files": test_files,
            "toml_registered": toml_registered,
            "catalog_registered": catalog_registered,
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
    total = len(matrix)
    full_count = counts.get("FULL", 0)
    coverage_pct = (full_count / total * 100) if total > 0 else 0
    print(f"    Total RNs: {total}  |  Coverage: {coverage_pct:.0f}%")
    print(
        "  Nota: FULL indica trazabilidad (declaracion + prueba real). "
        "No es aprobacion funcional."
    )
    print("=" * 72)
