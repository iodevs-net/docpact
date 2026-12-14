"""Tests del indice de dependencias reales del proyecto (rn_vinculo).

El indice responde: en que archivo vive el simbolo que una prueba importa y
ejercita, y que modulos importa cada archivo. Con eso se puede exigir una
DEPENDENCIA REAL entre lo declarado y lo ejercido, en lugar de la simple
pertenencia a un paquete.
"""

from __future__ import annotations

import textwrap
from pathlib import Path, PurePosixPath

from docpact.checker.rn_vinculo import (
    construir_indice,
    modulos_de_ruta,
    paquete_de_ruta,
)


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def test_modulos_de_ruta_sin_prefijo_generico() -> None:
    """'soporte/services/horas.py' representa 'horas' y 'soporte.services.horas'."""
    assert modulos_de_ruta(PurePosixPath("soporte/services/horas.py")) == {
        "horas",
        "soporte.services.horas",
    }


def test_paquete_de_ruta_ignora_contenedores_genericos() -> None:
    """'tests/rn/x.py' no identifica un paquete del proyecto."""
    assert paquete_de_ruta(PurePosixPath("tests/rn/x.py")) == ""


def test_indice_localiza_el_definidor_de_un_simbolo(tmp_path: Path) -> None:
    """El definidor real de un simbolo se resuelve a su archivo."""
    _write(tmp_path / "servicios" / "ayuda.py", "def otra_cosa(valor):\n    return valor\n")
    indice = construir_indice(tmp_path)
    assert indice.definidor_de("otra_cosa") == "servicios/ayuda.py"


def test_definidor_inexistente_es_none(tmp_path: Path) -> None:
    """Un simbolo que nadie define no tiene definidor."""
    _write(tmp_path / "app.py", "def validar(valor):\n    return valor\n")
    indice = construir_indice(tmp_path)
    assert indice.definidor_de("no_existe") is None


def test_definidor_ambiguo_se_desambigua_por_modulo(tmp_path: Path) -> None:
    """Con dos definiciones, el modulo importado desambigua; si no, no hay vinculo."""
    _write(tmp_path / "a.py", "def comun(valor):\n    return valor\n")
    _write(tmp_path / "b.py", "def comun(valor):\n    return valor\n")
    indice = construir_indice(tmp_path)
    assert indice.definidor_de("comun") is None
    assert indice.definidor_de("comun", "b") == "b.py"


def test_modulos_importados_resuelve_import_relativo(tmp_path: Path) -> None:
    """'from .ayuda import x' resuelve al modulo del proyecto que lo define."""
    _write(
        tmp_path / "servicios" / "notificaciones.py",
        """
        from .ayuda import otra_cosa


        def crear(texto):
            return texto
        """,
    )
    indice = construir_indice(tmp_path)
    assert "servicios.ayuda" in indice.modulos_importados("servicios/notificaciones.py")


def test_depende_de_detecta_el_import_real(tmp_path: Path) -> None:
    """La dependencia se comprueba contra los imports reales del archivo."""
    _write(
        tmp_path / "servicios" / "notificaciones.py",
        """
        from .ayuda import otra_cosa


        def crear(texto):
            return texto
        """,
    )
    indice = construir_indice(tmp_path)
    assert indice.depende_de("servicios/notificaciones.py", {"servicios.ayuda"}) is True
    assert indice.depende_de("servicios/notificaciones.py", {"otro.modulo"}) is False


def test_depende_de_es_falso_para_el_propio_modulo(tmp_path: Path) -> None:
    """Un archivo no depende de si mismo: no puede acreditar su propio simbolo."""
    _write(tmp_path / "app.py", "def validar(valor):\n    return valor\n")
    indice = construir_indice(tmp_path)
    assert indice.depende_de("app.py", {"app"}) is False
