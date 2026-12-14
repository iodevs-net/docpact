"""Verificador de patrones RN — valida que el código implemente las reglas.

Escanea el proyecto buscando CONTRATOs con rn: [RN-XXX], luego verifica
que cada RN tenga su patrón de implementación en el fuente.
Cuando un patrón define check_before/blocks, también verifica que la
verificación (blocks) aparezca ANTES de la operación (check_before).

Resultado por RN:
  PASS      — keyword(s) encontrado(s) en el archivo indicado
  FAIL      — keyword(s) ausente(s) o el archivo fuente no se pudo leer
  NO_PATTERN— no hay patrón definido para esta RN (siempre con 'reason')

Resultado de orden (order):
  PASS       — check aparece antes de operation (correcto)
  ORDER_FAIL — check aparece después de operation (incorrecto)
  NO_CHECK   — keyword(s) no encontrados o sin check_before definido

Los patrones se cargan desde (en este orden):
  1. docpact.toml [docpact.rn_patterns_file] (JSON, ruta relativa al proyecto)
  2. docpact.toml [docpact.rn_patrones] (patrones en linea)
  3. .docpact/rn_patterns.json (proyecto)
  4. Patrones embebidos (fallback, solo si el proyecto no declara otro catálogo)

Todo se resuelve contra el project_root recibido: nunca contra Path.cwd().

Solo depende de stdlib (pathlib, json).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from docpact.checker.rn_registry import cargar_catalogo

logger = logging.getLogger("docpact.verifier")

# ── Patrones RN embebidos (fallback para proyectos sin configuración) ────────
# Para proyectos nuevos, definir patrones en .docpact/rn_patterns.json
# o en docpact.toml [docpact.rn_patterns_file]

RN_PATTERNS: dict[str, dict] = {
    # Fallback patterns (ioDesk-3) - projects define their own in .docpact/rn_patterns.json
    "RN-008": {
        "description": "RESTRINGIDO no crea tickets",
        "file": "soporte/services/tickets.py",
        "must_contain": ["RESTRINGIDO", "PermissionError"],
        "check_before": ".create(",
        "blocks": "RESTRINGIDO",
    },
    "RN-006": {
        "description": "resuelto es terminal",
        "file": "soporte/constants.py",
        "must_contain": ["resuelto", "ESTADOS_TERMINALES"],
    },
    "RN-TNT-001": {
        "description": "TenantManager fail-closed",
        "file": "nucleo/managers.py",
        "must_contain": [".none()"],
    },
    "RN-SEC-002": {
        "description": "Lockout tras 5 intentos",
        "file": "nucleo/middleware/ip_block.py",
        "must_contain": ["blocked_ip", "is_ip_blocked"],
        "check_before": "cache.set",
        "blocks": "blocked_ip",
    },
}

# Cache de patrones por raíz de proyecto (nunca compartido entre proyectos).
_PATTERN_CACHE: dict[str, dict] = {}


def _clear_pattern_cache() -> None:
    """Limpia la cache de patrones (usado por tests)."""
    _PATTERN_CACHE.clear()


# ── Carga de configuración del proyecto ─────────────────────────────────────


def _leer_toml(project_root: Path) -> dict:
    """Lee docpact.toml (si existe) como dict. Devuelve {} ante cualquier error."""
    toml_path = project_root / "docpact.toml"
    if not toml_path.is_file():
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
            return tomllib.load(f)
    except Exception as exc:  # pragma: no cover - config defensiva
        logger.warning("No se pudo leer %s: %s", toml_path, exc)
        return {}


def _resolver_ruta(project_root: Path | None, relative: str) -> Path | None:
    """Resuelve una ruta contra project_root. Nunca usa Path.cwd()."""
    if not relative:
        return None
    candidate = Path(relative)
    if candidate.is_absolute():
        return candidate
    if project_root is None:
        return None
    return project_root / candidate


def _parse_patterns_json(data: object) -> dict[str, dict]:
    """Normaliza el contenido de un JSON de patrones a {RN_ID: spec}."""
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("patterns"), dict):
        data = data["patterns"]
    result: dict[str, dict] = {}
    for rn_id, spec in data.items():
        if isinstance(spec, dict):
            result[str(rn_id)] = spec
    return result


def _es_patron(spec: object) -> bool:
    """True si una entrada de config define un patrón verificable."""
    return (
        isinstance(spec, dict)
        and isinstance(spec.get("file"), str)
        and isinstance(spec.get("must_contain"), list)
    )


def _load_patterns(project_root: Path | None = None) -> dict[str, dict]:
    """Carga patrones RN del proyecto.

    Prioridad:
    1. docpact.toml [docpact.rn_patterns_file] (JSON)
    2. docpact.toml [docpact.rn_patrones] (patrones en linea)
    3. .docpact/rn_patterns.json (proyecto)
    4. Patrones embebidos (fallback)

    El fallback embebido solo aplica si el proyecto no declara un catálogo
    explícito que contradiga esas RNs: en un proyecto con catálogo propio, un
    patrón heredado de otro proyecto es un falso positivo.
    """
    if project_root is None:
        return dict(RN_PATTERNS)

    root = Path(project_root)
    patterns: dict[str, dict] = {}

    toml_data = _leer_toml(root)
    docpact_cfg = toml_data.get("docpact", {}) if isinstance(toml_data, dict) else {}

    # 1. docpact.toml [docpact.rn_patterns_file]
    patterns_file = ""
    if isinstance(docpact_cfg, dict):
        raw_ref = docpact_cfg.get("rn_patterns_file")
        if isinstance(raw_ref, str):
            patterns_file = raw_ref
    if patterns_file:
        path = _resolver_ruta(root, patterns_file)
        if path is not None and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
                logger.warning("No se pudo leer %s: %s", path, exc)
            else:
                patterns = _parse_patterns_json(data)
                if patterns:
                    logger.debug(
                        "Loaded %d RN patterns from %s", len(patterns), path
                    )

    # 2. docpact.toml [docpact.rn_patrones] (solo entradas con forma de patron)
    inline = docpact_cfg.get("rn_patrones", {}) if isinstance(docpact_cfg, dict) else {}
    if isinstance(inline, dict):
        for rn_id, spec in inline.items():
            if _es_patron(spec) and str(rn_id) not in patterns:
                patterns[str(rn_id)] = spec

    # 3. .docpact/rn_patterns.json
    if not patterns:
        default_file = root / ".docpact" / "rn_patterns.json"
        if default_file.is_file():
            try:
                data = json.loads(default_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
                logger.warning("No se pudo leer %s: %s", default_file, exc)
            else:
                patterns = _parse_patterns_json(data)
                if patterns:
                    logger.debug(
                        "Loaded %d RN patterns from %s", len(patterns), default_file
                    )

    if patterns:
        return patterns

    # 4. Fallback embebido. Si el proyecto declara un catálogo explicito, solo
    #    aplican los patrones cuya RN exista en ese catálogo. Además, un patrón
    #    heredado de otro proyecto solo aplica si su archivo existe aquí: de lo
    #    contrario produce falsos resultados (FAIL) sobre reglas ajenas.
    catalogo = cargar_catalogo(root)
    if catalogo:
        candidatos = {
            rn_id: spec
            for rn_id, spec in RN_PATTERNS.items()
            if rn_id in catalogo
        }
    else:
        candidatos = dict(RN_PATTERNS)
    return {
        rn_id: spec
        for rn_id, spec in candidatos.items()
        if _archivo_del_patron_existe(root, spec)
    }


def _archivo_del_patron_existe(project_root: Path, spec: dict) -> bool:
    """True si el archivo declarado por el patrón existe en el proyecto."""
    file_spec = spec.get("file")
    if not isinstance(file_spec, str) or not file_spec:
        return False
    path = _resolver_ruta(project_root, file_spec)
    return path is not None and path.is_file()


def _get_patterns(project_root: Path | None = None) -> dict[str, dict]:
    """Obtiene patrones RN, cacheando por raíz de proyecto.

    La cache es por project_root: dos proyectos distintos nunca comparten
    patrones.
    """
    if project_root is None:
        return dict(RN_PATTERNS)
    key = str(Path(project_root).resolve())
    cached = _PATTERN_CACHE.get(key)
    if cached is None:
        cached = _load_patterns(Path(project_root))
        _PATTERN_CACHE[key] = cached
    return cached


def _read_file(path: Path) -> tuple[str | None, str]:
    """Lee archivo. Devuelve (contenido, motivo_del_error)."""
    try:
        return path.read_text(encoding="utf-8"), ""
    except FileNotFoundError:
        return None, "el archivo no existe"
    except (PermissionError, OSError, UnicodeDecodeError) as exc:
        return None, f"el archivo no es legible ({type(exc).__name__}: {exc})"


def _check_order(source: str, check_keyword: str, operation_keyword: str) -> str:
    """Verifica que check_keyword aparezca ANTES de operation_keyword en source.

    Returns:
        'PASS'       — check aparece antes de operation (orden correcto)
        'ORDER_FAIL' — check aparece después de operation (orden incorrecto)
        'NO_CHECK'   — alguno de los keywords no se encontró en source
    """
    check_pos: tuple[int, int] | None = None  # (line, col)
    operation_pos: tuple[int, int] | None = None

    for i, line in enumerate(source.splitlines(), start=1):
        if check_keyword in line and check_pos is None:
            check_pos = (i, line.index(check_keyword))
        if operation_keyword in line and operation_pos is None:
            operation_pos = (i, line.index(operation_keyword))
        if check_pos and operation_pos:
            break

    if check_pos is None or operation_pos is None:
        return "NO_CHECK"

    if check_pos < operation_pos:
        return "PASS"
    return "ORDER_FAIL"


def _motivo_sin_patron(rn_id: str, root: Path, catalogo: dict[str, dict]) -> str:
    """Explica por que una RN no tiene patrón de verificación."""
    fuentes = (
        "docpact.toml [docpact.rn_patterns_file], "
        "docpact.toml [docpact.rn_patrones], "
        ".docpact/rn_patterns.json, patrones embebidos"
    )
    entry = catalogo.get(rn_id)
    if entry:
        archivos = entry.get("files") or []
        detalle = f" (archivos: {', '.join(archivos)})" if archivos else ""
        estado = entry.get("status") or "sin estado"
        return (
            f"La RN {rn_id} esta declarada en el catalogo explicito "
            f"(estado: {estado}){detalle} pero no tiene patron de "
            f"verificacion configurado. Fuentes consultadas: {fuentes}."
        )
    if rn_id in RN_PATTERNS:
        archivo = RN_PATTERNS[rn_id].get("file", "")
        return (
            f"El patron embebido de {rn_id} no aplica a este proyecto: no existe "
            f"el archivo '{archivo}'. Defina un patron propio en "
            ".docpact/rn_patterns.json o en docpact.toml [docpact.rn_patterns_file]."
        )
    return (
        f"No hay patron de verificacion definido para {rn_id}. "
        f"Fuentes consultadas: {fuentes}."
    )


def verify_rn(rn_id: str, project_root: Path) -> dict:
    """Verifica un solo patrón RN en el código fuente.

    Returns dict con keys: rn_id, description, file, status, found, missing,
    order, reason, pattern_source.
    status es 'PASS', 'FAIL', o 'NO_PATTERN'.
    order es 'PASS', 'ORDER_FAIL', 'NO_CHECK', o '' (sin check definido).
    """
    root = Path(project_root)
    patterns = _get_patterns(root)
    pattern = patterns.get(rn_id)

    if pattern is None:
        catalogo = cargar_catalogo(root)
        return {
            "rn_id": rn_id,
            "description": "",
            "file": "",
            "status": "NO_PATTERN",
            "found": [],
            "missing": [],
            "order": "",
            "reason": _motivo_sin_patron(rn_id, root, catalogo),
            "pattern_source": "",
        }

    must_contain = pattern.get("must_contain")
    if not isinstance(must_contain, list) or not must_contain:
        return {
            "rn_id": rn_id,
            "description": str(pattern.get("description") or ""),
            "file": str(pattern.get("file") or ""),
            "status": "NO_PATTERN",
            "found": [],
            "missing": [],
            "order": "",
            "reason": (
                f"El patron de {rn_id} no define 'must_contain': no hay "
                "keywords verificables que revisar."
            ),
            "pattern_source": "proyecto",
        }

    file_spec = str(pattern.get("file") or "")
    file_path = _resolver_ruta(root, file_spec)
    source = None
    error = ""
    if file_path is None:
        error = "no se pudo resolver la ruta del patron"
    else:
        source, error = _read_file(file_path)

    if source is None:
        return {
            "rn_id": rn_id,
            "description": str(pattern.get("description") or ""),
            "file": file_spec,
            "status": "FAIL",
            "found": [],
            "missing": list(must_contain),
            "order": "NO_CHECK",
            "reason": (
                f"No se pudo leer el archivo del patron '{file_spec}': {error}. "
                "Una fuente ilegible nunca puede dar PASS."
            ),
            "pattern_source": "proyecto",
        }

    found: list[str] = []
    missing: list[str] = []
    for keyword in must_contain:
        if keyword in source:
            found.append(keyword)
        else:
            missing.append(keyword)

    status = "PASS" if not missing else "FAIL"

    # Order verification: check comes before operation
    check_before = pattern.get("check_before")
    blocks = pattern.get("blocks")
    if check_before and blocks:
        order = _check_order(source, blocks, check_before)
    else:
        order = ""

    if status == "PASS":
        reason = "todos los keywords del patron fueron encontrados"
    else:
        reason = f"keywords ausentes en '{file_spec}': {', '.join(missing)}"

    return {
        "rn_id": rn_id,
        "description": str(pattern.get("description") or ""),
        "file": file_spec,
        "status": status,
        "found": found,
        "missing": missing,
        "order": order,
        "reason": reason,
        "pattern_source": "proyecto",
    }


def verify_all_rns(project_root: Path) -> list[dict]:
    """Verifica todos los patrones RN definidos."""
    patterns = _get_patterns(Path(project_root))
    return [verify_rn(rn_id, project_root) for rn_id in sorted(patterns)]


def print_results(results: list[dict]) -> None:
    """Imprime resultados formateados a stdout."""
    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = sum(1 for r in results if r["status"] == "FAIL")
    no_pattern = sum(1 for r in results if r["status"] == "NO_PATTERN")

    print(f"\n{'=' * 72}")
    print(f"  RN Pattern Verifier — {len(results)} RNs checked")
    print(f"{'=' * 72}\n")

    icons = {"PASS": "✅", "FAIL": "❌", "NO_PATTERN": "⚠️"}
    order_icons = {"PASS": "✅", "ORDER_FAIL": "❌", "NO_CHECK": "—"}
    for r in results:
        icon = icons[r["status"]]
        order = r.get("order", "")
        order_str = order_icons.get(order, "—") if order else ""
        line = f"  {icon} {r['rn_id']:<16} {r['status']:<12} ORDER: {order_str:<4}"
        if r["description"]:
            line += f" {r['description']}"
        print(line)
        if r["status"] == "FAIL" and r["missing"]:
            print(f"     Missing: {', '.join(r['missing'])}")
            print(f"     File: {r['file']}")
        reason = r.get("reason")
        if reason:
            print(f"     Motivo: {reason}")

    print(f"\n{'─' * 72}")
    print(f"  PASS: {passed}  FAIL: {failed}  NO_PATTERN: {no_pattern}")
    print(f"{'─' * 72}\n")
