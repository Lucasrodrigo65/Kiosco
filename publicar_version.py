#!/usr/bin/env python3
"""
Genera version.json y publica una nueva version de Sheken drinks.

Uso rapido:
    python publicar_version.py --version 1.0.1 --repo USUARIO/REPO --notas "Correcciones" --build --publicar

Sin --build usa el dist\\ShekenDrinks.exe que ya exista.
Sin --publicar solo genera los archivos y muestra los pasos manuales.
Con --publicar usa GitHub CLI (gh) si esta instalado; si no, la API de GitHub
con las credenciales que git ya tiene guardadas.
Siempre genera ademas el ZIP de instalacion para clientes nuevos.
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
FUENTE = BASE_DIR / "negocio.py"
EXE = BASE_DIR / "dist" / "ShekenDrinks.exe"
VERSION_JSON = BASE_DIR / "dist" / "version.json"
CONFIG_DIST = BASE_DIR / "dist" / "actualizacion.json"
CONFIG_RAIZ = BASE_DIR / "actualizacion.json"
LEEME_ORIGEN = BASE_DIR / "LEEME_CLIENTE.txt"
LEEME_DIST = BASE_DIR / "dist" / "LEEME.txt"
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


def crear_paquete_cliente(version, exe):
    """Arma el ZIP que recibe un cliente nuevo: exe + config + instructivo."""
    if LEEME_ORIGEN.exists():
        LEEME_DIST.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(LEEME_ORIGEN, LEEME_DIST)
    destino = BASE_DIR / "dist" / f"ShekenDrinks_instalacion_{version}.zip"
    if destino.exists():
        destino.unlink()
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as paquete:
        paquete.write(exe, NOMBRE_EXE)
        paquete.write(CONFIG_DIST, "actualizacion.json")
        if LEEME_DIST.exists():
            paquete.write(LEEME_DIST, "LEEME.txt")
    return destino


def token_github():
    """Toma el token que git ya usa para GitHub (credential helper)."""
    try:
        salida = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    for linea in salida.stdout.splitlines():
        if linea.startswith("password="):
            return linea.split("=", 1)[1].strip()
    return ""


def api_github(url, token, metodo="GET", cuerpo=None, raw=None,
               content_type="application/json", permitir_404=False):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ShekenDrinks-publisher",
    }
    datos = None
    if cuerpo is not None:
        datos = json.dumps(cuerpo).encode("utf-8")
        headers["Content-Type"] = content_type
    elif raw is not None:
        datos = raw
        headers["Content-Type"] = content_type
    pedido = urllib.request.Request(url, data=datos, headers=headers, method=metodo)
    try:
        with urllib.request.urlopen(pedido, timeout=300) as respuesta:
            texto = respuesta.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        detalle = error.read().decode("utf-8", "replace")
        if error.code == 404 and permitir_404:
            return None
        raise RuntimeError(f"Error HTTP {error.code} en {url}:\n{detalle}") from error
    if not texto.strip():
        return {}
    try:
        return json.loads(texto)
    except ValueError:
        return {}


def publicar_con_api(repo, version, notas, archivos, token):
    """Crea (o completa) el release usando la API, sin necesitar gh."""
    tag = f"v{version}"
    raiz = f"https://api.github.com/repos/{repo}/releases"
    release = api_github(f"{raiz}/tags/{tag}", token, permitir_404=True)
    if not release:
        release = api_github(
            raiz,
            token,
            metodo="POST",
            cuerpo={
                "tag_name": tag,
                "target_commitish": "main",
                "name": f"Sheken Drinks {tag}",
                "body": notas,
                "draft": False,
                "prerelease": False,
            },
        )
        print("Release creado:", release["html_url"])
    else:
        print("El release ya existia, se actualizan sus archivos:", release["html_url"])

    existentes = {asset["name"]: asset["id"] for asset in release.get("assets", [])}
    subida = release["upload_url"].split("{", 1)[0]

    for archivo in archivos:
        archivo = Path(archivo)
        if not archivo.exists():
            raise RuntimeError(f"Falta el archivo: {archivo}")
        if archivo.name in existentes:
            print("Reemplazando", archivo.name, "...")
            api_github(
                f"https://api.github.com/repos/{repo}/releases/assets/"
                f"{existentes[archivo.name]}",
                token,
                metodo="DELETE",
            )
        datos = archivo.read_bytes()
        tipo = {
            ".exe": "application/octet-stream",
            ".json": "application/json",
            ".zip": "application/zip",
        }.get(archivo.suffix.lower(), "application/octet-stream")
        print(f"Subiendo {archivo.name} ({len(datos)} bytes)...")
        resultado = api_github(
            f"{subida}?name={archivo.name}",
            token,
            metodo="POST",
            raw=datos,
            content_type=tipo,
        )
        print("  OK:", resultado.get("browser_download_url", archivo.name))

    print()
    print("Publicado. La app va a detectar la version nueva en el proximo chequeo.")
    print(f"Release: https://github.com/{repo}/releases/tag/{tag}")
    return 0


def publicar_con_gh(gh, repo, version, notas, archivos):
    comando = [
        gh,
        "release",
        "create",
        f"v{version}",
        *[str(archivo) for archivo in archivos],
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
            f'  gh release upload v{version} '
            + " ".join(f'"{archivo}"' for archivo in archivos)
            + " --clobber"
        )
        return resultado.returncode

    print()
    print("Publicado. La app va a detectar la version nueva en el proximo chequeo.")
    print(f"Release: https://github.com/{repo}/releases/tag/v{version}")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Genera version.json y publica una version de Sheken drinks."
    )
    parser.add_argument("--version", required=True, help="Version nueva, por ejemplo 1.0.1")
    parser.add_argument("--repo", default="", help="Repositorio de GitHub: USUARIO/REPO")
    parser.add_argument("--notas", default="", help="Novedades que vera el cliente")
    parser.add_argument("--build", action="store_true", help="Compila el .exe antes de publicar")
    parser.add_argument(
        "--publicar",
        action="store_true",
        help="Crea el release (usa gh si esta; si no, la API de GitHub)",
    )
    parser.add_argument("--exe", default=str(EXE), help="Ruta del ejecutable ya compilado")
    args = parser.parse_args()

    version = args.version.strip()
    if not RE_VERSION.fullmatch(version):
        raise SystemExit("Version invalida. Usa un formato como 1.0.0 o 1.0.1.")

    if args.build:
        print(f"Actualizando APP_VERSION a {version}...")
        actualizar_version_fuente(version)
        ejecutar_build()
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

    paquete = crear_paquete_cliente(version, exe)

    print()
    print("=" * 62)
    print(f"Version preparada: {version}")
    print(f"Ejecutable:        {exe}")
    print(f"Tamano:            {tamano / 1048576:.1f} MB")
    print(f"SHA-256:           {digest}")
    print(f"version.json:      {VERSION_JSON}")
    print(f"actualizacion.json:{CONFIG_DIST}")
    print(f"Paquete cliente:   {paquete}")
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
            f'"{paquete}" --title "v{version}" --notes "{notas}"'
        )
        print()
        print("B) Desde la web de GitHub:")
        print("   1. Entra a https://github.com/%s/releases/new" % args.repo)
        print(f"   2. Crea el tag v{version}")
        print(f"   3. Subi {exe.name}, version.json y el ZIP como archivos del release")
        print("   4. Publica el release")
        print()
        print("El repositorio debe ser publico para que la app pueda descargar sin login.")
        return 0

    archivos = [exe, VERSION_JSON, paquete]

    gh = shutil.which("gh")
    if gh:
        return publicar_con_gh(gh, args.repo, version, notas, archivos)

    print("GitHub CLI no esta instalado; se publica con la API de GitHub.")
    token = token_github()
    if not token:
        print("ERROR: no hay credenciales de GitHub guardadas en git.")
        print("Configuralas con: gh auth login   (o guarda un token con git credential)")
        print("O segui los pasos manuales de arriba.")
        return 1
    try:
        return publicar_con_api(args.repo, version, notas, archivos, token)
    except RuntimeError as error:
        print()
        print("No se pudo publicar:", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
