#!/usr/bin/env python3
"""
Genera version.json y publica una nueva version de Sheken drinks.

Uso rapido:
    python publicar_version.py --version 1.0.1 --repo USUARIO/REPO --notas "Correcciones" --build --publicar

Sin --build usa el dist\\ShekenDrinks.exe que ya exista.
Sin --publicar solo genera los archivos y muestra los pasos manuales.
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
FUENTE = BASE_DIR / "negocio.py"
EXE = BASE_DIR / "dist" / "ShekenDrinks.exe"
VERSION_JSON = BASE_DIR / "dist" / "version.json"
CONFIG_DIST = BASE_DIR / "dist" / "actualizacion.json"
CONFIG_RAIZ = BASE_DIR / "actualizacion.json"
NOMBRE_EXE = "ShekenDrinks.exe"

RE_VERSION = re.compile(r"^\d+(?:\.\d+){0,3}$")
RE_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def leer_version_fuente():
    texto = FUENTE.read_text(encoding="utf-8")
    coincidencia = re.search(r'(?m)^APP_VERSION\s*=\s*"([^"]+)"', texto)
    if not coincidencia:
        raise SystemExit("No se encontro APP_VERSION en negocio.py.")
    return coincidencia.group(1)


def actualizar_version_fuente(version):
    texto = FUENTE.read_text(encoding="utf-8")
    nuevo, cantidad = re.subn(
        r'(?m)^APP_VERSION\s*=\s*"[^"]+"',
        f'APP_VERSION = "{version}"',
        texto,
        count=1,
    )
    if cantidad != 1:
        raise SystemExit("No se pudo actualizar APP_VERSION en negocio.py.")
    FUENTE.write_text(nuevo, encoding="utf-8")


def sha256_archivo(ruta):
    hash_calculado = hashlib.sha256()
    with open(ruta, "rb") as archivo:
        for bloque in iter(lambda: archivo.read(1024 * 1024), b""):
            hash_calculado.update(bloque)
    return hash_calculado.hexdigest()


def inferir_repo():
    for ruta in (CONFIG_RAIZ, CONFIG_DIST):
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8-sig"))
            url = str(datos.get("url_version") or "")
        except (OSError, ValueError):
            continue
        coincidencia = re.search(r"github\.com/([^/]+/[^/]+)/releases/", url)
        if coincidencia:
            return coincidencia.group(1)
    return ""


def ejecutar_build():
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        raise SystemExit(
            "PyInstaller no esta instalado.\n"
            "Instalalo con:  python -m pip install --upgrade pyinstaller"
        )

    comando = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "ShekenDrinks",
        "--distpath",
        str(BASE_DIR / "dist"),
        "--workpath",
        str(BASE_DIR / "build"),
        "--specpath",
        str(BASE_DIR / "build"),
        str(FUENTE),
    ]
    icono = BASE_DIR / "icono.ico"
    if icono.exists():
        comando[4:4] = ["--icon", str(icono)]
    print("Compilando:", " ".join(comando))
    subprocess.run(comando, cwd=str(BASE_DIR), check=True)


def main():
    parser = argparse.ArgumentParser(
        description="Genera version.json y publica una version de Sheken drinks."
    )
    parser.add_argument("--version", required=True, help="Version nueva, por ejemplo 1.0.1")
    parser.add_argument("--repo", default="", help="Repositorio de GitHub: USUARIO/REPO")
    parser.add_argument("--notas", default="", help="Novedades que vera el cliente")
    parser.add_argument("--build", action="store_true", help="Compila el .exe antes de publicar")
    parser.add_argument("--publicar", action="store_true", help="Crea el release con GitHub CLI (gh)")
    parser.add_argument("--exe", default=str(EXE), help="Ruta del ejecutable ya compilado")
    args = parser.parse_args()

    version = args.version.strip()
    if not RE_VERSION.fullmatch(version):
        raise SystemExit("Version invalida. Usa un formato como 1.0.0 o 1.0.1.")

    if args.build:
        print(f"Actualizando APP_VERSION a {version}...")
        actualizar_version_fuente(version)
        ejecutar_build()
        leeme = BASE_DIR / "LEEME_CLIENTE.txt"
        if leeme.exists():
            shutil.copy2(leeme, BASE_DIR / "dist" / "LEEME.txt")
    else:
        actual_en_fuente = leer_version_fuente()
        if actual_en_fuente != version:
            raise SystemExit(
                f"APP_VERSION en negocio.py es {actual_en_fuente} pero pediste {version}.\n"
                "Usa --build para actualizarla y compilar, o cambia APP_VERSION a mano."
            )

    exe = Path(args.exe).resolve()
    if not exe.exists():
        raise SystemExit(
            f"No existe el ejecutable:\n{exe}\n\n"
            "Compilalo primero con construir_exe.bat o agrega --build."
        )
    if not args.build and exe.stat().st_mtime < FUENTE.stat().st_mtime:
        print(
            "ADVERTENCIA: el ejecutable es mas viejo que negocio.py.\n"
            "Puede que no incluya los ultimos cambios. Conviene usar --build.\n"
        )

    if not args.repo:
        args.repo = inferir_repo()
    if not args.repo:
        raise SystemExit(
            "Falta --repo USUARIO/REPO.\n"
            "Ejemplo: python publicar_version.py --version 1.0.1 --repo miUsuario/miRepo --build"
        )
    if not RE_REPO.fullmatch(args.repo):
        raise SystemExit("El repositorio debe tener el formato USUARIO/REPO.")

    digest = sha256_archivo(exe)
    tamano = exe.stat().st_size
    notas = args.notas.strip() or f"Version {version}"
    url_descarga = f"https://github.com/{args.repo}/releases/download/v{version}/{NOMBRE_EXE}"
    url_version = f"https://github.com/{args.repo}/releases/latest/download/version.json"

    info = {
        "version": version,
        "archivo": NOMBRE_EXE,
        "url": url_descarga,
        "sha256": digest,
        "tamano": tamano,
        "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "notas": notas,
    }
    VERSION_JSON.parent.mkdir(parents=True, exist_ok=True)
    VERSION_JSON.write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    config = {
        "url_version": url_version,
        "verificar_al_iniciar": True,
        "timeout_segundos": 10,
    }
    CONFIG_DIST.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        CONFIG_RAIZ.write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass

    print()
    print("=" * 62)
    print(f"Version preparada: {version}")
    print(f"Ejecutable:        {exe}")
    print(f"Tamano:            {tamano / 1048576:.1f} MB")
    print(f"SHA-256:           {digest}")
    print(f"version.json:      {VERSION_JSON}")
    print(f"actualizacion.json:{CONFIG_DIST}")
    print("=" * 62)
    print()
    print("Direccion estable para configurar en cada cliente:")
    print(f"  {url_version}")
    print()

    if not args.publicar:
        print("Para publicarlo en GitHub, hace una de estas dos cosas:")
        print()
        print("A) Con GitHub CLI instalado y autenticado (gh auth login):")
        print(
            f'   gh release create v{version} "{exe}" "{VERSION_JSON}" '
            f'--title "v{version}" --notes "{notas}"'
        )
        print()
        print("B) Desde la web de GitHub:")
        print("   1. Entra a https://github.com/%s/releases/new" % args.repo)
        print(f"   2. Crea el tag v{version}")
        print(f"   3. Subi {exe.name} y version.json como archivos del release")
        print(f"   4. Publica el release")
        print()
        print("El repositorio debe ser publico para que la app pueda descargar sin login.")
        return 0

    gh = shutil.which("gh")
    if not gh:
        print("ERROR: no se encontro GitHub CLI (gh) en PATH.")
        print("Instalalo desde https://cli.github.com/ y ejecuta: gh auth login")
        print("O segui los pasos manuales de arriba.")
        return 1

    comando = [
        gh,
        "release",
        "create",
        f"v{version}",
        str(exe),
        str(VERSION_JSON),
        "--title",
        f"v{version}",
        "--notes",
        notas,
    ]
    print("Ejecutando:", " ".join(comando))
    resultado = subprocess.run(comando, cwd=str(BASE_DIR))
    if resultado.returncode != 0:
        print()
        print("No se pudo crear el release. Si ya existe, subi los archivos con:")
        print(
            f'  gh release upload v{version} "{exe}" "{VERSION_JSON}" --clobber'
        )
        return resultado.returncode

    print()
    print("Publicado. La app va a detectar la version nueva en el proximo chequeo.")
    print(f"Release: https://github.com/{args.repo}/releases/tag/v{version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
