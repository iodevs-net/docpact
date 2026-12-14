"""Lee RN-XXX desde docs/reglas-del-negocio/REGISTRO.md y del catalogo explicito.

Retorna dict RN_ID -> descripcion para enriquecer CONTRATOs.
Ademas provee funciones de cross-reference para detectar:
- rns_fake: declaradas en CONTRATOS pero NO existen en REGISTRO
- rns_huerfanas: existen en REGISTRO pero NO aparecen en ningun CONTRATO

Cuando el proyecto declara un catalogo explicito de reglas
('.agents/registry/rules.json'), ese catalogo es la fuente de verdad de
reglas declaradas: aporta 'files', 'test_file', 'has_test', 'status' y la
descripcion canonica de cada RN.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from docpact.models.contrato import ReglaNegocio

logger = logging.getLogger("docpact.rn_registry")


# IDs que NO cuentan como "reales" - son placeholders, work-in-progress, etc.
# El audit los excluye de las estadisticas para no inflar las metricas.
_RN_PLACEHOLDERS = re.compile(r"^RN-(?:XXX|NO-APLICA|TBD|WIP)$", re.IGNORECASE)

# Rutas (relativas a la raiz del proyecto) donde puede vivir el catalogo
# explicito de reglas de negocio.
CATALOG_PATHS: tuple[str, ...] = (".agents/registry/rules.json",)


# ── Catalogo explicito ──────────────────────────────────────────────────────


def _read_json_file(path: Path) -> tuple[object | None, str]:
    """Lee un JSON devolviendo (datos, motivo_del_error).

    Never throws: un catalogo ilegible o corrupto se reporta como error y la
    funcion devuelve (None, motivo) para que el consumidor decida.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "el archivo no existe"
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"el archivo no es legible ({type(exc).__name__})"
    try:
        return json.loads(raw), ""
    except json.JSONDecodeError as exc:
        return None, f"JSON invalido ({exc.msg} en linea {exc.lineno})"


