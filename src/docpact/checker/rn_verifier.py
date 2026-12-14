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
  4. Patrones embebidos (fallback público para proyectos sin configuración)

Si el proyecto declara un catálogo explícito de reglas
(.agents/registry/rules.json), los patrones embebidos de otro proyecto NO se
aplican: no se inventan verificaciones sobre reglas ajenas.

Todo se resuelve contra el project_root recibido: nunca contra Path.cwd().

Solo depende de stdlib (pathlib, json).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from docpact.checker.rn_registry import cargar_catalogo_detalle, catalogo_existe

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
    except (OSError, ValueError) as exc:  # TOMLDecodeError hereda de ValueError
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


def _cargar_patrones(
    project_root: Path | None = None,
) -> tuple[dict[str, dict], str, str]:
    """Carga los patrones RN del proyecto, su fuente y el error encontrado.

    Devuelve (patrones, fuente, error) donde fuente es:
      'docpact.toml' | '.docpact/rn_patterns.json' | 'embebido' | ''

    '' significa que el proyecto declara su propio inventario de reglas
    (catálogo explícito) y por lo tanto no se heredan los patrones embebidos
    de otro proyecto. 'error' es el motivo concreto de una configuración
    inválida (por ejemplo un rn_patterns_file declarado que no existe).
    """
    if project_root is None:
        return dict(RN_PATTERNS), "embebido", ""

    root = Path(project_root)
    toml_data = _leer_toml(root)
    docpact_cfg = toml_data.get("docpact", {}) if isinstance(toml_data, dict) else {}
    if not isinstance(docpact_cfg, dict):
        docpact_cfg = {}

    # 1. docpact.toml [docpact.rn_patterns_file]
    raw_ref = docpact_cfg.get("rn_patterns_file")
    if isinstance(raw_ref, str) and raw_ref.strip():
        path = _resolver_ruta(root, raw_ref)
        if path is not None and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
                logger.warning("No se pudo leer %s: %s", path, exc)
                return (
                    {},
                    "docpact.toml",
                    f"rn_patterns_file '{raw_ref}' no se pudo leer: {exc}",
                )
            return _parse_patterns_json(data), "docpact.toml", ""
        # Declarado explícitamente pero ausente: no se hereda ningún patrón
        # de otro proyecto; el motivo se expone en el resultado.
        logger.warning("rn_patterns_file no encontrado: %s", raw_ref)
        return (
            {},
            "",
            (
                f"docpact.toml declara rn_patterns_file='{raw_ref}' pero ese "
                "archivo no existe en el proyecto"
            ),
        )

    # 2. docpact.toml [docpact.rn_patrones]
    inline = docpact_cfg.get("rn_patrones")
    if isinstance(inline, dict):
        patterns = {
            str(rn_id): spec for rn_id, spec in inline.items() if _es_patron(spec)
        }
        return patterns, "docpact.toml", ""

    # 3. .docpact/rn_patterns.json
    default_file = root / ".docpact" / "rn_patterns.json"
    if default_file.is_file():
        try:
            data = json.loads(default_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            logger.warning("No se pudo leer %s: %s", default_file, exc)
            return (
                {},
                ".docpact/rn_patterns.json",
                f"el archivo de patrones '{default_file.name}' no se pudo leer: {exc}",
            )
        return _parse_patterns_json(data), ".docpact/rn_patterns.json", ""

    # 4. Proyecto con catálogo propio: no se heredan patrones ajenos.
    if catalogo_existe(root):
        return {}, "", ""

    # 5. Fallback público: patrones embebidos íntegros.
    return dict(RN_PATTERNS), "embebido", ""


def _get_patterns(project_root: Path | None = None) -> dict[str, dict]:
    """Obtiene los patrones RN del proyecto.

    Sin cache: la configuración se relee en cada llamada para que un cambio
    en .docpact/rn_patterns.json o docpact.toml se refleje de inmediato.
    """
    return _cargar_patrones(project_root)[0]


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


def _motivo_sin_patron(
    rn_id: str,
    root: Path,
    catalogo: dict[str, dict],
    fuente: str,
) -> str:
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
    if fuente:
        return (
            f"No hay patron de verificacion definido para {rn_id} en la "
            f"configuracion del proyecto (fuente: {fuente}). "
            f"Fuentes consultadas: {fuentes}."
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
    patterns, fuente, error = _cargar_patrones(root)
    pattern = patterns.get(rn_id)

    if pattern is None:
        catalogo, catalogo_error = cargar_catalogo_detalle(root)
        motivos: list[str] = []
        if error:
            motivos.append(error)
        motivos.append(_motivo_sin_patron(rn_id, root, catalogo, fuente))
        if catalogo_error:
            motivos.append(
                f"El catálogo explícito tampoco se pudo leer: {catalogo_error}"
            )
        return {
            "rn_id": rn_id,
            "description": "",
            "file": "",
            "status": "NO_PATTERN",
            "found": [],
            "missing": [],
            "order": "",
            "reason": ". ".join(motivos),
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
            "pattern_source": fuente,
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
            "pattern_source": fuente,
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
        "pattern_source": fuente,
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