def _as_str_list(value: object) -> list[str]:
    """Normaliza un valor a lista de strings no vacios."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return []


def _normalizar_entrada_catalogo(rn_id: str, raw: object) -> dict:
    """Normaliza una entrada cruda del catalogo a una forma estable."""
    data: dict = raw if isinstance(raw, dict) else {}
    test_file = data.get("test_file") or data.get("test") or ""
    if not isinstance(test_file, str):
        test_file = ""
    has_test = data.get("has_test")
    if not isinstance(has_test, bool):
        has_test = bool(test_file)
    description = (
        data.get("must")
        or data.get("description")
        or data.get("descripcion")
        or ""
    )
    return {
        "code": str(data.get("code") or data.get("id") or rn_id),
        "domain": str(data.get("domain") or ""),
        "description": str(description),
        "files": _as_str_list(data.get("files") or data.get("archivos")),
        "test_file": test_file,
        "has_test": has_test,
        "status": str(data.get("status") or ""),
        "keywords": _as_str_list(data.get("keywords") or data.get("palabras_clave")),
    }


def _entradas_catalogo(datos: object) -> dict[str, object]:
    """Normaliza las formas aceptadas del catalogo a {RN_ID: entrada_cruda}."""
    if isinstance(datos, list):
        items = []
        for item in datos:
            if isinstance(item, dict):
                key = str(item.get("code") or item.get("id") or "")
                if key:
                    items.append((key, item))
        return dict(items)
    if not isinstance(datos, dict):
        return {}
    if isinstance(datos.get("rules"), (dict, list)):
        return _entradas_catalogo(datos["rules"])
    return {str(k): v for k, v in datos.items()}


def cargar_catalogo_detalle(project_root: str | Path) -> tuple[dict[str, dict], str]:
    """Carga el catalogo explicito devolviendo (catalogo, error).

    Busca '.agents/registry/rules.json' (relativo a project_root) y devuelve
    {RN_ID: {code, domain, description, files, test_file, has_test, status,
    keywords}}. Si el catalogo no existe queda vacio y sin error. Si existe
    pero es ilegible o corrupto devuelve ({}, motivo) con el motivo concreto:
    el problema se expone al consumidor en vez de quedar solo en el log.
    """
    root = Path(project_root)
    for rel in CATALOG_PATHS:
        path = root / rel
        if not path.exists():
            continue
        datos, error = _read_json_file(path)
        if error:
            logger.warning("Catalogo de RNs ilegible en %s: %s", path, error)
            return {}, f"{rel}: {error}"
        entradas = _entradas_catalogo(datos)
        catalogo: dict[str, dict] = {}
        for rn_id, raw in entradas.items():
            catalogo[rn_id] = _normalizar_entrada_catalogo(rn_id, raw)
        logger.debug("Catalogo de RNs cargado desde %s: %d reglas", path, len(catalogo))
        return catalogo, ""
    return {}, ""


def cargar_catalogo(project_root: str | Path) -> dict[str, dict]:
    """Carga el catalogo explicito de reglas de negocio del proyecto.

    Si el catalogo existe pero es ilegible se registra un warning y se
    devuelve vacio (nunca se inventa). Usar cargar_catalogo_detalle cuando
    el consumidor necesita el motivo del error.
    """
    catalogo, _error = cargar_catalogo_detalle(project_root)
    return catalogo


def catalogo_existe(project_root: str | Path) -> bool:
    """True si el proyecto declara un catalogo explicito de reglas."""
    root = Path(project_root)
    return any((root / rel).exists() for rel in CATALOG_PATHS)


def descripcion_catalogo(catalogo: dict[str, dict], rn_id: str) -> str:
    """Descripcion canonica de una RN en el catalogo (o "" si no esta)."""
    entry = catalogo.get(rn_id)
    if not entry:
        return ""
    return str(entry.get("description") or "")


# ── Normalizacion de IDs ───────────────────────────────────────────────────


def tokens_rn_id(rn_id: str) -> tuple[str, ...]:
    """Divide un ID (o pista) de RN en tokens normalizados.

    El prefijo 'RN' se descarta para poder comparar un ID canonico con una
    pista de nombre de archivo:

    'RN-BIT-001' -> ('BIT', '001'); 'bit_001' -> ('BIT', '001');
    'horas_002_email' -> ('HORAS', '002', 'EMAIL').
    """
    partes = [p for p in re.split(r"[^0-9A-Za-z]+", rn_id) if p]
    tokens = [p.upper() for p in partes]
    if len(tokens) > 1 and tokens[0] == "RN":
        tokens = tokens[1:]
    return tuple(tokens)


def cargar_registro(project_root: str | Path) -> dict[str, str]:
    """Parsea REGISTRO.md y retorna {RN_ID: descripcion}.

    Si el proyecto declara un catalogo explicito, las reglas que no aparecen
    en REGISTRO.md se agregan con la descripcion del catalogo (para no marcar
    como 'fake' una regla que si esta declarada canonicamente).
    """
    root = Path(project_root)
    ruta = root / "docs" / "reglas-del-negocio" / "REGISTRO.md"
    resultados: dict[str, str] = {}

    if ruta.exists():
        content = ruta.read_text(encoding="utf-8")
        for match in re.finditer(r"\|\s*(RN-[\w-]+)\s*\|\s*([^|]+)", content):
            rn_id = match.group(1).strip()
            desc = match.group(2).strip().replace("`", "")
            if rn_id and desc:
                resultados[rn_id] = desc

    for rn_id, entry in cargar_catalogo(root).items():
        if rn_id not in resultados:
            desc = str(entry.get("description") or "")
            if desc:
                resultados[rn_id] = desc

    return resultados


def enriquecer_rn(
    rn_list: list[ReglaNegocio],
    project_root: Path,
) -> list[ReglaNegocio]:
    """Retorna nueva lista con descripciones desde REGISTRO.md."""
    registro = cargar_registro(project_root)
    result = []
    for rn in rn_list:
        if rn.id in registro and not rn.descripcion:
            result.append(ReglaNegocio(id=rn.id, descripcion=registro[rn.id]))
        else:
            result.append(rn)
    return result


def es_rn_placeholder(rn_id: str) -> bool:
    """True si el ID es un placeholder (RN-XXX, RN-NO-APLICA, etc.) y no una regla real."""
    return bool(_RN_PLACEHOLDERS.match(rn_id))


# ── Cross-reference: detectar mentiras y olvidos ──


@dataclass
class RNFakeHallazgo:
    """Una RN declarada en CONTRATO pero que NO existe en REGISTRO.md.

    Esto indica una MENTIRA del agente: declaro una regla que no existe
    en la documentacion canonica. Debe corregirse.
    """

    rn_id: str
    archivo: str
    linea: int
    funcion: str
    sugerencia: str = "Verificar si la RN existe en docs/reglas-del-negocio/REGISTRO.md. Si no existe, agregarla o quitarla del CONTRATO."


@dataclass
class RNHuerfanaHallazgo:
    """Una RN que existe en REGISTRO.md pero NO aparece en ningun CONTRATO.

    Esto indica un OLVIDO: la regla esta documentada pero no implementada
    (o no se declaro en el CONTRATO). Debe cubrirse.
    """

    rn_id: str
    descripcion: str
    sugerencia: str = "Si la regla esta implementada, agregar 'rn: [RN-XXX]' al CONTRATO de la funcion que la implementa. Si NO esta implementada, marcarla como 'pendiente' en REGISTRO.md."


@dataclass
class ResultadoCrossRef:
    """Resultado completo del cross-reference entre CONTRATOS y REGISTRO."""

    rns_fake: list[RNFakeHallazgo] = field(default_factory=list)
    rns_huerfanas: list[RNHuerfanaHallazgo] = field(default_factory=list)
    rns_placeholders: list[str] = field(default_factory=list)  # excluidas de fake

    @property
    def total_fake(self) -> int:
        return len(self.rns_fake)

    @property
    def total_huerfanas(self) -> int:
        return len(self.rns_huerfanas)

    def es_sano(self) -> bool:
        """True si no hay RNs fake y todas las RNs del REGISTRO estan cubiertas."""
        return self.total_fake == 0 and self.total_huerfanas == 0


def crossref_contratos_registro(
    contratos: list,  # list[ContratoExtraido]
    project_root: str | Path,
) -> ResultadoCrossRef:
    """Cruza las RNs declaradas en CONTRATOS contra el REGISTRO.md canonico.

    Detecta:
    - rns_fake: declaradas en CONTRATOS pero NO en REGISTRO
    - rns_huerfanas: en REGISTRO pero NO en ningun CONTRATO
    - rns_placeholders: RN-XXX, RN-NO-APLICA, etc. (excluidas del conteo)

    Args:
        contratos: Lista de ContratoExtraido del proyecto (de check_proyecto).
        project_root: Raiz del proyecto (donde esta docs/reglas-del-negocio/).

    Returns:
        ResultadoCrossRef con las RNs problematicas.
    """
    registro = cargar_registro(project_root)
    resultado = ResultadoCrossRef()

    # Set de RNs declaradas en CONTRATOS (excluyendo placeholders)
    rns_en_contratos: set[str] = set()
    for c in contratos:
        if not c.contrato:
            continue
        for rn in c.contrato.rn:
            rn_id = rn.id
            if es_rn_placeholder(rn_id):
                if rn_id not in resultado.rns_placeholders:
                    resultado.rns_placeholders.append(rn_id)
                continue
            rns_en_contratos.add(rn_id)
            if rn_id not in registro:
                # MENTIRA: declarada en codigo pero no en documentacion
                resultado.rns_fake.append(
                    RNFakeHallazgo(
                        rn_id=rn_id,
                        archivo=c.archivo,
                        linea=c.linea,
                        funcion=c.funcion,
                    )
                )

    # RNs huerfanas: en REGISTRO pero no en CONTRATOS
    for rn_id, descripcion in sorted(registro.items()):
        if es_rn_placeholder(rn_id):
            continue
        if rn_id not in rns_en_contratos:
            resultado.rns_huerfanas.append(
                RNHuerfanaHallazgo(rn_id=rn_id, descripcion=descripcion)
            )

    return resultado
