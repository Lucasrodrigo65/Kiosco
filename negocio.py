"""
Sistema de kiosco "Sheken drinks"
Punto de venta, inventario, promos, auditoría y contabilidad en una sola aplicación de escritorio.

Requisitos: Python 3.10+ (tkinter incluido). No usa librerías externas.
Ejecutar:  pythonw negocio.py  (o doble clic en iniciar.bat)
"""

import csv
import ctypes
import hashlib
import hmac
import io
import json
import logging
import logging.handlers
import os
import queue
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from xml.etree import ElementTree as ET

# Cuando la app corre como .exe (PyInstaller), los datos deben vivir junto al
# ejecutable y no dentro de la carpeta temporal de extracción.
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

DB_FILE = BASE_DIR / "sistema_negocio.db"
BACKUP_DIR = BASE_DIR / "backups"
LOG_FILE = BASE_DIR / "sistema.log"

APP_NAME = "Sheken drinks"
APP_SUBTITLE = "Sistema de kiosco"
APP_VERSION = "1.0.1"

DEFAULT_RETENCION_DIARIOS = 45
DEFAULT_RETENCION_EVENTOS = 25
DEFAULT_AUTO_LOCK_MIN = 5
DEFAULT_RETENCION_AUDITORIA_DIAS = 90
AUTO_BACKUP_CHECK_MS = 15 * 60 * 1000
AUTO_BACKUP_REFRESH_SEC = 60 * 60
WINDOWS_BACKUP_TASK_NAME = "ShekenKioscoBackupDiario"

_RE_BACKUP_DIARIO = re.compile(r"^sistema_negocio_(\d{4}-\d{2}-\d{2})\.db$")
_RE_BACKUP_EVENTO = re.compile(r"^sistema_negocio_(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2})_(.+)\.db$")


def _configurar_logger():
    logger = logging.getLogger("kiosco")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    try:
        handler = logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    except OSError:
        pass
    return logger


LOGGER = _configurar_logger()

# Paleta
BG = "#eef2f7"
CARD = "#ffffff"
TEXT = "#1f2937"
MUTED = "#6b7280"
BORDER = "#dbe1e8"
PRIMARY = "#2563eb"
PRIMARY_DARK = "#1d4ed8"
SUCCESS = "#16a34a"
SUCCESS_DARK = "#15803d"
DANGER = "#dc2626"
DANGER_DARK = "#b91c1c"
WARNING = "#d97706"
DARK = "#0f172a"
STRIPE = "#f8fafc"
LOW_BG = "#fef3c7"
LOW_FG = "#92400e"
OUT_BG = "#fee2e2"
OUT_FG = "#991b1b"
INACTIVE_BG = "#f1f5f9"
INACTIVE_FG = "#94a3b8"
PROMO_BG = "#ede9fe"
PROMO_FG = "#5b21b6"

FONT = "Segoe UI"
FONT_MONO = "Consolas"

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def formato_moneda(valor):
    try:
        valor = float(valor or 0)
    except (TypeError, ValueError):
        valor = 0.0
    texto = f"{valor:,.2f}"
    return "$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


def parsear_numero(texto):
    """Acepta 1500, 1500,50, 1.500,50 y $ 1.500."""
    if isinstance(texto, (int, float)):
        return float(texto)
    s = str(texto).strip().replace("$", "").replace(" ", "")
    if not s:
        raise ValueError("valor vacio")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif s.count(".") > 1 or (s.count(".") == 1 and len(s.split(".")[1]) == 3):
        s = s.replace(".", "")
    return float(s)


def parsear_entero(texto):
    return int(round(parsear_numero(texto)))


def calcular_margen(precio, costo):
    """Devuelve (ganancia_pesos, porcentaje_margen_sobre_costo)."""
    precio = float(precio or 0)
    costo = float(costo or 0)
    ganancia = round(precio - costo, 2)
    if costo > 0:
        porcentaje = (ganancia / costo) * 100.0
    elif precio > 0:
        porcentaje = 100.0
    else:
        porcentaje = 0.0
    return ganancia, porcentaje


# ---------------------------------------------------------------------------
# Actualizaciones de la aplicación (versión .exe para Windows)
# ---------------------------------------------------------------------------
UPDATE_CONFIG_FILE = "actualizacion.json"
UPDATE_MAX_JSON_BYTES = 1_000_000
UPDATE_MAX_DOWNLOAD_BYTES = 300 * 1024 * 1024
UPDATE_USER_AGENT = f"{APP_NAME}/{APP_VERSION}"

UPDATE_DEFAULTS = {
    "url_version": "",
    "verificar_al_iniciar": True,
    "timeout_segundos": 10,
}


class ActualizacionCancelada(Exception):
    """La descarga fue cancelada por el usuario."""


def _config_bool(valor, default=True):
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)):
        return bool(valor)
    if isinstance(valor, str):
        return valor.strip().lower() not in ("", "0", "false", "no", "off")
    return default


def archivo_config_actualizacion(base_dir=None):
    return Path(base_dir or BASE_DIR) / UPDATE_CONFIG_FILE


def cargar_config_actualizacion(base_dir=None):
    config = dict(UPDATE_DEFAULTS)
    ruta = archivo_config_actualizacion(base_dir)
    try:
        if ruta.exists():
            datos = json.loads(ruta.read_text(encoding="utf-8-sig"))
            if isinstance(datos, dict):
                config.update(datos)
    except (OSError, ValueError) as error:
        LOGGER.warning("No se pudo leer la configuración de actualizaciones %s: %s", ruta, error)
    config["url_version"] = str(config.get("url_version") or "").strip()
    config["verificar_al_iniciar"] = _config_bool(config.get("verificar_al_iniciar"), True)
    try:
        config["timeout_segundos"] = max(3, min(60, int(config.get("timeout_segundos", 10))))
    except (TypeError, ValueError):
        config["timeout_segundos"] = 10
    return config


def guardar_config_actualizacion(config, base_dir=None):
    ruta = archivo_config_actualizacion(base_dir)
    try:
        timeout = max(3, min(60, int(config.get("timeout_segundos", 10) or 10)))
    except (TypeError, ValueError):
        timeout = 10
    datos = {
        "url_version": str(config.get("url_version") or "").strip(),
        "verificar_al_iniciar": _config_bool(config.get("verificar_al_iniciar"), True),
        "timeout_segundos": timeout,
    }
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_name(ruta.name + ".tmp")
    try:
        temporal.write_text(
            json.dumps(datos, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporal, ruta)
    finally:
        try:
            if temporal.exists():
                temporal.unlink()
        except OSError:
            pass
    return ruta


def validar_url_actualizacion(url):
    url = str(url or "").strip()
    if not url:
        raise ValueError("Falta la dirección del archivo version.json.")
    partes = urllib.parse.urlparse(url)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        raise ValueError("La dirección de actualización no es válida.")
    if partes.scheme != "https" and partes.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Por seguridad, la actualización debe descargarse por HTTPS.")
    return url


def version_tupla(version):
    numeros = re.findall(r"\d+", str(version or ""))
    return tuple(int(numero) for numero in numeros[:4]) or (0,)


def version_es_mayor(nueva, actual=APP_VERSION):
    return version_tupla(nueva) > version_tupla(actual)


def _url_sin_cache(url):
    """Agrega un parámetro para que GitHub/CDN no devuelva un version.json viejo."""
    partes = urllib.parse.urlsplit(url)
    consulta = urllib.parse.parse_qsl(partes.query, keep_blank_values=True)
    consulta.append(("_", str(time.time_ns())))
    return urllib.parse.urlunsplit((
        partes.scheme,
        partes.netloc,
        partes.path,
        urllib.parse.urlencode(consulta),
        partes.fragment,
    ))


def _abrir_url(url, timeout):
    validar_url_actualizacion(url)
    solicitud = urllib.request.Request(
        url,
        headers={
            "User-Agent": UPDATE_USER_AGENT,
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        },
    )
    return urllib.request.urlopen(solicitud, timeout=timeout)


def obtener_info_actualizacion(url, timeout=10):
    url = validar_url_actualizacion(str(url or "").strip())
    with _abrir_url(_url_sin_cache(url), timeout) as respuesta:
        datos = respuesta.read(UPDATE_MAX_JSON_BYTES + 1)
    if len(datos) > UPDATE_MAX_JSON_BYTES:
        raise ValueError("El archivo de actualización es demasiado grande.")
    try:
        info = json.loads(datos.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError("El archivo de actualización no es un JSON válido.") from error
    if not isinstance(info, dict):
        raise ValueError("El archivo de actualización no tiene el formato esperado.")

    version = str(info.get("version") or "").strip()
    if not re.fullmatch(r"\d+(?:\.\d+){0,3}", version):
        raise ValueError("La versión publicada no es válida.")

    sha256 = str(info.get("sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("El archivo de actualización no incluye un SHA-256 válido.")

    archivo = str(info.get("archivo") or "ShekenDrinks.exe").strip()
    if not re.fullmatch(r"[A-Za-z0-9._ -]+", archivo):
        raise ValueError("El nombre del archivo de actualización no es válido.")

    url_descarga = str(info.get("url") or "").strip()
    if not url_descarga:
        url_descarga = urllib.parse.urljoin(url, archivo)
    validar_url_actualizacion(url_descarga)

    try:
        tamano = int(info.get("tamano") or 0)
    except (TypeError, ValueError):
        tamano = 0

    return {
        "version": version,
        "sha256": sha256,
        "archivo": archivo,
        "url_descarga": url_descarga,
        "notas": str(info.get("notas") or "").strip(),
        "tamano": max(0, tamano),
    }


def descargar_actualizacion(url, destino, sha256_esperado, progreso=None,
                            cancelado=None, timeout=30):
    """Descarga, verifica el SHA-256 y deja el archivo listo en destino."""
    destino = Path(destino)
    validar_url_actualizacion(url)
    sha256_esperado = str(sha256_esperado or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha256_esperado):
        raise ValueError("El SHA-256 de la actualización no es válido.")

    parcial = destino.with_name(destino.name + ".part")
    for ruta in (parcial, destino):
        try:
            if ruta.exists():
                ruta.unlink()
        except OSError:
            pass

    hash_calculado = hashlib.sha256()
    recibidos = 0
    total = 0
    ultimo_aviso = 0.0

    try:
        with _abrir_url(url, timeout) as respuesta:
            try:
                total = int(respuesta.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            if total > UPDATE_MAX_DOWNLOAD_BYTES:
                raise ValueError("La actualización supera el tamaño máximo permitido.")

            with open(parcial, "wb") as salida:
                while True:
                    bloque = respuesta.read(64 * 1024)
                    if not bloque:
                        break
                    if cancelado is not None and cancelado.is_set():
                        raise ActualizacionCancelada()
                    recibidos += len(bloque)
                    if recibidos > UPDATE_MAX_DOWNLOAD_BYTES:
                        raise ValueError("La actualización supera el tamaño máximo permitido.")
                    salida.write(bloque)
                    hash_calculado.update(bloque)
                    ahora = time.monotonic()
                    if progreso and (ahora - ultimo_aviso >= 0.1):
                        ultimo_aviso = ahora
                        progreso(recibidos, total)

        if total and recibidos != total:
            raise ValueError("La descarga quedó incompleta. Intentá de nuevo.")
        if hash_calculado.hexdigest() != sha256_esperado:
            raise ValueError(
                "El archivo descargado no coincide con el hash publicado. "
                "Se canceló la actualización."
            )
        os.replace(parcial, destino)
        if progreso:
            progreso(recibidos, recibidos)
        return destino
    except BaseException:
        try:
            if parcial.exists():
                parcial.unlink()
        except OSError:
            pass
        raise


def _escribir_log_actualizacion(mensaje, base_dir=None):
    ruta = Path(base_dir or BASE_DIR) / "actualizacion.log"
    try:
        if ruta.exists() and ruta.stat().st_size > 1_000_000:
            anterior = ruta.with_name("actualizacion.log.1")
            try:
                if anterior.exists():
                    anterior.unlink()
            except OSError:
                pass
            ruta.replace(anterior)
        with open(ruta, "a", encoding="utf-8") as archivo:
            archivo.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {mensaje}\n")
    except OSError:
        pass


def _mostrar_error_actualizacion(mensaje):
    try:
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(
                0,
                str(mensaje),
                f"{APP_NAME} · Actualización",
                0x10,  # MB_ICONERROR
            )
        else:
            print(mensaje, file=sys.stderr)
    except Exception:
        pass


def _esperar_proceso(pid, timeout_ms=180000):
    """Espera a que termine el proceso anterior. Devuelve True si ya no está."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return True

    if os.name != "nt":
        limite = time.monotonic() + (timeout_ms / 1000.0)
        while time.monotonic() < limite:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            time.sleep(0.5)
        return False

    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return True
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout_ms)) == 0
    finally:
        kernel32.CloseHandle(handle)


def _reemplazar_archivo(origen, destino, intentos=60, espera=1.0):
    ultimo_error = None
    for _ in range(max(1, int(intentos))):
        try:
            shutil.copy2(origen, destino)
            return
        except OSError as error:
            ultimo_error = error
            time.sleep(espera)
    if ultimo_error is not None:
        raise ultimo_error


def aplicar_actualizacion_cli(argv):
    """Modo interno: el .exe nuevo reemplaza al viejo cuando este se cierra."""
    try:
        indice = argv.index("--aplicar-actualizacion")
        pid_anterior = int(argv[indice + 1])
        destino = Path(argv[indice + 2]).resolve()
    except (ValueError, IndexError):
        _mostrar_error_actualizacion("No se recibieron los datos para aplicar la actualización.")
        return 2

    origen = Path(sys.executable).resolve()
    if not getattr(sys, "frozen", False):
        _mostrar_error_actualizacion("La actualización automática solo funciona con la versión .exe.")
        return 3
    if not origen.exists():
        _mostrar_error_actualizacion(f"No se encontró el archivo nuevo:\n{origen}")
        return 4

    base = destino.parent
    _escribir_log_actualizacion(
        f"Iniciando actualización: {origen.name} -> {destino}", base
    )
    if not _esperar_proceso(pid_anterior):
        _escribir_log_actualizacion(
            "La aplicación anterior no se cerró a tiempo; se intentará reemplazar igual.", base
        )

    respaldo = destino.with_name(f"{destino.stem}_anterior{destino.suffix}")
    try:
        if destino.exists():
            shutil.copy2(destino, respaldo)
            _escribir_log_actualizacion(f"Copia de respaldo creada: {respaldo.name}", base)
    except OSError as error:
        _escribir_log_actualizacion(f"No se pudo crear la copia de respaldo: {error}", base)

    try:
        _reemplazar_archivo(origen, destino)
    except OSError as error:
        _escribir_log_actualizacion(f"ERROR al reemplazar el ejecutable: {error}", base)
        _mostrar_error_actualizacion(
            "No se pudo reemplazar el ejecutable.\n\n"
            f"{error}\n\n"
            "Cerrá la aplicación y volvé a intentarlo. Si el problema continúa, "
            "instalá el programa en una carpeta con permisos de escritura "
            "(por ejemplo, C:\\ShekenDrinks) y no dentro de Archivos de programa."
        )
        return 1

    try:
        proceso = subprocess.Popen([str(destino)], cwd=str(base))
    except OSError as error:
        _escribir_log_actualizacion(f"ERROR al iniciar la nueva versión: {error}", base)
        try:
            if respaldo.exists():
                shutil.copy2(respaldo, destino)
                subprocess.Popen([str(destino)], cwd=str(base))
        except OSError:
            pass
        _mostrar_error_actualizacion(
            f"No se pudo iniciar la nueva versión:\n{error}\n\n"
            "Se intentó restaurar la versión anterior."
        )
        return 5

    time.sleep(8)
    if proceso.poll() not in (None, 0):
        _escribir_log_actualizacion(
            f"La nueva versión se cerró con código {proceso.returncode}. "
            "Se restaura la versión anterior.", base
        )
        try:
            if respaldo.exists():
                shutil.copy2(respaldo, destino)
                subprocess.Popen([str(destino)], cwd=str(base))
        except OSError:
            pass
        _mostrar_error_actualizacion(
            "La nueva versión no pudo iniciarse correctamente.\n\n"
            "Se restauró la versión anterior."
        )
        return 6

    _escribir_log_actualizacion("Actualización aplicada correctamente.", base)
    return 0


def limpiar_restos_actualizacion(base_dir=None):
    """Borra descargas viejas. Se llama al iniciar la app."""
    base = Path(base_dir or BASE_DIR)
    for patron in ("*_nuevo.exe", "*_nuevo.exe.part", "*_nuevo.py", "*_nuevo.py.part"):
        for ruta in base.glob(patron):
            try:
                ruta.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Importación de productos (Excel .xlsx o CSV, sin librerías externas)
# ---------------------------------------------------------------------------
NS_XLSX = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

COLUMNAS_PRODUCTOS = {
    "codigo": {"codigo", "codigobarras", "codigodebarras", "cod", "codigo producto",
               "codigoproducto", "barra", "barras", "sku", "ean", "codbarra",
               "code", "barcode", "productcode"},
    "nombre": {"nombre", "producto", "descripcion", "detalle", "articulo",
               "nombreproducto", "descripcionproducto", "descripcion del producto",
               "name", "product", "productname", "description", "item"},
    "precio": {"precio", "precioventa", "preciodeventa", "venta", "pvp",
               "importe", "valor", "precio publico", "price", "saleprice"},
    "costo": {"costo", "coste", "preciocosto", "preciodecosto", "compra",
              "preciocompra", "precio de compra", "cost", "buyprice"},
    "stock": {"stock", "cantidad", "existencia", "existencias", "unidades",
              "inventario", "cant", "quantity", "qty", "units", "amount"},
    "categoria": {"categoria", "rubro", "familia", "tipo", "seccion", "grupo",
                  "category", "group", "department"},
    "stock_minimo": {"stockminimo", "minimo", "minimostock", "alerta",
                     "puntodepedido", "min", "stock minimo", "minstock",
                     "minimumstock", "minstocklevel"},
    "activo": {"activo", "estado", "habilitado", "disponible", "active",
               "status", "enabled"},
}


def normalizar_texto(texto):
    """Pasa a minúsculas y quita acentos para comparar cabeceras."""
    sin_acentos = unicodedata.normalize("NFKD", str(texto or ""))
    sin_acentos = sin_acentos.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", sin_acentos.lower())


def generar_codigo_unico(nombre, usados, prefijo=""):
    """Crea un código legible a partir del nombre, sin repetir los existentes."""
    base_nombre = normalizar_texto(nombre).upper()[:20] or "ITEM"
    base = f"{prefijo}{base_nombre}"
    candidato = base
    contador = 2
    while candidato in usados:
        candidato = f"{base}-{contador}"
        contador += 1
    return candidato


def _letra_columna(referencia):
    letras = re.match(r"([A-Za-z]+)", str(referencia or ""))
    if not letras:
        return 0
    indice = 0
    for letra in letras.group(1).upper():
        indice = indice * 26 + (ord(letra) - 64)
    return max(indice - 1, 0)


def leer_xlsx(ruta):
    try:
        with zipfile.ZipFile(ruta) as libro:
            nombres = libro.namelist()
            compartidos = []
            if "xl/sharedStrings.xml" in nombres:
                raiz = ET.fromstring(libro.read("xl/sharedStrings.xml"))
                for item in raiz.findall(NS_XLSX + "si"):
                    compartidos.append("".join(
                        nodo.text or "" for nodo in item.iter(NS_XLSX + "t")))
            hojas = sorted(
                [n for n in nombres if re.match(r"xl/worksheets/sheet\d+\.xml$", n)],
                key=lambda n: int(re.search(r"(\d+)", n).group(1)))
            if not hojas:
                raise ValueError("El archivo Excel no tiene hojas para leer.")
            raiz = ET.fromstring(libro.read(hojas[0]))
            filas = []
            for fila in raiz.iter(NS_XLSX + "row"):
                valores = {}
                for celda in fila.findall(NS_XLSX + "c"):
                    columna = _letra_columna(celda.get("r"))
                    tipo = celda.get("t")
                    valor = celda.find(NS_XLSX + "v")
                    if tipo == "inlineStr":
                        nodo = celda.find(NS_XLSX + "is")
                        texto = ("".join(t.text or "" for t in nodo.iter(NS_XLSX + "t"))
                                 if nodo is not None else "")
                    elif valor is None:
                        texto = ""
                    elif tipo == "s":
                        try:
                            texto = compartidos[int(valor.text)]
                        except (TypeError, ValueError, IndexError):
                            texto = ""
                    elif tipo == "b":
                        texto = "1" if valor.text == "1" else "0"
                    else:
                        texto = valor.text or ""
                    valores[columna] = texto.strip()
                if valores:
                    filas.append([valores.get(i, "") for i in range(max(valores) + 1)])
            return filas
    except zipfile.BadZipFile:
        raise ValueError("El archivo no es un Excel válido (.xlsx).")


def leer_csv(ruta):
    datos = Path(ruta).read_bytes()
    texto = None
    for codificacion in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            texto = datos.decode(codificacion)
            break
        except UnicodeDecodeError:
            continue
    if texto is None:
        raise ValueError("No se pudo leer el texto del archivo CSV.")
    muestra = texto[:4096]
    try:
        delimitador = csv.Sniffer().sniff(muestra, delimiters=";,\t|").delimiter
    except csv.Error:
        delimitador = ";" if muestra.count(";") >= muestra.count(",") else ","
    filas = []
    for fila in csv.reader(io.StringIO(texto), delimiter=delimitador):
        filas.append([celda.strip() for celda in fila])
    return filas


def leer_archivo_productos(ruta):
    sufijo = Path(ruta).suffix.lower()
    if sufijo in (".xlsx", ".xlsm"):
        return leer_xlsx(ruta)
    if sufijo == ".csv":
        return leer_csv(ruta)
    raise ValueError("Formato no soportado. Usá un archivo .xlsx o .csv.")


def detectar_columnas(fila):
    mapa = {}
    for indice, celda in enumerate(fila):
        clave = normalizar_texto(celda)
        if not clave:
            continue
        for campo, alias in COLUMNAS_PRODUCTOS.items():
            if campo not in mapa and clave in {normalizar_texto(a) for a in alias}:
                mapa[campo] = indice
                break
    return mapa


def interpretar_productos(filas):
    filas = [[str(c).strip() for c in fila] for fila in filas
             if any(str(c).strip() for c in fila)]
    if not filas:
        return [], []
    indice_cabecera = None
    mapa = {}
    for indice, fila in enumerate(filas[:10]):
        candidato = detectar_columnas(fila)
        if len(candidato) >= 2 and ("nombre" in candidato or "codigo" in candidato):
            indice_cabecera = indice
            mapa = candidato
            break
    if indice_cabecera is not None:
        datos = filas[indice_cabecera + 1:]
        primera_fila = indice_cabecera + 2
    else:
        mapa = {"codigo": 0, "nombre": 1, "categoria": 2, "precio": 3,
                "costo": 4, "stock": 5, "stock_minimo": 6, "activo": 7}
        datos = filas
        primera_fila = 1

    registros = []
    posiciones = {}
    errores = []

    def celda(fila, campo):
        indice = mapa.get(campo)
        if indice is None or indice >= len(fila):
            return ""
        return fila[indice].strip()

    for numero, fila in enumerate(datos, start=primera_fila):
        codigo = celda(fila, "codigo")
        nombre = celda(fila, "nombre")
        if not codigo and not nombre:
            continue
        if not nombre:
            errores.append(f"Fila {numero}: falta el nombre.")
            continue
        try:
            precio = parsear_numero(celda(fila, "precio")) if celda(fila, "precio") else 0.0
            costo = parsear_numero(celda(fila, "costo")) if celda(fila, "costo") else 0.0
            stock = parsear_entero(celda(fila, "stock")) if celda(fila, "stock") else 0
            minimo = (parsear_entero(celda(fila, "stock_minimo"))
                      if celda(fila, "stock_minimo") else 5)
        except ValueError:
            errores.append(f"Fila {numero}: precio, costo o stock inválido.")
            continue
        if min(precio, costo, stock, minimo) < 0:
            errores.append(f"Fila {numero}: no se permiten valores negativos.")
            continue
        estado = normalizar_texto(celda(fila, "activo"))
        activo = 0 if estado in {"inactivo", "inactiva", "desactivado", "desactivada",
                                 "no", "0", "false"} else 1
        registro = {
            "codigo": codigo,
            "sin_codigo": not codigo,
            "nombre": nombre,
            "precio": round(precio, 2),
            "costo": round(costo, 2),
            "stock": stock,
            "categoria": celda(fila, "categoria") or "General",
            "stock_minimo": minimo,
            "activo": activo,
            "_campos": set(mapa.keys()),
        }
        if codigo and codigo in posiciones:
            registros[posiciones[codigo]] = registro
        else:
            if codigo:
                posiciones[codigo] = len(registros)
            registros.append(registro)
    return registros, errores


def fecha_legible(valor):
    if not valor:
        return ""
    try:
        dt = datetime.strptime(str(valor)[:19], "%Y-%m-%d %H:%M:%S")
        return dt.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return str(valor)


def fecha_corta(valor):
    if not valor:
        return ""
    try:
        dt = datetime.strptime(str(valor)[:19], "%Y-%m-%d %H:%M:%S")
        return dt.strftime("%d/%m %H:%M")
    except ValueError:
        return str(valor)


def fecha_es():
    hoy = date.today()
    return f"{DIAS[hoy.weekday()].capitalize()} {hoy.day} de {MESES[hoy.month - 1]} de {hoy.year}"


def plural(cantidad, singular, plural_):
    return f"{cantidad} {singular if cantidad == 1 else plural_}"


def parsear_fecha(texto):
    texto = str(texto).strip()
    for formato in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            continue
    raise ValueError("fecha inválida")


def estado_vencimiento(vender_hasta_iso):
    """Devuelve ('vencido' | 'por_vencer' | 'ok' | None, fecha_ddmmaaaa)."""
    if not vender_hasta_iso:
        return None, ""
    try:
        limite = date.fromisoformat(str(vender_hasta_iso)[:10])
    except ValueError:
        return None, ""
    hoy = date.today()
    dias = (limite - hoy).days
    texto = limite.strftime("%d/%m/%Y")
    if dias < 0:
        return "vencido", texto
    if dias <= 7:
        return "por_vencer", texto
    return "ok", texto


def texto_vencimiento_caja(vender_hasta_iso):
    estado_v, fecha_v = estado_vencimiento(vender_hasta_iso)
    if not estado_v:
        return "—"
    if estado_v == "vencido":
        return f"VENCIDO ({fecha_v})"
    if estado_v == "por_vencer":
        return f"⚠️ {fecha_v}"
    return fecha_v


def generar_hash_pin(pin):
    """Genera un hash PBKDF2-HMAC-SHA256 con salt aleatorio."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), bytes.fromhex(salt), 120_000
    ).hex()
    return f"pbkdf2_sha256$120000${salt}${digest}"


def verificar_hash_pin(pin, stored):
    """Verifica una contraseña contra un hash PBKDF2 guardado."""
    if not stored or not isinstance(stored, str):
        return False
    partes = stored.split("$")
    if len(partes) != 4 or partes[0] != "pbkdf2_sha256":
        return False
    try:
        iteraciones = int(partes[1])
        salt = bytes.fromhex(partes[2])
        esperado = partes[3]
    except ValueError:
        return False
    calculado = hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), salt, iteraciones
    ).hex()
    return hmac.compare_digest(calculado, esperado)


def db_get_config(cursor, clave, default=None):
    fila = cursor.execute(
        "SELECT valor FROM configuracion WHERE clave = ?", (clave,)
    ).fetchone()
    if fila is None or fila["valor"] is None:
        return default
    return fila["valor"]


def db_set_config(conn, cursor, clave, valor):
    with conn:
        cursor.execute(
            """INSERT INTO configuracion (clave, valor) VALUES (?, ?)
               ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor""",
            (clave, "" if valor is None else str(valor)),
        )


def detectar_otros_discos(base_dir):
    """Devuelve letras/rutas de otros discos existentes distintos al de base_dir."""
    actual = Path(base_dir).resolve().drive.upper()
    otros = []
    if os.name == "nt":
        for letra in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            unidad = f"{letra}:"
            if unidad == actual:
                continue
            raiz = Path(f"{unidad}\\")
            try:
                if raiz.exists():
                    otros.append(raiz)
            except OSError:
                continue
    return otros


def es_mismo_disco(ruta_a, ruta_b):
    try:
        da = Path(ruta_a).resolve().drive.upper()
        db = Path(ruta_b).resolve().drive.upper()
        return bool(da and db and da == db)
    except OSError:
        return False


def verificar_integridad_sqlite(ruta_db):
    """Verifica la integridad de una base SQLite y que contenga tablas clave."""
    ruta = Path(ruta_db)
    if not ruta.is_file() or ruta.stat().st_size == 0:
        return False, "El archivo no existe o está vacío."
    conn = None
    try:
        conn = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True, timeout=10)
        fila = conn.execute("PRAGMA integrity_check").fetchone()
        if not fila or str(fila[0]).lower() != "ok":
            return False, f"Fallo de integridad: {fila[0] if fila else 'desconocido'}"
        tablas = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        faltantes = {"productos", "ventas", "detalle_ventas"} - tablas
        if faltantes:
            return False, f"Faltan tablas en la copia: {', '.join(sorted(faltantes))}"
        return True, "ok"
    except sqlite3.Error as err:
        return False, str(err)
    finally:
        if conn is not None:
            conn.close()


def _limpiar_backups_dir(carpeta, max_diarios=DEFAULT_RETENCION_DIARIOS,
                         max_eventos=DEFAULT_RETENCION_EVENTOS):
    """Aplica retención separada a copias diarias y de eventos/manuales."""
    try:
        carpeta = Path(carpeta)
        if not carpeta.is_dir():
            return
        diarios = []
        eventos = []
        for p in carpeta.iterdir():
            if not p.is_file():
                continue
            if _RE_BACKUP_DIARIO.match(p.name):
                diarios.append(p)
            elif _RE_BACKUP_EVENTO.match(p.name):
                eventos.append(p)
        diarios.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        eventos.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for viejo in diarios[max(1, int(max_diarios)):]:
            viejo.unlink(missing_ok=True)
        for viejo in eventos[max(1, int(max_eventos)):]:
            viejo.unlink(missing_ok=True)
    except OSError as err:
        LOGGER.warning("Error al limpiar copias antiguas en %s: %s", carpeta, err)


def ejecutar_respaldo_completo(conn, local_dir, secundario_dir="", etiqueta="manual",
                               sobreescribir_diario=False,
                               retencion_diarios=DEFAULT_RETENCION_DIARIOS,
                               retencion_eventos=DEFAULT_RETENCION_EVENTOS):
    """Crea copia SQLite verificada en local y la replica al disco secundario."""
    local_dir = Path(local_dir)
    local_dir.mkdir(parents=True, exist_ok=True)
    conn.commit()

    if etiqueta == "diario":
        nombre = f"sistema_negocio_{date.today():%Y-%m-%d}.db"
    else:
        nombre = f"sistema_negocio_{datetime.now():%Y-%m-%d_%H-%M-%S}_{etiqueta}.db"

    destino_local = local_dir / nombre
    necesita_local = (
        etiqueta != "diario"
        or sobreescribir_diario
        or not destino_local.exists()
    )

    if necesita_local:
        tmp_local = local_dir / f".tmp_{nombre}.{os.getpid()}"
        copia = None
        try:
            copia = sqlite3.connect(tmp_local)
            conn.backup(copia)
            copia.close()
            copia = None
            ok, detalle = verificar_integridad_sqlite(tmp_local)
            if not ok:
                raise RuntimeError(f"La copia local falló verificación: {detalle}")
            os.replace(tmp_local, destino_local)
        except Exception:
            if copia is not None:
                try:
                    copia.close()
                except Exception:
                    pass
            tmp_local.unlink(missing_ok=True)
            raise

    _limpiar_backups_dir(local_dir, retencion_diarios, retencion_eventos)

    destino_sec = None
    error_sec = None
    sec_txt = (secundario_dir or "").strip()
    if sec_txt:
        try:
            sec_dir = Path(sec_txt)
            if sec_dir.resolve() != local_dir.resolve():
                sec_dir.mkdir(parents=True, exist_ok=True)
                destino_sec = sec_dir / nombre
                necesita_sec = (
                    etiqueta != "diario"
                    or sobreescribir_diario
                    or not destino_sec.exists()
                    or destino_sec.stat().st_size != destino_local.stat().st_size
                )
                if necesita_sec:
                    tmp_sec = sec_dir / f".tmp_{nombre}.{os.getpid()}"
                    try:
                        shutil.copy2(destino_local, tmp_sec)
                        ok, detalle = verificar_integridad_sqlite(tmp_sec)
                        if not ok:
                            raise RuntimeError(f"La copia externa falló verificación: {detalle}")
                        os.replace(tmp_sec, destino_sec)
                    except Exception:
                        tmp_sec.unlink(missing_ok=True)
                        raise
                _limpiar_backups_dir(sec_dir, retencion_diarios, retencion_eventos)
            else:
                destino_sec = destino_local
        except Exception as err:
            error_sec = str(err)
            destino_sec = None
            LOGGER.error("Error replicando backup a destino secundario (%s): %s", sec_txt, err)

    return {
        "local": destino_local,
        "secundario": destino_sec,
        "error_secundario": error_sec,
    }


def _clasificar_archivo_backup(ruta, origen):
    nombre = ruta.name
    m_ev = _RE_BACKUP_EVENTO.match(nombre)
    if m_ev:
        fecha_txt = f"{m_ev.group(1)} {m_ev.group(2).replace('-', ':')}"
        tipo = m_ev.group(3).replace("_", " ")
        return fecha_txt, tipo, origen
    m_dia = _RE_BACKUP_DIARIO.match(nombre)
    if m_dia:
        return f"{m_dia.group(1)} (diario)", "diario", origen
    ts = datetime.fromtimestamp(ruta.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    return ts, "manual/otro", origen


def centrar_en_padre(ventana, padre, ancho, alto, ajustar_minimo=False):
    ventana.update_idletasks()
    if ajustar_minimo:
        ancho = max(ancho, ventana.winfo_reqwidth())
        alto = max(alto, ventana.winfo_reqheight())
    ancho = min(ancho, max(200, padre.winfo_screenwidth() - 40))
    alto = min(alto, max(200, padre.winfo_screenheight() - 60))
    pw = max(padre.winfo_width(), 1)
    ph = max(padre.winfo_height(), 1)
    x = padre.winfo_rootx() + (pw - ancho) // 2
    y = padre.winfo_rooty() + (ph - alto) // 2
    x = max(0, min(x, padre.winfo_screenwidth() - ancho))
    y = max(0, min(y, padre.winfo_screenheight() - alto))
    ventana.geometry(f"{ancho}x{alto}+{x}+{y}")


# ---------------------------------------------------------------------------
# Dialogos
# ---------------------------------------------------------------------------
class DialogoSeleccionProducto(tk.Toplevel):
    """Lista de productos y promos con buscador para elegir uno."""

    def __init__(self, padre, items, titulo="Seleccionar producto", solo_productos=False):
        super().__init__(padre)
        self.resultado = None
        self.items = [dict(p) for p in items]
        self.solo_productos = solo_productos
        self.title(titulo)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=BG)
        cont.pack(fill="both", expand=True, padx=16, pady=14)

        tk.Label(cont, text=titulo, font=(FONT, 14, "bold"), bg=BG, fg=TEXT).pack(anchor="w")
        sub = ("Escribí para filtrar por nombre, código o categoría."
               if solo_productos else
               "Escribí 'promo' para ver combos, o filtrá por nombre, código o categoría.")
        tk.Label(cont, text=sub, font=(FONT, 9), bg=BG, fg=MUTED).pack(anchor="w", pady=(2, 10))

        self.var_buscar = tk.StringVar()
        entrada = ttk.Entry(cont, textvariable=self.var_buscar, font=(FONT, 11))
        entrada.pack(fill="x", pady=(0, 8))
        entrada.bind("<Return>", lambda e: self.confirmar())
        self.var_buscar.trace_add("write", lambda *a: self.filtrar())

        marco = tk.Frame(cont, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        marco.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(marco, columns=("codigo", "nombre", "precio", "stock", "vence"),
                                 show="headings", height=9, selectmode="browse")
        for col, txt, ancho, anchor in (
            ("codigo", "Código", 150, "w"),
            ("nombre", "Producto / Promo", 290, "w"),
            ("precio", "Precio", 95, "e"),
            ("stock", "Disp.", 65, "center"),
            ("vence", "Vence / Detalle", 145, "center"),
        ):
            self.tree.heading(col, text=txt)
            self.tree.column(col, width=ancho, anchor=anchor, stretch=(col == "nombre"))
        vsb = ttk.Scrollbar(marco, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.tag_configure("par", background=STRIPE)
        self.tree.tag_configure("promo", background=PROMO_BG, foreground=PROMO_FG)
        self.tree.tag_configure("bajo", background=LOW_BG, foreground=LOW_FG)
        self.tree.tag_configure("agotado", background=OUT_BG, foreground=OUT_FG)
        self.tree.bind("<Double-1>", lambda e: self.confirmar())
        self.tree.bind("<Return>", lambda e: self.confirmar())

        botones = tk.Frame(cont, bg=BG)
        botones.pack(fill="x", pady=(12, 0))
        ttk.Button(botones, text="Cancelar", style="Ghost.TButton",
                   command=self.cancelar).pack(side="right", padx=(8, 0))
        ttk.Button(botones, text="Agregar", style="Accent.TButton",
                   command=self.confirmar).pack(side="right")

        self.filtrar()
        centrar_en_padre(self, padre, 880, 600)
        self.after(80, entrada.focus_set)

    def filtrar(self):
        texto = self.var_buscar.get().strip().lower()
        for item in self.tree.get_children():
            self.tree.delete(item)
        for i, p in enumerate(self.items):
            es_promo = bool(p.get("es_promo"))
            cadena = (f"{p.get('codigo','')} {p.get('nombre','')} "
                      f"{p.get('categoria','')} {p.get('detalle','')}").lower()
            if texto and texto not in cadena:
                continue
            stock = int(p.get("stock") or 0)
            estado_v = p.get("estado_v")
            vence_txt = p.get("vence_txt") or "—"

            if estado_v == "vencido" or stock <= 0:
                tags = ("agotado",)
            elif estado_v == "por_vencer":
                tags = ("bajo",)
            elif es_promo:
                tags = ("promo",)
            else:
                tags = ("par",) if i % 2 else ()

            nombre_mostrar = f"🎁 {p['nombre']}" if es_promo else p["nombre"]
            self.tree.insert("", tk.END, iid=str(p["codigo"]),
                             values=(p["codigo"], nombre_mostrar,
                                     formato_moneda(p["precio"]), stock, vence_txt),
                             tags=tags)
        hijos = self.tree.get_children()
        if hijos:
            self.tree.selection_set(hijos[0])
            self.tree.focus(hijos[0])

    def confirmar(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showwarning("Atención", "Seleccioná un ítem.", parent=self)
            return
        self.resultado = sel[0]
        self.destroy()

    def cancelar(self):
        self.resultado = None
        self.destroy()


class DialogoCobro(tk.Toplevel):
    """Cobro con metodo de pago, pago recibido y vuelto."""

    def __init__(self, padre, total, unidades):
        super().__init__(padre)
        self.resultado = None
        self.total = round(float(total), 2)
        self.metodo = tk.StringVar(value="Efectivo")
        self.var_pago = tk.StringVar()
        self.title("Cobrar venta")
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=24, pady=20)

        tk.Label(cont, text="TOTAL A COBRAR", font=(FONT, 9, "bold"),
                 bg=CARD, fg=MUTED).pack(anchor="w")
        tk.Label(cont, text=formato_moneda(self.total), font=(FONT, 30, "bold"),
                 bg=CARD, fg=PRIMARY).pack(anchor="w")
        tk.Label(cont, text=f"{plural(unidades, 'ítem', 'ítems')} en el carrito",
                 font=(FONT, 9), bg=CARD, fg=MUTED).pack(anchor="w", pady=(0, 14))

        tk.Label(cont, text="Método de pago", font=(FONT, 9, "bold"),
                 bg=CARD, fg=MUTED).pack(anchor="w")
        metodos = tk.Frame(cont, bg=CARD)
        metodos.pack(fill="x", pady=(4, 12))
        for texto in ("Efectivo", "Tarjeta", "Transferencia"):
            ttk.Radiobutton(metodos, text=texto, value=texto, variable=self.metodo,
                            style="Card.TRadiobutton",
                            command=self.actualizar_metodo).pack(side="left", padx=(0, 16))

        self.frame_efectivo = tk.Frame(cont, bg=CARD)
        self.frame_efectivo.pack(fill="x")
        tk.Label(self.frame_efectivo, text="Pago con", font=(FONT, 9, "bold"),
                 bg=CARD, fg=MUTED).pack(anchor="w")
        self.entry_pago = ttk.Entry(self.frame_efectivo, textvariable=self.var_pago,
                                    font=(FONT, 16))
        self.entry_pago.pack(fill="x", pady=(4, 6))
        self.var_pago.trace_add("write", lambda *a: self.actualizar_vuelto())

        rapidos = tk.Frame(self.frame_efectivo, bg=CARD)
        rapidos.pack(fill="x", pady=(0, 10))
        for texto, valor in (("Exacto", self.total), ("$ 1.000", 1000), ("$ 2.000", 2000),
                             ("$ 5.000", 5000), ("$ 10.000", 10000)):
            ttk.Button(rapidos, text=texto, style="Mini.TButton",
                       command=lambda v=valor: self.var_pago.set(
                           str(int(v)) if float(v).is_integer() else str(v))
                       ).pack(side="left", padx=(0, 5))

        self.lbl_vuelto = tk.Label(cont, text="Vuelto: $ 0,00", font=(FONT, 16, "bold"),
                                   bg=CARD, fg=SUCCESS)
        self.lbl_vuelto.pack(anchor="w", pady=(4, 14))

        botones = tk.Frame(cont, bg=CARD)
        botones.pack(fill="x")
        ttk.Button(botones, text="Cancelar", style="Ghost.TButton",
                   command=self.cancelar).pack(side="left")
        ttk.Button(botones, text="CONFIRMAR VENTA", style="Success.TButton",
                   command=self.confirmar).pack(side="right")

        self.bind("<Escape>", lambda e: self.cancelar())
        self.bind("<Return>", lambda e: self.confirmar())
        centrar_en_padre(self, padre, 460, 520)
        self.after(80, self.entry_pago.focus_set)

    def actualizar_metodo(self):
        if self.metodo.get() == "Efectivo":
            self.frame_efectivo.pack(fill="x", before=self.lbl_vuelto)
            self.entry_pago.focus_set()
        else:
            self.frame_efectivo.pack_forget()
            self.var_pago.set("")
            self.lbl_vuelto.config(text="Vuelto: $ 0,00", fg=SUCCESS)
        self.actualizar_vuelto()

    def actualizar_vuelto(self):
        if self.metodo.get() != "Efectivo":
            return
        try:
            pago = parsear_numero(self.var_pago.get())
        except ValueError:
            pago = 0.0
        vuelto = pago - self.total
        if vuelto < 0:
            self.lbl_vuelto.config(text=f"Faltan: {formato_moneda(abs(vuelto))}", fg=DANGER)
        else:
            self.lbl_vuelto.config(text=f"Vuelto: {formato_moneda(vuelto)}", fg=SUCCESS)

    def confirmar(self):
        metodo = self.metodo.get()
        if metodo == "Efectivo":
            try:
                pago = parsear_numero(self.var_pago.get())
            except ValueError:
                messagebox.showwarning("Pago inválido", "Ingresá el monto con el que paga el cliente.",
                                       parent=self)
                self.entry_pago.focus_set()
                return
            if pago < self.total:
                messagebox.showwarning("Pago insuficiente",
                                       "El monto recibido es menor al total de la venta.",
                                       parent=self)
                self.entry_pago.focus_set()
                return
            vuelto = round(pago - self.total, 2)
        else:
            pago = self.total
            vuelto = 0.0
        self.resultado = {"metodo": metodo, "pago_con": round(pago, 2),
                          "vuelto": vuelto, "total": self.total}
        self.destroy()

    def cancelar(self):
        self.resultado = None
        self.destroy()


class DialogoTicket(tk.Toplevel):
    """Vista de ticket con opcion de copiar al portapapeles."""

    def __init__(self, padre, texto, titulo="Ticket"):
        super().__init__(padre)
        self.texto = texto
        self.title(titulo)
        self.configure(bg=BG)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        cont = tk.Frame(self, bg=BG)
        cont.pack(fill="both", expand=True, padx=16, pady=14)
        tk.Label(cont, text=titulo, font=(FONT, 14, "bold"), bg=BG, fg=TEXT).pack(anchor="w")
        tk.Label(cont, text="Podés copiar el ticket y pegarlo donde lo necesités.",
                 font=(FONT, 9), bg=BG, fg=MUTED).pack(anchor="w", pady=(2, 10))

        marco = tk.Frame(cont, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        marco.pack(fill="both", expand=True)
        txt = tk.Text(marco, wrap="none", font=(FONT_MONO, 10), bg=CARD, fg=TEXT,
                      relief="flat", padx=14, pady=14, width=48, height=24)
        vsb = ttk.Scrollbar(marco, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=vsb.set)
        txt.insert("1.0", texto)
        txt.config(state="disabled")
        txt.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        botones = tk.Frame(cont, bg=BG)
        botones.pack(fill="x", pady=(12, 0))
        self.lbl_copiado = tk.Label(botones, text="", font=(FONT, 9), bg=BG, fg=SUCCESS)
        self.lbl_copiado.pack(side="left")
        ttk.Button(botones, text="Cerrar", style="Ghost.TButton",
                   command=self.destroy).pack(side="right", padx=(8, 0))
        ttk.Button(botones, text="Copiar ticket", style="Accent.TButton",
                   command=self.copiar).pack(side="right")
        self.bind("<Escape>", lambda e: self.destroy())
        centrar_en_padre(self, padre, 540, 640)

    def copiar(self):
        self.clipboard_clear()
        self.clipboard_append(self.texto)
        self.update()
        self.lbl_copiado.config(text="Ticket copiado al portapapeles.")


class DialogoConfirmacionTexto(tk.Toplevel):
    """Confirmación fuerte: hay que escribir una palabra exacta."""

    def __init__(self, padre, titulo, mensaje, palabra):
        super().__init__(padre)
        self.confirmado = False
        self.palabra = palabra
        self.title(titulo)
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=24, pady=20)
        tk.Label(cont, text=titulo, font=(FONT, 15, "bold"), bg=CARD, fg=DANGER).pack(anchor="w")
        tk.Label(cont, text=mensaje, font=(FONT, 10), bg=CARD, fg=TEXT,
                 justify="left", wraplength=440).pack(anchor="w", pady=(10, 14))
        tk.Label(cont, text=f"Escribí {palabra} para confirmar:", font=(FONT, 9, "bold"),
                 bg=CARD, fg=MUTED).pack(anchor="w")
        self.var = tk.StringVar()
        entrada = ttk.Entry(cont, textvariable=self.var, font=(FONT, 13))
        entrada.pack(fill="x", pady=(4, 14))
        self.var.trace_add("write", lambda *a: self.validar())
        self.btn = ttk.Button(cont, text="Confirmar", style="Danger.TButton",
                              command=self.confirmar, state="disabled")
        self.btn.pack(side="right")
        ttk.Button(cont, text="Cancelar", style="Ghost.TButton",
                   command=self.cancelar).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", lambda e: self.cancelar())
        centrar_en_padre(self, padre, 500, 330)
        self.after(80, entrada.focus_set)

    def validar(self):
        self.btn.config(state="normal" if self.var.get().strip() == self.palabra else "disabled")

    def confirmar(self):
        if self.var.get().strip() != self.palabra:
            return
        self.confirmado = True
        self.destroy()

    def cancelar(self):
        self.confirmado = False
        self.destroy()


class DialogoPinAdmin(tk.Toplevel):
    """Diálogo seguro para crear, verificar o cambiar la contraseña de administrador."""

    def __init__(self, padre, modo="verificar", validador=None):
        super().__init__(padre)
        self.resultado = None
        self.modo = modo
        self.validador = validador

        titulos = {
            "verificar": "Acceso de administrador",
            "crear": "Crear contraseña de administrador",
            "cambiar": "Cambiar contraseña de administrador",
        }
        self.title(titulos.get(modo, "Administrador"))
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=24, pady=20)

        tk.Label(cont, text=titulos.get(modo, "Administrador"),
                 font=(FONT, 14, "bold"), bg=CARD, fg=TEXT).pack(anchor="w")

        if modo == "crear":
            sub = ("No hay una contraseña configurada todavía.\n"
                   "Creá la contraseña de administrador para proteger Productos, Promos, "
                   "Contabilidad, Exportaciones y Copias de seguridad.")
        elif modo == "cambiar":
            sub = "Ingresá la contraseña actual y la nueva contraseña (mínimo 4 caracteres)."
        else:
            sub = "Ingresá la contraseña de administrador para continuar."
        tk.Label(cont, text=sub, font=(FONT, 9), bg=CARD, fg=MUTED,
                 justify="left", wraplength=400).pack(anchor="w", pady=(6, 12))

        self.var_actual = tk.StringVar()
        self.var_nueva = tk.StringVar()
        self.var_confirmar = tk.StringVar()
        primer_entry = None

        if modo in ("verificar", "cambiar"):
            lbl_txt = "Contraseña actual" if modo == "cambiar" else "Contraseña"
            tk.Label(cont, text=lbl_txt, font=(FONT, 8, "bold"),
                     bg=CARD, fg=MUTED).pack(anchor="w", pady=(4, 2))
            e_act = ttk.Entry(cont, textvariable=self.var_actual, show="•", font=(FONT, 12))
            e_act.pack(fill="x", pady=(0, 8))
            primer_entry = e_act

        if modo in ("crear", "cambiar"):
            tk.Label(cont, text="Nueva contraseña", font=(FONT, 8, "bold"),
                     bg=CARD, fg=MUTED).pack(anchor="w", pady=(4, 2))
            e_nue = ttk.Entry(cont, textvariable=self.var_nueva, show="•", font=(FONT, 12))
            e_nue.pack(fill="x", pady=(0, 8))
            if primer_entry is None:
                primer_entry = e_nue
            tk.Label(cont, text="Confirmar nueva contraseña", font=(FONT, 8, "bold"),
                     bg=CARD, fg=MUTED).pack(anchor="w", pady=(4, 2))
            e_conf = ttk.Entry(cont, textvariable=self.var_confirmar, show="•", font=(FONT, 12))
            e_conf.pack(fill="x", pady=(0, 8))

        self.lbl_error = tk.Label(cont, text="", font=(FONT, 9), bg=CARD, fg=DANGER,
                                  wraplength=420, justify="left", height=2, anchor="nw")
        self.lbl_error.pack(fill="x", pady=(4, 8))

        botones = tk.Frame(cont, bg=CARD)
        botones.pack(fill="x", pady=(4, 0))
        ttk.Button(botones, text="Cancelar", style="Ghost.TButton",
                   command=self.cancelar).pack(side="left")
        txt_ok = "Desbloquear" if modo == "verificar" else "Guardar contraseña"
        ttk.Button(botones, text=txt_ok, style="Accent.TButton",
                   command=self.confirmar).pack(side="right")

        self.bind("<Return>", lambda e: self.confirmar())
        self.bind("<Escape>", lambda e: self.cancelar())
        alto = 280 if modo == "verificar" else (390 if modo == "crear" else 440)
        centrar_en_padre(self, padre, 480, alto, ajustar_minimo=True)
        if primer_entry is not None:
            self.after(70, primer_entry.focus_set)

    def confirmar(self):
        if self.modo == "verificar":
            clave = self.var_actual.get()
            if not clave:
                self.lbl_error.config(text="Ingresá la contraseña.")
                return
            if self.validador and not self.validador(clave):
                self.lbl_error.config(text="Contraseña incorrecta.")
                self.var_actual.set("")
                return
            self.resultado = True
            self.destroy()
            return

        if self.modo == "cambiar":
            actual = self.var_actual.get()
            if not self.validador or not self.validador(actual):
                self.lbl_error.config(text="La contraseña actual es incorrecta.")
                self.var_actual.set("")
                return

        nueva = self.var_nueva.get()
        conf = self.var_confirmar.get()
        if len(nueva) < 4:
            self.lbl_error.config(text="La nueva contraseña debe tener al menos 4 caracteres.")
            return
        if nueva != conf:
            self.lbl_error.config(text="Las contraseñas nuevas no coinciden.")
            self.var_confirmar.set("")
            return
        self.resultado = nueva
        self.destroy()

    def cancelar(self):
        self.resultado = None
        self.destroy()


class DialogoConfigBackups(tk.Toplevel):
    """Configuración de copias automáticas en otro disco, retención y seguridad."""

    def __init__(self, padre, config_actual):
        super().__init__(padre)
        self.resultado = None
        self.title("Configurar copias de seguridad y auto-bloqueo")
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=24, pady=20)

        tk.Label(cont, text="Copias de seguridad automáticas",
                 font=(FONT, 15, "bold"), bg=CARD, fg=TEXT).pack(anchor="w")
        tk.Label(cont, text=f"Copia local principal: {BACKUP_DIR}",
                 font=(FONT, 8), bg=CARD, fg=MUTED).pack(anchor="w", pady=(4, 12))

        tk.Label(cont, text="Carpeta de respaldo en OTRO disco (recomendado)",
                 font=(FONT, 9, "bold"), bg=CARD, fg=TEXT).pack(anchor="w")
        fila_sec = tk.Frame(cont, bg=CARD)
        fila_sec.pack(fill="x", pady=(4, 4))
        self.var_sec = tk.StringVar(value=config_actual.get("backup_secundario_dir", ""))
        ttk.Entry(fila_sec, textvariable=self.var_sec, font=(FONT, 10)).pack(
            side=tk.LEFT, fill="x", expand=True)
        ttk.Button(fila_sec, text="Elegir...", style="Ghost.TButton",
                   command=self.elegir_carpeta).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(fila_sec, text="Sugerir disco", style="Mini.TButton",
                   command=self.sugerir_disco).pack(side=tk.LEFT, padx=(6, 0))

        self.lbl_aviso_disco = tk.Label(cont, text="", font=(FONT, 9),
                                        bg=CARD, wraplength=540, justify="left")
        self.lbl_aviso_disco.pack(anchor="w", pady=(2, 10))
        self.var_sec.trace_add("write", lambda *a: self._actualizar_aviso_disco())

        self.var_auto = tk.BooleanVar(
            value=config_actual.get("backup_auto_habilitado", "1") == "1")
        ttk.Checkbutton(
            cont,
            text="Crear y actualizar copia diaria al abrir, cada 1 hora (si hubo cambios) y al cerrar",
            variable=self.var_auto,
            style="Card.TCheckbutton",
        ).pack(anchor="w", pady=(0, 12))

        grid_num = tk.Frame(cont, bg=CARD)
        grid_num.pack(fill="x", pady=(0, 12))
        for col in range(2):
            grid_num.columnconfigure(col, weight=1, uniform="cfgnum")

        self.var_ret_diarios = tk.StringVar(
            value=str(config_actual.get("backup_retencion_diarios", DEFAULT_RETENCION_DIARIOS)))
        self.var_ret_eventos = tk.StringVar(
            value=str(config_actual.get("backup_retencion_eventos", DEFAULT_RETENCION_EVENTOS)))
        self.var_auto_lock = tk.StringVar(
            value=str(config_actual.get("admin_auto_lock_min", DEFAULT_AUTO_LOCK_MIN)))
        self.var_ret_auditoria = tk.StringVar(
            value=str(config_actual.get("auditoria_retencion_dias", DEFAULT_RETENCION_AUDITORIA_DIAS)))

        for idx, (titulo, var) in enumerate((
            ("Copias diarias a conservar", self.var_ret_diarios),
            ("Copias por evento a conservar", self.var_ret_eventos),
            ("Auto-bloqueo admin (min, 0=no)", self.var_auto_lock),
            ("Retención auditoría (días, 0=no)", self.var_ret_auditoria),
        )):
            r, c_idx = divmod(idx, 2)
            box = tk.Frame(grid_num, bg=CARD)
            box.grid(row=r, column=c_idx, sticky="ew",
                     padx=(0 if c_idx == 0 else 10, 0),
                     pady=(0 if r == 0 else 8, 0))
            tk.Label(box, text=titulo, font=(FONT, 8, "bold"),
                     bg=CARD, fg=MUTED).pack(anchor="w")
            ttk.Entry(box, textvariable=var, font=(FONT, 10)).pack(fill="x", pady=(3, 0))

        # Programación opcional en Windows
        panel_win = tk.Frame(cont, bg=STRIPE, highlightbackground=BORDER, highlightthickness=1)
        panel_win.pack(fill="x", pady=(4, 14))
        pad_win = tk.Frame(panel_win, bg=STRIPE)
        pad_win.pack(fill="x", padx=12, pady=10)
        tk.Label(pad_win, text="Respaldo diario programado en Windows (incluso sin abrir la app)",
                 font=(FONT, 9, "bold"), bg=STRIPE, fg=TEXT).pack(anchor="w")
        self.lbl_tarea_win = tk.Label(pad_win, text="", font=(FONT, 8), bg=STRIPE, fg=MUTED)
        self.lbl_tarea_win.pack(anchor="w", pady=(2, 6))

        fila_tarea = tk.Frame(pad_win, bg=STRIPE)
        fila_tarea.pack(fill="x")
        tk.Label(fila_tarea, text="Hora (HH:MM):", font=(FONT, 8),
                 bg=STRIPE, fg=MUTED).pack(side=tk.LEFT)
        self.var_hora_tarea = tk.StringVar(value="22:30")
        ttk.Entry(fila_tarea, textvariable=self.var_hora_tarea, width=7,
                  font=(FONT, 9)).pack(side=tk.LEFT, padx=(4, 8))
        ttk.Button(fila_tarea, text="Programar tarea diaria", style="Mini.TButton",
                   command=self.programar_tarea_windows).pack(side=tk.LEFT)
        ttk.Button(fila_tarea, text="Quitar tarea", style="Mini.TButton",
                   command=self.quitar_tarea_windows).pack(side=tk.LEFT, padx=(6, 0))

        botones = tk.Frame(cont, bg=CARD)
        botones.pack(fill="x", pady=(8, 0))
        ttk.Button(botones, text="Cancelar", style="Ghost.TButton",
                   command=self.cancelar).pack(side=tk.LEFT)
        ttk.Button(botones, text="Guardar configuración", style="Success.TButton",
                   command=self.confirmar).pack(side=tk.RIGHT)

        self._actualizar_aviso_disco()
        self._actualizar_estado_tarea()
        self.bind("<Escape>", lambda e: self.cancelar())
        centrar_en_padre(self, padre, 660, 520, ajustar_minimo=True)

    def _actualizar_aviso_disco(self):
        ruta = self.var_sec.get().strip()
        if not ruta:
            self.lbl_aviso_disco.config(
                text="⚠️ Sin carpeta externa configurada. Si falla este disco, no habrá copia afuera.",
                fg=WARNING,
            )
            return
        try:
            if es_mismo_disco(ruta, BASE_DIR):
                self.lbl_aviso_disco.config(
                    text=f"⚠️ Atención: esa ruta está en el mismo disco ({BASE_DIR.drive}) que la base principal. Elegí otro disco o unidad.",
                    fg=WARNING,
                )
            else:
                self.lbl_aviso_disco.config(
                    text=f"✅ Copia externa en otro disco ({Path(ruta).resolve().drive or ruta}).",
                    fg=SUCCESS_DARK,
                )
        except OSError:
            self.lbl_aviso_disco.config(text="⚠️ Ruta no válida.", fg=DANGER)

    def elegir_carpeta(self):
        inicial = self.var_sec.get().strip()
        if not inicial:
            otros = detectar_otros_discos(BASE_DIR)
            inicial = str(otros[0]) if otros else str(BASE_DIR)
        ruta = filedialog.askdirectory(
            parent=self,
            title="Elegir carpeta en otro disco para copias de seguridad",
            initialdir=inicial,
        )
        if ruta:
            self.var_sec.set(str(Path(ruta)))

    def sugerir_disco(self):
        otros = detectar_otros_discos(BASE_DIR)
        if not otros:
            messagebox.showinfo(
                "Otro disco",
                "No se detectó otra unidad de disco conectada en este momento.\n"
                "Podés conectar un pendrive/disco externo o elegir una carpeta manualmente.",
                parent=self,
            )
            return
        sugerida = otros[0] / "Backups_Kiosco"
        self.var_sec.set(str(sugerida))

    def _flags_subprocess(self):
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _actualizar_estado_tarea(self):
        if os.name != "nt":
            self.lbl_tarea_win.config(text="Disponible solo en Windows.")
            return
        try:
            res = subprocess.run(
                ["schtasks", "/Query", "/TN", WINDOWS_BACKUP_TASK_NAME],
                capture_output=True, text=True, timeout=5,
                creationflags=self._flags_subprocess(),
            )
            if res.returncode == 0:
                self.lbl_tarea_win.config(
                    text=f"✅ Tarea «{WINDOWS_BACKUP_TASK_NAME}» activa en Windows.",
                    fg=SUCCESS_DARK,
                )
            else:
                self.lbl_tarea_win.config(
                    text="Estado: todavía no hay tarea diaria programada en Windows.",
                    fg=MUTED,
                )
        except Exception:
            self.lbl_tarea_win.config(text="No se pudo consultar el Programador de tareas.", fg=MUTED)

    def programar_tarea_windows(self):
        if os.name != "nt":
            messagebox.showinfo("Windows", "Esta función es solo para Windows.", parent=self)
            return
        hora = self.var_hora_tarea.get().strip()
        if not re.match(r"^(?:[01]\d|2[0-3]):[0-5]\d$", hora):
            messagebox.showwarning("Hora inválida", "Ingresá la hora en formato HH:MM (ej: 22:30).",
                                   parent=self)
            return
        if getattr(sys, "frozen", False):
            comando = f'"{Path(sys.executable).resolve()}" --backup-solo'
        else:
            exe = Path(sys.executable)
            pythonw = exe.with_name("pythonw.exe")
            interprete = str(pythonw if pythonw.exists() else exe)
            script = str(Path(__file__).resolve())
            comando = f'"{interprete}" "{script}" --backup-solo'
        try:
            res = subprocess.run(
                [
                    "schtasks", "/Create", "/F",
                    "/SC", "DAILY",
                    "/TN", WINDOWS_BACKUP_TASK_NAME,
                    "/TR", comando,
                    "/ST", hora,
                ],
                capture_output=True, text=True, timeout=10,
                creationflags=self._flags_subprocess(),
            )
            if res.returncode == 0:
                messagebox.showinfo(
                    "Tarea programada",
                    f"Se programó el respaldo diario automático en Windows a las {hora} hs.\n\n"
                    "Recordá guardar la configuración para que use la carpeta externa elegida.",
                    parent=self,
                )
            else:
                detalle = (res.stderr or res.stdout or "").strip()
                messagebox.showerror(
                    "No se pudo programar",
                    f"Windows rechazó la creación de la tarea:\n{detalle}",
                    parent=self,
                )
        except Exception as err:
            messagebox.showerror("Error", f"No se pudo ejecutar schtasks:\n{err}", parent=self)
        self._actualizar_estado_tarea()

    def quitar_tarea_windows(self):
        if os.name != "nt":
            return
        try:
            res = subprocess.run(
                ["schtasks", "/Delete", "/F", "/TN", WINDOWS_BACKUP_TASK_NAME],
                capture_output=True, text=True, timeout=10,
                creationflags=self._flags_subprocess(),
            )
            if res.returncode == 0:
                messagebox.showinfo("Tarea eliminada", "Se quitó la tarea diaria de Windows.",
                                    parent=self)
            else:
                messagebox.showinfo("Sin cambios", "No había una tarea programada activa.",
                                    parent=self)
        except Exception as err:
            messagebox.showerror("Error", str(err), parent=self)
        self._actualizar_estado_tarea()

    def confirmar(self):
        sec = self.var_sec.get().strip()
        if sec:
            try:
                Path(sec).mkdir(parents=True, exist_ok=True)
                prueba = Path(sec) / f".test_permiso_{os.getpid()}"
                prueba.write_text("ok", encoding="utf-8")
                prueba.unlink(missing_ok=True)
            except Exception as err:
                messagebox.showerror(
                    "Carpeta no accesible",
                    f"No se pudo escribir en la carpeta externa elegida:\n{sec}\n\n{err}",
                    parent=self,
                )
                return

        try:
            ret_d = int(self.var_ret_diarios.get().strip())
            ret_e = int(self.var_ret_eventos.get().strip())
            auto_lock = int(self.var_auto_lock.get().strip())
            ret_aud = int(self.var_ret_auditoria.get().strip())
            if ret_d < 1 or ret_e < 1 or auto_lock < 0 or ret_aud < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Valores inválidos",
                "Revisá los valores numéricos: las retenciones de copias deben ser >= 1; "
                "el auto-bloqueo y los días de auditoría deben ser >= 0.",
                parent=self,
            )
            return

        self.resultado = {
            "backup_secundario_dir": sec,
            "backup_auto_habilitado": "1" if self.var_auto.get() else "0",
            "backup_retencion_diarios": str(ret_d),
            "backup_retencion_eventos": str(ret_e),
            "admin_auto_lock_min": str(auto_lock),
            "auditoria_retencion_dias": str(ret_aud),
        }
        self.destroy()

    def cancelar(self):
        self.resultado = None
        self.destroy()


class DialogoRestaurarBackup(tk.Toplevel):
    """Lista copias locales y externas verificadas para restaurar la base de datos."""

    def __init__(self, padre, secundario_dir=""):
        super().__init__(padre)
        self.resultado = None
        self.secundario_dir = (secundario_dir or "").strip()
        self.rutas_por_iid = {}

        self.title("Restaurar copia de seguridad")
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=22, pady=18)

        tk.Label(cont, text="Restaurar base de datos", font=(FONT, 15, "bold"),
                 bg=CARD, fg=DANGER).pack(anchor="w")
        tk.Label(
            cont,
            text=("Elegí una copia para restaurar. Antes de reemplazar, el sistema verifica "
                  "la integridad de la copia y guarda un respaldo del estado actual."),
            font=(FONT, 9), bg=CARD, fg=MUTED, wraplength=660, justify="left",
        ).pack(anchor="w", pady=(4, 10))

        botones = tk.Frame(cont, bg=CARD)
        botones.pack(fill="x", side=tk.BOTTOM)
        ttk.Button(botones, text="Cancelar", style="Ghost.TButton",
                   command=self.cancelar).pack(side="left")
        ttk.Button(botones, text="Buscar otro archivo .db...", style="Ghost.TButton",
                   command=self.buscar_archivo).pack(side="left", padx=(8, 0))
        ttk.Button(botones, text="Restaurar copia seleccionada", style="Danger.TButton",
                   command=self.restaurar_seleccion).pack(side="right")

        self.lbl_ruta = tk.Label(cont, text="Seleccioná una copia de la lista o buscá un archivo .db.",
                                 font=(FONT, 8), bg=CARD, fg=MUTED, anchor="w")
        self.lbl_ruta.pack(fill="x", side=tk.BOTTOM, pady=(8, 10))

        marco = tk.Frame(cont, bg=CARD)
        marco.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(
            marco,
            columns=("fecha", "tipo", "origen", "tamano", "archivo"),
            show="headings",
            height=9,
            selectmode="browse",
        )
        for col, txt, ancho, anc in (
            ("fecha", "Fecha / Hora", 155, "w"),
            ("tipo", "Tipo", 130, "w"),
            ("origen", "Ubicación", 90, "center"),
            ("tamano", "Tamaño", 80, "e"),
            ("archivo", "Archivo", 210, "w"),
        ):
            self.tree.heading(col, text=txt)
            self.tree.column(col, width=ancho, anchor=anc, stretch=(col == "archivo"))
        vsb = ttk.Scrollbar(marco, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.restaurar_seleccion())
        self.tree.bind("<<TreeviewSelect>>", self._al_seleccionar)

        self._cargar_lista()
        self.bind("<Escape>", lambda e: self.cancelar())
        centrar_en_padre(self, padre, 740, 480, ajustar_minimo=True)

    def _cargar_lista(self):
        candidatos = []
        origenes = [(BACKUP_DIR, "Local")]
        if self.secundario_dir:
            sec = Path(self.secundario_dir)
            if sec.is_dir() and sec.resolve() != BACKUP_DIR.resolve():
                origenes.append((sec, "Externo"))

        for carpeta, origen in origenes:
            if not carpeta.is_dir():
                continue
            for p in carpeta.glob("*.db"):
                if not p.is_file() or p.name.startswith(".tmp_"):
                    continue
                try:
                    st = p.stat()
                    fecha_txt, tipo, orig = _clasificar_archivo_backup(p, origen)
                    candidatos.append((st.st_mtime, fecha_txt, tipo, orig, st.st_size, p))
                except OSError:
                    continue

        candidatos.sort(key=lambda item: item[0], reverse=True)
        for idx, (_, fecha_txt, tipo, orig, size, ruta) in enumerate(candidatos):
            iid = f"bk_{idx}"
            self.rutas_por_iid[iid] = ruta
            tam_txt = f"{max(1, round(size / 1024))} KB"
            self.tree.insert("", tk.END, iid=iid,
                             values=(fecha_txt, tipo, orig, tam_txt, ruta.name))

    def _al_seleccionar(self, event=None):
        sel = self.tree.selection()
        if sel and sel[0] in self.rutas_por_iid:
            self.lbl_ruta.config(text=f"Ruta: {self.rutas_por_iid[sel[0]]}")

    def _validar_y_confirmar(self, ruta):
        ok, detalle = verificar_integridad_sqlite(ruta)
        if not ok:
            messagebox.showerror(
                "Copia dañada o inválida",
                f"No se puede restaurar este archivo porque falló la verificación:\n\n{detalle}",
                parent=self,
            )
            return
        dialogo = DialogoConfirmacionTexto(
            self,
            "Confirmar restauración",
            f"Se reemplazará la base de datos actual por:\n{ruta.name}\n\n"
            "Antes se creará una copia de seguridad del estado actual.",
            "RESTAURAR",
        )
        self.wait_window(dialogo)
        if dialogo.confirmado:
            self.resultado = ruta
            self.destroy()

    def restaurar_seleccion(self):
        sel = self.tree.selection()
        if not sel or sel[0] not in self.rutas_por_iid:
            messagebox.showwarning("Sin selección", "Seleccioná una copia de seguridad primero.",
                                   parent=self)
            return
        self._validar_y_confirmar(self.rutas_por_iid[sel[0]])

    def buscar_archivo(self):
        ruta_txt = filedialog.askopenfilename(
            parent=self,
            title="Seleccionar copia de seguridad (.db)",
            filetypes=[("Base de datos SQLite", "*.db"), ("Todos los archivos", "*.*")],
        )
        if ruta_txt:
            self._validar_y_confirmar(Path(ruta_txt))

    def cancelar(self):
        self.resultado = None
        self.destroy()


class DialogoDepurarAuditoria(tk.Toplevel):
    """Selector de criterio para depuración manual de auditoría."""

    def __init__(self, padre):
        super().__init__(padre)
        self.resultado = None
        self.title("Depurar historial de auditoría")
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=24, pady=20)
        tk.Label(cont, text="Depurar historial de auditoría", font=(FONT, 14, "bold"),
                 bg=CARD, fg=TEXT).pack(anchor="w")
        tk.Label(
            cont,
            text=("Elegí qué registros querés eliminar. Se pedirá tu contraseña de administrador, "
                  "se hará una copia de seguridad automática y quedará registrado el evento de limpieza."),
            font=(FONT, 9), bg=CARD, fg=MUTED, wraplength=420, justify="left",
        ).pack(anchor="w", pady=(6, 12))

        self.var_opcion = tk.StringVar(value="30")
        for val, txt in (
            ("30", "Eliminar registros anteriores a 30 días (conserva el último mes)"),
            ("90", "Eliminar registros anteriores a 90 días (conserva los últimos 3 meses)"),
            ("todo", "Eliminar TODO el historial de auditoría"),
        ):
            ttk.Radiobutton(
                cont, text=txt, value=val, variable=self.var_opcion,
                style="Card.TRadiobutton",
            ).pack(anchor="w", pady=4)

        botones = tk.Frame(cont, bg=CARD)
        botones.pack(fill="x", pady=(16, 0))
        ttk.Button(botones, text="Cancelar", style="Ghost.TButton",
                   command=self.cancelar).pack(side="left")
        ttk.Button(botones, text="Continuar", style="Danger.TButton",
                   command=self.confirmar).pack(side="right")

        self.bind("<Return>", lambda e: self.confirmar())
        self.bind("<Escape>", lambda e: self.cancelar())
        centrar_en_padre(self, padre, 480, 290, ajustar_minimo=True)

    def confirmar(self):
        self.resultado = self.var_opcion.get()
        self.destroy()

    def cancelar(self):
        self.resultado = None
        self.destroy()


class DialogoAuditoria(tk.Toplevel):
    """Visor del registro de auditoría (solo administrador)."""

    CATEGORIAS = {
        "Todas": None,
        "Seguridad y Backups": (
            "CREAR_PIN", "CAMBIAR_PIN", "ADMIN_DESBLOQUEADO", "ADMIN_BLOQUEADO",
            "CONFIG_BACKUPS", "RESTAURAR_BACKUP", "LIMPIAR_AUDITORIA",
        ),
        "Ventas e Historial": ("ELIMINAR_VENTA", "REINICIAR_HISTORIAL", "EXPORTAR_VENTAS"),
        "Productos y Stock": (
            "CREAR_PRODUCTO", "EDITAR_PRODUCTO", "DESACTIVAR_PRODUCTO",
            "REACTIVAR_PRODUCTO", "ELIMINAR_CATEGORIA", "IMPORTAR_INVENTARIO",
            "EXPORTAR_INVENTARIO",
        ),
        "Promos": ("CREAR_PROMO", "EDITAR_PROMO", "ELIMINAR_PROMO"),
    }

    def __init__(self, padre, app):
        super().__init__(padre)
        self.app = app
        self.c = app.c
        self.filas_actuales = []

        self.title("Registro de auditoría")
        self.configure(bg=CARD)
        self.minsize(820, 520)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=22, pady=18)

        cab = tk.Frame(cont, bg=CARD)
        cab.pack(fill="x", pady=(0, 10))
        izq = tk.Frame(cab, bg=CARD)
        izq.pack(side="left")
        tk.Label(izq, text="Registro de auditoría", font=(FONT, 15, "bold"),
                 bg=CARD, fg=TEXT).pack(anchor="w")
        ret_dias = self.app._obtener_config_backups()["auditoria_retencion_dias"]
        txt_ret = (
            f"Auto-limpieza: > {ret_dias} días"
            if ret_dias > 0 else "Auto-limpieza: desactivada"
        )
        tk.Label(
            izq,
            text=f"Historial de acciones administrativas y cambios críticos · {txt_ret}.",
            font=(FONT, 9), bg=CARD, fg=MUTED,
        ).pack(anchor="w", pady=(2, 0))
        ttk.Button(cab, text="Exportar CSV", style="Accent.TButton",
                   command=self.exportar_csv).pack(side="right", pady=4)

        filtros = tk.Frame(cont, bg=STRIPE, highlightbackground=BORDER, highlightthickness=1)
        filtros.pack(fill="x", pady=(0, 10))
        fila_f = tk.Frame(filtros, bg=STRIPE)
        fila_f.pack(fill="x", padx=12, pady=8)

        tk.Label(fila_f, text="Periodo:", font=(FONT, 8, "bold"),
                 bg=STRIPE, fg=MUTED).pack(side="left")
        self.var_periodo = tk.StringVar(value="30 días")
        cb_per = ttk.Combobox(
            fila_f, textvariable=self.var_periodo, state="readonly", width=11,
            values=("Hoy", "7 días", "30 días", "Todo"), font=(FONT, 9),
        )
        cb_per.pack(side="left", padx=(4, 12))
        cb_per.bind("<<ComboboxSelected>>", lambda e: self.cargar())

        tk.Label(fila_f, text="Categoría:", font=(FONT, 8, "bold"),
                 bg=STRIPE, fg=MUTED).pack(side="left")
        self.var_cat = tk.StringVar(value="Todas")
        cb_cat = ttk.Combobox(
            fila_f, textvariable=self.var_cat, state="readonly", width=20,
            values=tuple(self.CATEGORIAS.keys()), font=(FONT, 9),
        )
        cb_cat.pack(side="left", padx=(4, 12))
        cb_cat.bind("<<ComboboxSelected>>", lambda e: self.cargar())

        tk.Label(fila_f, text="Buscar:", font=(FONT, 8, "bold"),
                 bg=STRIPE, fg=MUTED).pack(side="left")
        self.var_buscar = tk.StringVar()
        e_busq = ttk.Entry(fila_f, textvariable=self.var_buscar, font=(FONT, 9))
        e_busq.pack(side="left", fill="x", expand=True, padx=(4, 8))
        self.var_buscar.trace_add("write", lambda *a: self.cargar())

        self.lbl_count = tk.Label(fila_f, text="", font=(FONT, 8, "bold"),
                                  bg=STRIPE, fg=PRIMARY)
        self.lbl_count.pack(side="right")

        pie = tk.Frame(cont, bg=CARD)
        pie.pack(fill="x", side=tk.BOTTOM)
        ttk.Button(pie, text="Depurar historial...", style="Danger.TButton",
                   command=self.depurar_historial).pack(side="left")
        ttk.Button(pie, text="Cerrar", style="Ghost.TButton",
                   command=self.destroy).pack(side="right")

        panel_det = tk.Frame(cont, bg=STRIPE, highlightbackground=BORDER, highlightthickness=1)
        panel_det.pack(fill="x", side=tk.BOTTOM, pady=(10, 10))
        self.lbl_detalle = tk.Label(
            panel_det,
            text="Seleccioná un registro para ver el detalle completo.",
            font=(FONT, 9), bg=STRIPE, fg=TEXT, justify="left", anchor="nw",
            wraplength=840, height=3, padx=10, pady=8,
        )
        self.lbl_detalle.pack(fill="x")

        marco = tk.Frame(cont, bg=CARD)
        marco.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(
            marco,
            columns=("fecha", "accion", "entidad", "detalle"),
            show="headings",
            height=10,
            selectmode="browse",
        )
        for col, txt, ancho, anc in (
            ("fecha", "Fecha y hora", 150, "w"),
            ("accion", "Acción", 165, "w"),
            ("entidad", "Referencia", 155, "w"),
            ("detalle", "Detalle", 380, "w"),
        ):
            self.tree.heading(col, text=txt)
            self.tree.column(col, width=ancho, anchor=anc, stretch=(col == "detalle"))

        vsb = ttk.Scrollbar(marco, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.tag_configure("par", background=STRIPE)
        self.tree.tag_configure("critico", background=OUT_BG, foreground=OUT_FG)
        self.tree.tag_configure("seguridad", background=LOW_BG, foreground=LOW_FG)
        self.tree.bind("<<TreeviewSelect>>", self._mostrar_detalle)

        self.cargar()
        self.bind("<Escape>", lambda e: self.destroy())
        centrar_en_padre(self, padre, 920, 620, ajustar_minimo=True)

    def cargar(self):
        conds = ["1 = 1"]
        params = []
        per = self.var_periodo.get()
        if per == "Hoy":
            conds.append("date(fecha) = date('now', 'localtime')")
        elif per == "7 días":
            conds.append("date(fecha) >= date('now', 'localtime', '-7 day')")
        elif per == "30 días":
            conds.append("date(fecha) >= date('now', 'localtime', '-30 day')")

        acciones = self.CATEGORIAS.get(self.var_cat.get())
        if acciones:
            placeholders = ",".join("?" for _ in acciones)
            conds.append(f"accion IN ({placeholders})")
            params.extend(acciones)

        busq = self.var_buscar.get().strip().lower()
        if busq:
            like = f"%{busq}%"
            conds.append("(LOWER(accion) LIKE ? OR LOWER(entidad) LIKE ? OR LOWER(detalle) LIKE ?)")
            params.extend([like, like, like])

        sql = (
            "SELECT id, fecha, accion, entidad, detalle FROM auditoria "
            f"WHERE {' AND '.join(conds)} ORDER BY id DESC LIMIT 500"
        )
        self.filas_actuales = self.c.execute(sql, params).fetchall()

        for item in self.tree.get_children():
            self.tree.delete(item)

        criticos = {"ELIMINAR_VENTA", "REINICIAR_HISTORIAL", "RESTAURAR_BACKUP"}
        seguridad = {
            "CREAR_PIN", "CAMBIAR_PIN", "ADMIN_DESBLOQUEADO", "ADMIN_BLOQUEADO",
            "CONFIG_BACKUPS", "LIMPIAR_AUDITORIA",
        }
        for i, f in enumerate(self.filas_actuales):
            accion = f["accion"]
            if accion in criticos:
                tags = ("critico",)
            elif accion in seguridad:
                tags = ("seguridad",)
            else:
                tags = ("par",) if i % 2 else ()
            self.tree.insert(
                "", tk.END, iid=str(i),
                values=(fecha_legible(f["fecha"]), accion, f["entidad"], f["detalle"]),
                tags=tags,
            )
        self.lbl_count.config(text=plural(len(self.filas_actuales), "evento", "eventos"))
        self.lbl_detalle.config(text="Seleccioná un registro para ver el detalle completo.")

    def _mostrar_detalle(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.filas_actuales):
            f = self.filas_actuales[idx]
            ref = f" · {f['entidad']}" if f["entidad"] else ""
            self.lbl_detalle.config(
                text=f"[{fecha_legible(f['fecha'])}] {f['accion']}{ref}\n{f['detalle']}"
            )

    def exportar_csv(self):
        if not self.filas_actuales:
            messagebox.showwarning("Sin datos", "No hay eventos para exportar con este filtro.",
                                   parent=self)
            return
        ruta = filedialog.asksaveasfilename(
            parent=self, title="Exportar auditoría",
            defaultextension=".csv",
            initialfile=f"auditoria_{date.today():%Y-%m-%d}.csv",
            filetypes=[("Archivo CSV", "*.csv")],
        )
        if not ruta:
            return
        try:
            with open(ruta, "w", newline="", encoding="utf-8-sig") as archivo:
                writer = csv.writer(archivo, delimiter=";")
                writer.writerow(["ID", "Fecha", "Acción", "Referencia", "Detalle"])
                for f in self.filas_actuales:
                    writer.writerow([f["id"], fecha_legible(f["fecha"]), f["accion"],
                                     f["entidad"], f["detalle"]])
            messagebox.showinfo("Exportado", f"Auditoría exportada en:\n{ruta}", parent=self)
        except Exception as err:
            messagebox.showerror("Error al exportar", str(err), parent=self)

    def depurar_historial(self):
        sel = DialogoDepurarAuditoria(self)
        self.wait_window(sel)
        opcion = sel.resultado
        if not opcion:
            return

        if not self.app.verificar_admin(forzar=True):
            return

        if opcion in ("30", "90"):
            dias = int(opcion)
            where = "date(fecha) < date('now', 'localtime', ?)"
            params = (f"-{dias} day",)
            etiqueta = f"Anteriores a {dias} días"
        else:
            where = "1 = 1"
            params = ()
            etiqueta = "Todo el historial"

        cantidad = int(
            self.c.execute(f"SELECT COUNT(*) AS n FROM auditoria WHERE {where}", params).fetchone()["n"]
            or 0
        )
        if cantidad == 0:
            messagebox.showinfo(
                "Sin registros",
                "No hay registros de auditoría que coincidan con ese criterio.",
                parent=self,
            )
            return

        if opcion == "todo":
            conf = DialogoConfirmacionTexto(
                self,
                "Confirmar borrado total",
                f"Se eliminarán los {plural(cantidad, 'registro', 'registros')} de auditoría.\n\n"
                "Antes se guardará una copia de seguridad automática.",
                "BORRAR",
            )
            self.wait_window(conf)
            if not conf.confirmado:
                return
        else:
            if not messagebox.askyesno(
                "Confirmar depuración",
                f"Se eliminarán {plural(cantidad, 'registro', 'registros')} de auditoría ({etiqueta.lower()}).\n\n"
                "Antes se guardará una copia de seguridad automática.\n¿Querés continuar?",
                parent=self,
            ):
                return

        self.app.crear_backup("antes_limpiar_auditoria", silencioso=True)
        try:
            with self.app.conn:
                self.c.execute(f"DELETE FROM auditoria WHERE {where}", params)
        except Exception as err:
            messagebox.showerror("Error", f"No se pudo depurar la auditoría:\n{err}", parent=self)
            return

        self.app.registrar_auditoria(
            "LIMPIAR_AUDITORIA",
            etiqueta,
            f"Depuración manual: {plural(cantidad, 'registro eliminado', 'registros eliminados')}",
        )
        self.app._marcar_db_modificada()
        self.cargar()
        self.app.set_status(f"Auditoría depurada ({plural(cantidad, 'registro eliminado', 'registros eliminados')}).", "ok")


# ---------------------------------------------------------------------------
# Aplicacion principal
# ---------------------------------------------------------------------------
class DialogoConfigActualizacion(tk.Toplevel):
    """Configura la dirección del version.json y el chequeo automático."""

    def __init__(self, padre, config):
        super().__init__(padre)
        self.resultado = None
        self.var_url = tk.StringVar(value=config.get("url_version", ""))
        self.var_auto = tk.BooleanVar(value=bool(config.get("verificar_al_iniciar", True)))
        try:
            self.timeout = max(3, min(60, int(config.get("timeout_segundos", 10) or 10)))
        except (TypeError, ValueError):
            self.timeout = 10

        self.title("Configurar actualizaciones")
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=24, pady=20)

        tk.Label(cont, text="Actualizaciones de la aplicación", font=(FONT, 15, "bold"),
                 bg=CARD, fg=TEXT).pack(anchor="w")
        tk.Label(
            cont,
            text="La app va a consultar este archivo para saber si hay una versión nueva.",
            font=(FONT, 9), bg=CARD, fg=MUTED, justify="left", wraplength=610,
        ).pack(anchor="w", pady=(2, 14))

        tk.Label(cont, text="Dirección del archivo version.json", font=(FONT, 9, "bold"),
                 bg=CARD, fg=MUTED).pack(anchor="w")
        entrada = ttk.Entry(cont, textvariable=self.var_url, font=(FONT, 10))
        entrada.pack(fill="x", pady=(4, 8))

        ejemplo = (
            "Ejemplo para GitHub Releases:\n"
            "https://github.com/USUARIO/REPO/releases/latest/download/version.json\n\n"
            "El repositorio puede ser público (no hace falta compartir el código de la base)."
        )
        tk.Label(cont, text=ejemplo, font=(FONT, 8), bg=CARD, fg=MUTED,
                 justify="left", wraplength=610).pack(anchor="w", pady=(0, 10))

        tk.Checkbutton(
            cont,
            text="Buscar actualizaciones automáticamente al abrir la aplicación",
            variable=self.var_auto,
            bg=CARD, fg=TEXT, activebackground=CARD, activeforeground=TEXT,
            selectcolor=CARD, highlightthickness=0, bd=0, font=(FONT, 9),
        ).pack(anchor="w", pady=(0, 14))

        botones = tk.Frame(cont, bg=CARD)
        botones.pack(fill="x")
        ttk.Button(botones, text="Cancelar", style="Ghost.TButton",
                   command=self.cancelar).pack(side="left")
        ttk.Button(botones, text="Guardar", style="Accent.TButton",
                   command=self.guardar).pack(side="right")

        self.bind("<Escape>", lambda e: self.cancelar())
        self.bind("<Return>", lambda e: self.guardar())
        centrar_en_padre(self, padre, 670, 380)
        self.after(80, entrada.focus_set)

    def guardar(self):
        url = self.var_url.get().strip()
        if url:
            try:
                validar_url_actualizacion(url)
            except ValueError as error:
                messagebox.showerror("Dirección inválida", str(error), parent=self)
                return
        self.resultado = {
            "url_version": url,
            "verificar_al_iniciar": bool(self.var_auto.get()),
            "timeout_segundos": self.timeout,
        }
        self.destroy()

    def cancelar(self):
        self.resultado = None
        self.destroy()


class DialogoDescargaActualizacion(tk.Toplevel):
    """Ventana de progreso de descarga con opción de cancelar."""

    def __init__(self, padre, version):
        super().__init__(padre)
        self.cancelado = threading.Event()
        self._cerrado = False

        self.title("Descargando actualización")
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(padre)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.cancelar)

        cont = tk.Frame(self, bg=CARD)
        cont.pack(fill="both", expand=True, padx=24, pady=20)

        tk.Label(cont, text=f"Descargando la versión {version}", font=(FONT, 14, "bold"),
                 bg=CARD, fg=TEXT).pack(anchor="w")
        tk.Label(cont, text="No cierres la aplicación hasta que termine.",
                 font=(FONT, 9), bg=CARD, fg=MUTED).pack(anchor="w", pady=(2, 14))

        self.barra = ttk.Progressbar(cont, mode="determinate", maximum=100)
        self.barra.pack(fill="x", pady=(0, 8))
        self.lbl_estado = tk.Label(cont, text="Conectando...", font=(FONT, 9),
                                   bg=CARD, fg=MUTED, anchor="w")
        self.lbl_estado.pack(fill="x")

        botones = tk.Frame(cont, bg=CARD)
        botones.pack(fill="x", pady=(18, 0))
        self.btn_cancelar = ttk.Button(botones, text="Cancelar", style="Ghost.TButton",
                                       command=self.cancelar)
        self.btn_cancelar.pack(side="right")

        self.bind("<Escape>", lambda e: self.cancelar())
        centrar_en_padre(self, padre, 500, 240)

    def progreso(self, recibidos, total):
        if self._cerrado or self.cancelado.is_set():
            return
        try:
            if total > 0:
                if str(self.barra.cget("mode")) != "determinate":
                    self.barra.stop()
                    self.barra.config(mode="determinate")
                porcentaje = min(100.0, (recibidos / total) * 100.0)
                self.barra["value"] = porcentaje
                self.lbl_estado.config(
                    text=f"{recibidos / 1048576:.1f} de {total / 1048576:.1f} MB"
                )
            else:
                if str(self.barra.cget("mode")) != "indeterminate":
                    self.barra.config(mode="indeterminate")
                    self.barra.start(15)
                self.lbl_estado.config(text=f"{recibidos / 1048576:.1f} MB descargados")
        except tk.TclError:
            pass

    def cancelar(self):
        if self._cerrado:
            return
        self.cancelado.set()
        self.btn_cancelar.config(state="disabled")
        self.lbl_estado.config(text="Cancelando...")

    def cerrar(self):
        if self._cerrado:
            return
        self._cerrado = True
        try:
            self.barra.stop()
        except tk.TclError:
            pass
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


# ---------------------------------------------------------------------------
# Aplicacion principal
# ---------------------------------------------------------------------------
class SistemaKiosco:
    def __init__(self, root):
        self.root = root
        self.root.title(f"{APP_NAME} · {APP_SUBTITLE}")
        self.root.minsize(1160, 720)
        self.root.configure(bg=BG)
        self._centrar_principal()

        self.carrito = []
        self.total_venta = 0.0
        self.ultima_venta_id = None
        self.periodo_actual = "hoy"
        self.rango_actual = None
        self.inv_data = []
        self.inv_sort = ("nombre", False)
        self.conta_ventas = []
        self._reloj_id = None
        self._backup_timer_id = None
        self.admin_desbloqueado = False
        self._ultima_actividad_admin = time.monotonic()
        self._db_modificada = False
        self._ultimo_backup_auto_ts = time.monotonic()
        self._fecha_ultimo_backup = date.today()
        self._ultimo_error_backup = None
        self._sugerencias_visibles = False
        self._ignorar_trace_scan = False
        self.promo_items = []
        self.promos_data = []
        self._actualizacion_pendiente = None
        self._actualizacion_lanzada = False
        self._update_check_en_curso = False
        self._update_timer_id = None
        self._descarga_en_curso = False
        self._limpieza_timer_id = None
        self._ui_queue = queue.Queue()
        self._ui_queue_id = None

        limpiar_restos_actualizacion()

        self._configurar_estilos()
        self._crear_encabezado()
        self._crear_barra_estado()
        self._crear_menu()

        self._conectar_db()
        self.iniciar_db()
        self._respaldo_inicial()

        self._crear_pestanas()
        self._atajos()
        self.root.bind_all("<KeyPress>", self._registrar_actividad, add="+")
        self.root.bind_all("<ButtonPress>", self._registrar_actividad, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self.al_cerrar)
        self.actualizar_reloj()
        self._programar_chequeo_backup()
        self._update_timer_id = self.root.after(10000, self._chequeo_actualizacion_inicial)
        self._limpieza_timer_id = self.root.after(60000, self._limpiar_restos_seguro)
        self._ui_queue_id = self.root.after(75, self._procesar_cola_ui)
        self.refrescar_todo()
        self.notebook.select(1)

    # ------------------------------------------------------------------
    # Configuracion general
    # ------------------------------------------------------------------
    def _centrar_principal(self):
        ancho, alto = 1320, 820
        x = max(0, (self.root.winfo_screenwidth() - ancho) // 2)
        y = max(0, (self.root.winfo_screenheight() - alto) // 2 - 20)
        self.root.geometry(f"{ancho}x{alto}+{x}+{y}")

    def _configurar_estilos(self):
        estilo = ttk.Style(self.root)
        try:
            estilo.theme_use("clam")
        except tk.TclError:
            pass
        estilo.configure(".", font=(FONT, 10), background=BG, foreground=TEXT)
        estilo.configure("TFrame", background=BG)
        estilo.configure("Card.TFrame", background=CARD)
        estilo.configure("TLabel", background=BG, foreground=TEXT)
        estilo.configure("Card.TLabel", background=CARD, foreground=TEXT)
        estilo.configure("Muted.TLabel", background=CARD, foreground=MUTED,
                         font=(FONT, 8))
        estilo.configure("TEntry", fieldbackground=CARD, foreground=TEXT, padding=6)
        estilo.configure("Scan.TEntry", padding=10)

        estilo.configure("TButton", font=(FONT, 9, "bold"), padding=(12, 8),
                         background="#e2e8f0", foreground=TEXT, borderwidth=0)
        estilo.map("TButton", background=[("active", "#cbd5e1"), ("pressed", "#cbd5e1")])
        estilo.configure("Accent.TButton", background=PRIMARY, foreground="white")
        estilo.map("Accent.TButton", background=[("active", PRIMARY_DARK),
                                                 ("pressed", PRIMARY_DARK)])
        estilo.configure("Success.TButton", background=SUCCESS, foreground="white")
        estilo.map("Success.TButton", background=[("active", SUCCESS_DARK),
                                                  ("pressed", SUCCESS_DARK)])
        estilo.configure("Danger.TButton", background=DANGER, foreground="white")
        estilo.map("Danger.TButton", background=[("active", DANGER_DARK),
                                                 ("pressed", DANGER_DARK)])
        estilo.configure("Ghost.TButton", background="#e2e8f0", foreground=TEXT)
        estilo.configure("Mini.TButton", font=(FONT, 8, "bold"), padding=(8, 4))
        estilo.configure("Cobrar.TButton", font=(FONT, 14, "bold"), padding=(18, 16),
                         background=SUCCESS, foreground="white")
        estilo.map("Cobrar.TButton", background=[("active", SUCCESS_DARK),
                                                 ("pressed", SUCCESS_DARK)])

        estilo.configure("Card.TRadiobutton", background=CARD, foreground=TEXT,
                         font=(FONT, 10))
        estilo.configure("Card.TCheckbutton", background=CARD, foreground=TEXT,
                         font=(FONT, 9))
        estilo.configure("TCombobox", padding=5)
        estilo.configure("TNotebook", background=BG, borderwidth=0)
        estilo.configure("TNotebook.Tab", background="#dde5ef", foreground=MUTED,
                         padding=(20, 12), font=(FONT, 10, "bold"), borderwidth=0)
        estilo.map("TNotebook.Tab",
                   background=[("selected", CARD), ("active", "#e8eef6")],
                   foreground=[("selected", PRIMARY)])
        estilo.configure("Treeview", background=CARD, fieldbackground=CARD,
                         foreground=TEXT, rowheight=30, font=(FONT, 10), borderwidth=0)
        estilo.configure("Treeview.Heading", background="#f1f5f9", foreground=MUTED,
                         font=(FONT, 8, "bold"), padding=(8, 8), relief="flat")
        estilo.map("Treeview.Heading", background=[("active", "#e2e8f0")])
        estilo.map("Treeview", background=[("selected", "#dbeafe")],
                   foreground=[("selected", TEXT)])
        estilo.configure("Vertical.TScrollbar", background="#cbd5e1",
                         troughcolor=CARD, borderwidth=0, arrowcolor=MUTED)

    def _crear_encabezado(self):
        header = tk.Frame(self.root, bg=DARK, height=72)
        header.pack(fill=tk.X, side=tk.TOP)
        header.pack_propagate(False)

        izquierda = tk.Frame(header, bg=DARK)
        izquierda.pack(side=tk.LEFT, padx=24, pady=12)
        tk.Label(izquierda, text="🛒", font=(FONT, 24), bg=DARK,
                 fg="white").pack(side=tk.LEFT, padx=(0, 12))
        titulos = tk.Frame(izquierda, bg=DARK)
        titulos.pack(side=tk.LEFT)
        tk.Label(titulos, text=APP_NAME, font=(FONT, 18, "bold"),
                 bg=DARK, fg="white").pack(anchor="w")
        tk.Label(titulos, text=APP_SUBTITLE, font=(FONT, 9),
                 bg=DARK, fg="#94a3b8").pack(anchor="w")

        derecha = tk.Frame(header, bg=DARK)
        derecha.pack(side=tk.RIGHT, padx=24, pady=12)
        self.lbl_reloj = tk.Label(derecha, text="", font=(FONT, 10, "bold"),
                                  bg=DARK, fg="#cbd5e1")
        self.lbl_reloj.pack(anchor="e")
        self.btn_admin = tk.Button(
            derecha, text="🔒 Modo Cajero (Desbloquear)", font=(FONT, 8, "bold"),
            bg="#1e293b", fg="#fbbf24", activebackground="#334155",
            activeforeground="#fbbf24", bd=0, padx=8, pady=2, cursor="hand2",
            command=self.alternar_admin)
        self.btn_admin.pack(anchor="e", pady=(4, 0))

    def _crear_barra_estado(self):
        barra = tk.Frame(self.root, bg="#e2e8f0", height=30)
        barra.pack(fill=tk.X, side=tk.BOTTOM)
        barra.pack_propagate(False)
        self.var_status = tk.StringVar(value="Listo. Escaneá un producto o escribí 'promo' para comenzar.")
        self.lbl_status = tk.Label(barra, textvariable=self.var_status, bg="#e2e8f0",
                                   fg=TEXT, font=(FONT, 9), anchor="w")
        self.lbl_status.pack(side=tk.LEFT, padx=16)
        tk.Label(barra, text="F1 Ayuda   ·   F2 Caja   ·   F3 Productos   ·   F4 Promos   ·   F5 Cobrar   ·   F6 Envases",
                 bg="#e2e8f0", fg=MUTED, font=(FONT, 8)).pack(side=tk.RIGHT, padx=16)

    def set_status(self, texto, tipo="info"):
        colores = {"info": TEXT, "ok": SUCCESS_DARK, "error": DANGER, "warn": WARNING}
        self.var_status.set(texto)
        self.lbl_status.config(fg=colores.get(tipo, TEXT))

    def _crear_menu(self):
        menubar = tk.Menu(self.root)
        archivo = tk.Menu(menubar, tearoff=0)
        archivo.add_command(label="Crear copia de seguridad", command=self.backup_manual)
        archivo.add_command(label="Configurar copias de seguridad y otro disco...",
                            command=self.configurar_backups)
        archivo.add_command(label="Restaurar copia de seguridad...",
                            command=self.restaurar_backup)
        archivo.add_command(label="Abrir carpeta de copias", command=self.abrir_backups)
        archivo.add_separator()
        archivo.add_command(label="Cambiar contraseña de administrador...",
                            command=self.cambiar_pin_admin)
        archivo.add_separator()
        archivo.add_command(label="Salir", command=self.al_cerrar)
        menubar.add_cascade(label="Archivo", menu=archivo)

        herramientas = tk.Menu(menubar, tearoff=0)
        herramientas.add_command(label="Exportar ventas a CSV", command=self.exportar_ventas_csv)
        herramientas.add_command(label="Exportar inventario a CSV", command=self.exportar_inventario_csv)
        herramientas.add_command(label="Importar inventario desde Excel/CSV",
                                 command=self.importar_inventario)
        herramientas.add_separator()
        herramientas.add_command(label="Registro de auditoría...",
                                 command=self.ver_auditoria)
        herramientas.add_command(label="Reiniciar historial de ventas",
                                 command=self.reiniciar_historial)
        herramientas.add_separator()
        herramientas.add_command(label="Buscar actualizaciones...",
                                 command=self.buscar_actualizaciones)
        herramientas.add_command(label="Configurar actualizaciones...",
                                 command=self.configurar_actualizaciones)
        menubar.add_cascade(label="Herramientas", menu=herramientas)

        ayuda = tk.Menu(menubar, tearoff=0)
        ayuda.add_command(label="Atajos de teclado", command=self.mostrar_ayuda)
        ayuda.add_command(label="Acerca de", command=self.mostrar_acerca)
        menubar.add_cascade(label="Ayuda", menu=ayuda)
        self.root.config(menu=menubar)

    # ------------------------------------------------------------------
    # Base de datos
    # ------------------------------------------------------------------
    def _conectar_db(self):
        self.conn = sqlite3.connect(DB_FILE, timeout=15)
        self.conn.row_factory = sqlite3.Row
        self.c = self.conn.cursor()
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")

    def iniciar_db(self):
        self.c.execute("""CREATE TABLE IF NOT EXISTS productos (
            codigo_barras TEXT PRIMARY KEY,
            nombre TEXT NOT NULL,
            precio REAL NOT NULL DEFAULT 0,
            stock INTEGER NOT NULL DEFAULT 0,
            costo REAL NOT NULL DEFAULT 0,
            categoria TEXT NOT NULL DEFAULT 'General',
            stock_minimo INTEGER NOT NULL DEFAULT 5,
            activo INTEGER NOT NULL DEFAULT 1,
            vender_hasta TEXT)""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS promos (
            codigo_promo TEXT PRIMARY KEY,
            nombre TEXT NOT NULL,
            precio REAL NOT NULL DEFAULT 0,
            activo INTEGER NOT NULL DEFAULT 1)""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS promo_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            codigo_promo TEXT NOT NULL,
            codigo_producto TEXT NOT NULL,
            cantidad INTEGER NOT NULL DEFAULT 1)""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS ventas (
            id_venta INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha TEXT NOT NULL,
            total REAL NOT NULL DEFAULT 0,
            metodo_pago TEXT NOT NULL DEFAULT 'Efectivo',
            pago_con REAL NOT NULL DEFAULT 0,
            vuelto REAL NOT NULL DEFAULT 0)""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS detalle_ventas (
            id_detalle INTEGER PRIMARY KEY AUTOINCREMENT,
            id_venta INTEGER NOT NULL,
            codigo_producto TEXT,
            cantidad INTEGER NOT NULL DEFAULT 1,
            precio_unitario REAL NOT NULL DEFAULT 0,
            subtotal REAL NOT NULL DEFAULT 0)""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS configuracion (
            clave TEXT PRIMARY KEY,
            valor TEXT)""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS auditoria (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha TEXT NOT NULL,
            accion TEXT NOT NULL,
            entidad TEXT NOT NULL DEFAULT '',
            detalle TEXT NOT NULL DEFAULT '')""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS envases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre TEXT NOT NULL,
            telefono TEXT NOT NULL DEFAULT '',
            tipo_envase TEXT NOT NULL,
            cantidad INTEGER NOT NULL DEFAULT 1,
            senia REAL NOT NULL DEFAULT 0,
            fecha_alta TEXT NOT NULL,
            estado TEXT NOT NULL DEFAULT 'pendiente',
            fecha_devolucion TEXT,
            nota TEXT NOT NULL DEFAULT '')""")
        self._migrar_db()
        self.c.execute("CREATE INDEX IF NOT EXISTS idx_ventas_fecha ON ventas(fecha)")
        self.c.execute("CREATE INDEX IF NOT EXISTS idx_detalle_venta ON detalle_ventas(id_venta)")
        self.c.execute("CREATE INDEX IF NOT EXISTS idx_detalle_codigo ON detalle_ventas(codigo_producto)")
        self.c.execute("CREATE INDEX IF NOT EXISTS idx_promo_items_promo ON promo_items(codigo_promo)")
        self.c.execute("CREATE INDEX IF NOT EXISTS idx_auditoria_fecha ON auditoria(fecha)")
        self.conn.commit()

    def _columnas(self, tabla):
        return {fila["name"] for fila in self.c.execute(f"PRAGMA table_info({tabla})")}

    def _migrar_db(self):
        columnas = self._columnas("productos")
        for nombre, definicion in (
            ("costo", "REAL DEFAULT 0"),
            ("categoria", "TEXT DEFAULT 'General'"),
            ("stock_minimo", "INTEGER DEFAULT 5"),
            ("activo", "INTEGER DEFAULT 1"),
            ("vender_hasta", "TEXT"),
        ):
            if nombre not in columnas:
                self.c.execute(f"ALTER TABLE productos ADD COLUMN {nombre} {definicion}")

        columnas = self._columnas("ventas")
        for nombre, definicion in (
            ("metodo_pago", "TEXT DEFAULT 'Efectivo'"),
            ("pago_con", "REAL DEFAULT 0"),
            ("vuelto", "REAL DEFAULT 0"),
        ):
            if nombre not in columnas:
                self.c.execute(f"ALTER TABLE ventas ADD COLUMN {nombre} {definicion}")

        columnas = self._columnas("detalle_ventas")
        for nombre, definicion in (
            ("precio_unitario", "REAL DEFAULT 0"),
            ("subtotal", "REAL DEFAULT 0"),
            ("costo_unitario", "REAL"),
            ("descripcion_item", "TEXT"),
        ):
            if nombre not in columnas:
                self.c.execute(f"ALTER TABLE detalle_ventas ADD COLUMN {nombre} {definicion}")

        self.c.execute("""UPDATE detalle_ventas
            SET precio_unitario = COALESCE(
                (SELECT precio FROM productos p
                 WHERE p.codigo_barras = detalle_ventas.codigo_producto), 0)
            WHERE precio_unitario IS NULL OR precio_unitario = 0""")
        self.c.execute("""UPDATE detalle_ventas
            SET subtotal = ROUND(cantidad * precio_unitario, 2)
            WHERE subtotal IS NULL OR subtotal = 0""")
        self.c.execute("""UPDATE ventas
            SET pago_con = CASE WHEN pago_con IS NULL OR pago_con = 0 THEN total ELSE pago_con END,
                metodo_pago = COALESCE(metodo_pago, 'Efectivo'),
                vuelto = COALESCE(vuelto, 0)""")
        self.c.execute("UPDATE productos SET categoria = 'General' WHERE categoria IS NULL OR categoria = ''")
        self.c.execute("UPDATE productos SET activo = 1 WHERE activo IS NULL")
        self.c.execute("UPDATE productos SET stock_minimo = 5 WHERE stock_minimo IS NULL")
        self._completar_detalles_antiguos()
        self.conn.commit()

    def _completar_detalles_antiguos(self):
        ventas = self.c.execute("SELECT id_venta, total FROM ventas WHERE total > 0").fetchall()
        for venta in ventas:
            detalles = self.c.execute("""SELECT id_detalle, cantidad, subtotal
                FROM detalle_ventas WHERE id_venta = ?""", (venta["id_venta"],)).fetchall()
            if not detalles:
                continue
            if sum(float(d["subtotal"] or 0) for d in detalles) > 0:
                continue
            total_unidades = sum(int(d["cantidad"] or 0) for d in detalles)
            if total_unidades <= 0:
                continue
            restante = round(float(venta["total"]), 2)
            for i, detalle in enumerate(detalles):
                cantidad = int(detalle["cantidad"] or 0) or 1
                if i == len(detalles) - 1:
                    subtotal = restante
                else:
                    subtotal = round(float(venta["total"]) * cantidad / total_unidades, 2)
                    restante = round(restante - subtotal, 2)
                precio = round(subtotal / cantidad, 2)
                self.c.execute("""UPDATE detalle_ventas
                    SET precio_unitario = ?, subtotal = ? WHERE id_detalle = ?""",
                    (precio, subtotal, detalle["id_detalle"]))

    def _get_config(self, clave, default=None):
        return db_get_config(self.c, clave, default)

    def _set_config(self, clave, valor):
        db_set_config(self.conn, self.c, clave, valor)

    def _marcar_db_modificada(self):
        self._db_modificada = True

    def registrar_auditoria(self, accion, entidad="", detalle="", commit=True):
        try:
            fecha = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.c.execute(
                "INSERT INTO auditoria (fecha, accion, entidad, detalle) VALUES (?, ?, ?, ?)",
                (fecha, str(accion), str(entidad or ""), str(detalle or "")),
            )
            if commit:
                self.conn.commit()
        except Exception:
            LOGGER.exception("No se pudo registrar auditoría (%s)", accion)

    def ver_auditoria(self):
        if not self.verificar_admin():
            return
        dialogo = DialogoAuditoria(self.root, self)
        self.root.wait_window(dialogo)

    def _obtener_config_backups(self):
        def _int_cfg(clave, default):
            try:
                return int(self._get_config(clave, default))
            except (TypeError, ValueError):
                return default

        return {
            "backup_secundario_dir": (self._get_config("backup_secundario_dir", "") or "").strip(),
            "backup_auto_habilitado": self._get_config("backup_auto_habilitado", "1"),
            "backup_retencion_diarios": max(1, _int_cfg("backup_retencion_diarios", DEFAULT_RETENCION_DIARIOS)),
            "backup_retencion_eventos": max(1, _int_cfg("backup_retencion_eventos", DEFAULT_RETENCION_EVENTOS)),
            "admin_auto_lock_min": max(0, _int_cfg("admin_auto_lock_min", DEFAULT_AUTO_LOCK_MIN)),
            "auditoria_retencion_dias": max(0, _int_cfg("auditoria_retencion_dias", DEFAULT_RETENCION_AUDITORIA_DIAS)),
        }

    def _limpiar_auditoria_antigua(self):
        dias = self._obtener_config_backups()["auditoria_retencion_dias"]
        if dias <= 0:
            return 0
        try:
            with self.conn:
                cur = self.c.execute(
                    "DELETE FROM auditoria WHERE date(fecha) < date('now', 'localtime', ?)",
                    (f"-{dias} day",),
                )
                eliminados = int(cur.rowcount or 0)
            if eliminados > 0:
                self.registrar_auditoria(
                    "LIMPIAR_AUDITORIA",
                    f"Auto-limpieza (> {dias} días)",
                    f"Eliminados {plural(eliminados, 'registro antiguo', 'registros antiguos')}",
                )
                self._marcar_db_modificada()
            return eliminados
        except Exception:
            LOGGER.exception("Error en auto-limpieza de auditoría")
            return 0

    def _respaldo_inicial(self):
        self._limpiar_auditoria_antigua()
        cfg = self._obtener_config_backups()
        if cfg["backup_auto_habilitado"] == "1":
            self.crear_backup("diario", sobreescribir_diario=False, silencioso=True)
        if not cfg["backup_secundario_dir"]:
            self.set_status(
                "⚠️ Falta configurar respaldo en otro disco (Archivo → Configurar copias de seguridad).",
                "warn",
            )
        elif self._ultimo_error_backup:
            self.set_status(
                f"⚠️ No se pudo copiar el respaldo al otro disco: {self._ultimo_error_backup}",
                "warn",
            )

    def crear_backup(self, etiqueta="manual", sobreescribir_diario=False, silencioso=False):
        try:
            cfg = self._obtener_config_backups()
            resultado = ejecutar_respaldo_completo(
                self.conn,
                BACKUP_DIR,
                secundario_dir=cfg["backup_secundario_dir"],
                etiqueta=etiqueta,
                sobreescribir_diario=sobreescribir_diario,
                retencion_diarios=cfg["backup_retencion_diarios"],
                retencion_eventos=cfg["backup_retencion_eventos"],
            )
            self._ultimo_backup_auto_ts = time.monotonic()
            self._fecha_ultimo_backup = date.today()
            if etiqueta == "diario" and sobreescribir_diario:
                self._db_modificada = False
            self._ultimo_error_backup = resultado["error_secundario"]
            if resultado["secundario"]:
                self._set_config("ultimo_backup_secundario", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            if resultado["error_secundario"] and not silencioso:
                self.set_status(
                    f"Copia local OK, pero falló copia en otro disco: {resultado['error_secundario']}",
                    "warn",
                )
            return resultado
        except Exception as error:
            LOGGER.exception("No se pudo crear la copia de seguridad (%s)", etiqueta)
            self.set_status(f"No se pudo crear la copia de seguridad: {error}", "error")
            return None

    def _programar_chequeo_backup(self):
        self._backup_timer_id = self.root.after(AUTO_BACKUP_CHECK_MS, self._chequear_backup_periodico)

    def _chequear_backup_periodico(self):
        try:
            cfg = self._obtener_config_backups()
            if cfg["backup_auto_habilitado"] == "1":
                cambio_dia = date.today() != self._fecha_ultimo_backup
                paso_tiempo = (time.monotonic() - self._ultimo_backup_auto_ts) >= AUTO_BACKUP_REFRESH_SEC
                if cambio_dia or (self._db_modificada and paso_tiempo):
                    res = self.crear_backup("diario", sobreescribir_diario=True, silencioso=True)
                    if res and res.get("error_secundario"):
                        self.set_status(
                            f"⚠️ Error al respaldar en otro disco: {res['error_secundario']}",
                            "warn",
                        )
        finally:
            self._programar_chequeo_backup()

    def backup_manual(self):
        resultado = self.crear_backup("manual")
        if not resultado:
            return
        local = resultado["local"]
        sec = resultado["secundario"]
        err_sec = resultado["error_secundario"]
        if sec:
            messagebox.showinfo(
                "Copia de seguridad",
                f"Copia verificada guardada en:\n\nLocal:\n{local}\n\nOtro disco:\n{sec}",
                parent=self.root,
            )
            self.set_status(f"Copia guardada en local y otro disco: {local.name}", "ok")
        elif err_sec:
            messagebox.showwarning(
                "Copia parcial",
                f"Se guardó la copia local en:\n{local}\n\n"
                f"Pero NO se pudo copiar al otro disco:\n{err_sec}",
                parent=self.root,
            )
        else:
            messagebox.showinfo(
                "Copia de seguridad",
                f"Se guardó una copia verificada en:\n{local}\n\n"
                "Tip: configurá un respaldo en otro disco desde Archivo → Configurar copias de seguridad.",
                parent=self.root,
            )
            self.set_status(f"Copia de seguridad creada: {local.name}", "ok")

    def configurar_backups(self):
        if not self.verificar_admin():
            return
        cfg = self._obtener_config_backups()
        dialogo = DialogoConfigBackups(self.root, cfg)
        self.root.wait_window(dialogo)
        if not dialogo.resultado:
            return
        for clave, valor in dialogo.resultado.items():
            self._set_config(clave, valor)
        self.registrar_auditoria(
            "CONFIG_BACKUPS",
            "Copias y seguridad",
            f"Externo: {dialogo.resultado.get('backup_secundario_dir') or '(ninguno)'} | "
            f"Auto: {dialogo.resultado.get('backup_auto_habilitado')} | "
            f"Retención D/E: {dialogo.resultado.get('backup_retencion_diarios')}/"
            f"{dialogo.resultado.get('backup_retencion_eventos')} | "
            f"Auto-bloqueo: {dialogo.resultado.get('admin_auto_lock_min')} min | "
            f"Auditoría: {dialogo.resultado.get('auditoria_retencion_dias')} días",
        )
        self._limpiar_auditoria_antigua()
        if dialogo.resultado.get("backup_auto_habilitado") == "1":
            res = self.crear_backup("diario", sobreescribir_diario=True, silencioso=True)
            if res and res.get("error_secundario"):
                messagebox.showwarning(
                    "Respaldo externo",
                    f"Configuración guardada, pero falló la copia al otro disco:\n{res['error_secundario']}",
                    parent=self.root,
                )
                return
        self.set_status("Configuración de copias de seguridad y seguridad actualizada.", "ok")
        messagebox.showinfo("Configuración guardada",
                            "La configuración de copias de seguridad se guardó correctamente.",
                            parent=self.root)

    def restaurar_backup(self):
        if not self.verificar_admin(forzar=True):
            return
        if self.carrito:
            if not messagebox.askyesno(
                "Venta en curso",
                "Hay productos en el carrito sin cobrar.\n¿Querés continuar igualmente con la restauración?",
                parent=self.root,
            ):
                return
        cfg = self._obtener_config_backups()
        dialogo = DialogoRestaurarBackup(self.root, cfg["backup_secundario_dir"])
        self.root.wait_window(dialogo)
        if not dialogo.resultado:
            return
        self._aplicar_restauracion(dialogo.resultado)

    def _aplicar_restauracion(self, ruta_backup):
        ruta_backup = Path(ruta_backup)
        ok, detalle = verificar_integridad_sqlite(ruta_backup)
        if not ok:
            messagebox.showerror("Error", f"La copia seleccionada no es válida:\n{detalle}",
                                 parent=self.root)
            return

        # Respaldo previo de seguridad del estado actual
        self.crear_backup("antes_restaurar", silencioso=True)

        tmp_destino = BASE_DIR / f".tmp_restore_{os.getpid()}.db"
        try:
            shutil.copy2(ruta_backup, tmp_destino)
            ok_tmp, det_tmp = verificar_integridad_sqlite(tmp_destino)
            if not ok_tmp:
                raise RuntimeError(f"Error al copiar archivo temporal: {det_tmp}")

            try:
                self.conn.commit()
            except Exception:
                pass
            self.conn.close()

            for sufijo in ("-wal", "-shm"):
                Path(f"{DB_FILE}{sufijo}").unlink(missing_ok=True)

            os.replace(tmp_destino, DB_FILE)
        except Exception as error:
            tmp_destino.unlink(missing_ok=True)
            LOGGER.exception("Error restaurando backup %s", ruta_backup)
            try:
                self._conectar_db()
                self.iniciar_db()
            except Exception:
                pass
            messagebox.showerror("Error al restaurar",
                                 f"No se pudo restaurar la base de datos:\n{error}",
                                 parent=self.root)
            return

        self._conectar_db()
        self.iniciar_db()
        self.registrar_auditoria(
            "RESTAURAR_BACKUP",
            ruta_backup.name,
            f"Base de datos restaurada desde {ruta_backup}",
        )
        self.carrito = []
        self.ultima_venta_id = None
        self._db_modificada = False
        self.btn_ver_ticket.config(state="disabled")
        self.lbl_ultima_venta.config(text="Sin ventas en esta sesión.")
        self.refrescar_todo()
        self.filtrar_ventas(self.periodo_actual, *self.rango_actual) \
            if self.rango_actual else self.filtrar_ventas(self.periodo_actual)
        self.set_status(f"Base de datos restaurada desde {ruta_backup.name}.", "ok")
        messagebox.showinfo(
            "Restauración completada",
            f"La base de datos fue restaurada correctamente desde:\n{ruta_backup.name}",
            parent=self.root,
        )

    def abrir_backups(self):
        if not self.verificar_admin():
            return
        try:
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(str(BACKUP_DIR))
            sec = self._obtener_config_backups()["backup_secundario_dir"]
            if sec and Path(sec).is_dir() and Path(sec).resolve() != BACKUP_DIR.resolve():
                os.startfile(str(sec))
        except Exception as error:
            messagebox.showerror("Error", f"No se pudo abrir la carpeta:\n{error}",
                                 parent=self.root)

    # ------------------------------------------------------------------
    # Helpers de Promos
    # ------------------------------------------------------------------
    def _obtener_info_promo(self, codigo_promo):
        """Devuelve dict completo de la promo con sus componentes, stock disponible y vencimientos."""
        promo = self.c.execute(
            "SELECT * FROM promos WHERE codigo_promo = ?",
            (codigo_promo,)
        ).fetchone()
        if not promo:
            return None

        componentes = self.c.execute(
            """SELECT pi.codigo_producto, pi.cantidad,
                      p.nombre, p.precio, p.costo, p.stock, p.activo, p.vender_hasta
               FROM promo_items pi
               LEFT JOIN productos p ON p.codigo_barras = pi.codigo_producto
               WHERE pi.codigo_promo = ?
               ORDER BY pi.id""",
            (codigo_promo,)
        ).fetchall()

        disponible = 0
        tiene_vencido = False
        tiene_por_vencer = False
        incompleta = False
        costo_total = 0.0
        precio_individual_total = 0.0
        partes_texto = []

        if componentes:
            cantidades_posibles = []
            for comp in componentes:
                req = int(comp["cantidad"] or 1)
                nombre_comp = comp["nombre"] or comp["codigo_producto"]
                partes_texto.append(f"{req}x {nombre_comp}")

                if comp["nombre"] is None or not int(comp["activo"] or 0):
                    incompleta = True
                    cantidades_posibles.append(0)
                    continue

                stock_comp = int(comp["stock"] or 0)
                cantidades_posibles.append(stock_comp // req if req > 0 else 0)
                costo_total += float(comp["costo"] or 0) * req
                precio_individual_total += float(comp["precio"] or 0) * req

                est_v, _ = estado_vencimiento(comp["vender_hasta"])
                if est_v == "vencido":
                    tiene_vencido = True
                elif est_v == "por_vencer":
                    tiene_por_vencer = True

            disponible = min(cantidades_posibles) if cantidades_posibles else 0

        if incompleta:
            estado_v = "vencido"
            vence_txt = "Producto inactivo"
        elif tiene_vencido:
            estado_v = "vencido"
            vence_txt = "VENCIDO en combo"
        elif tiene_por_vencer:
            estado_v = "por_vencer"
            vence_txt = "⚠️ Próx. a vencer"
        else:
            estado_v = None
            vence_txt = " + ".join(partes_texto) if partes_texto else "Sin productos"

        return {
            "codigo": promo["codigo_promo"],
            "nombre": promo["nombre"],
            "precio": float(promo["precio"] or 0),
            "activo": int(promo["activo"] or 0),
            "stock": disponible,
            "costo_total": round(costo_total, 2),
            "precio_individual": round(precio_individual_total, 2),
            "componentes": [dict(c) for c in componentes],
            "detalle": " + ".join(partes_texto),
            "estado_v": estado_v,
            "vence_txt": vence_txt,
            "incompleta": incompleta,
            "es_promo": True,
        }

    # ------------------------------------------------------------------
    # Pestanas y atajos
    # ------------------------------------------------------------------
    def _crear_pestanas(self):
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True)
        self.frame_inicio = tk.Frame(self.notebook, bg=BG)
        self.frame_caja = tk.Frame(self.notebook, bg=BG)
        self.frame_productos = tk.Frame(self.notebook, bg=BG)
        self.frame_promos = tk.Frame(self.notebook, bg=BG)
        self.frame_conta = tk.Frame(self.notebook, bg=BG)
        self.frame_envases = tk.Frame(self.notebook, bg=BG)
        self.notebook.add(self.frame_inicio, text="  🏠  Inicio  ")
        self.notebook.add(self.frame_caja, text="  🛒  Caja  ")
        self.notebook.add(self.frame_productos, text="  📦  Productos  ")
        self.notebook.add(self.frame_promos, text="  🎁  Promos  ")
        self.notebook.add(self.frame_conta, text="  📊  Contabilidad  ")
        self.notebook.add(self.frame_envases, text="  🍾  Envases  ")
        self.setup_inicio()
        self.setup_caja()
        self.setup_productos()
        self.setup_promos()
        self.setup_conta()
        self.setup_envases()
        self.notebook.bind("<<NotebookTabChanged>>", self.al_cambiar_pestana)

    def _atajos(self):
        self.root.bind("<F1>", lambda e: self.mostrar_ayuda())
        self.root.bind("<F2>", lambda e: self.ir_a_caja())
        self.root.bind("<F3>", lambda e: self.ir_a_productos())
        self.root.bind("<F4>", lambda e: self.ir_a_promos())
        self.root.bind("<F5>", lambda e: self.finalizar_venta())
        self.root.bind("<F6>", lambda e: self.ir_a_envases())
        self.root.bind("<Control-s>", lambda e: self.guardar_producto()
                       if self.notebook.index(self.notebook.select()) == 2 else None)

    def _validar_pin_ingresado(self, clave):
        pin_hash = self._get_config("admin_pin_hash")
        return verificar_hash_pin(clave, pin_hash)

    def _registrar_actividad(self, event=None):
        if self.admin_desbloqueado:
            self._ultima_actividad_admin = time.monotonic()

    def verificar_admin(self, forzar=False):
        pin_hash = self._get_config("admin_pin_hash")
        if not pin_hash:
            dialogo = DialogoPinAdmin(self.root, modo="crear")
            self.root.wait_window(dialogo)
            if not dialogo.resultado:
                return False
            self._set_config("admin_pin_hash", generar_hash_pin(dialogo.resultado))
            self._marcar_db_modificada()
            self.registrar_auditoria("CREAR_PIN", "Administrador", "Contraseña inicial configurada")
            self.admin_desbloqueado = True
            self._ultima_actividad_admin = time.monotonic()
            self.btn_admin.config(text="🔓 Modo Admin (Bloquear)", fg="#4ade80")
            self.refrescar_inicio()
            self.set_status("Contraseña de administrador creada. Modo administrador activado.", "ok")
            return True

        if self.admin_desbloqueado and not forzar:
            self._ultima_actividad_admin = time.monotonic()
            return True

        dialogo = DialogoPinAdmin(
            self.root,
            modo="verificar",
            validador=self._validar_pin_ingresado,
        )
        self.root.wait_window(dialogo)
        if not dialogo.resultado:
            return False

        self.admin_desbloqueado = True
        self._ultima_actividad_admin = time.monotonic()
        self.btn_admin.config(text="🔓 Modo Admin (Bloquear)", fg="#4ade80")
        self.registrar_auditoria(
            "ADMIN_DESBLOQUEADO",
            "Administrador",
            "Reautenticación confirmada" if forzar else "Acceso a modo administrador",
        )
        self.refrescar_inicio()
        self.set_status("Modo administrador activado.", "ok")
        return True

    def _bloquear_admin(self, automatico=False):
        estaba_desbloqueado = self.admin_desbloqueado
        self.admin_desbloqueado = False
        self.btn_admin.config(text="🔒 Modo Cajero (Desbloquear)", fg="#fbbf24")
        try:
            if self.notebook.index(self.notebook.select()) in (2, 3, 4):
                self.notebook.select(1)
        except tk.TclError:
            pass
        if estaba_desbloqueado:
            self.registrar_auditoria(
                "ADMIN_BLOQUEADO",
                "Administrador",
                "Bloqueo automático por inactividad" if automatico else "Bloqueo manual",
            )
        self.refrescar_inicio()
        if automatico:
            self.set_status("Modo administrador bloqueado automáticamente por inactividad.", "warn")
        else:
            self.set_status("Modo cajero activado. Secciones administrativas bloqueadas.", "info")

    def alternar_admin(self):
        if self.admin_desbloqueado:
            self._bloquear_admin(automatico=False)
        else:
            self.verificar_admin()

    def cambiar_pin_admin(self):
        pin_hash = self._get_config("admin_pin_hash")
        if not pin_hash:
            self.verificar_admin()
            return
        dialogo = DialogoPinAdmin(
            self.root,
            modo="cambiar",
            validador=self._validar_pin_ingresado,
        )
        self.root.wait_window(dialogo)
        if not dialogo.resultado:
            return
        self._set_config("admin_pin_hash", generar_hash_pin(dialogo.resultado))
        self._marcar_db_modificada()
        self.registrar_auditoria("CAMBIAR_PIN", "Administrador", "Contraseña de administrador actualizada")
        self.set_status("Contraseña de administrador actualizada.", "ok")
        messagebox.showinfo("Contraseña actualizada",
                            "La contraseña de administrador se cambió correctamente.",
                            parent=self.root)

    def al_cambiar_pestana(self, event=None):
        self.ocultar_sugerencias_caja()
        try:
            indice = self.notebook.index(self.notebook.select())
        except tk.TclError:
            return
        if indice in (2, 3, 4) and not self.verificar_admin():
            self.notebook.select(1)
            return
        if indice == 0:
            self.refrescar_inicio()
        elif indice == 1:
            self.root.after(60, self.entry_scan.focus_set)
        elif indice == 2:
            self.refrescar_productos()
            self.root.after(60, self.entry_codigo.focus_set)
        elif indice == 3:
            self.refrescar_promos()
            self.root.after(60, self.entry_promo_nombre.focus_set)
        elif indice == 4:
            self.filtrar_ventas(self.periodo_actual, *self.rango_actual) \
                if self.rango_actual else self.filtrar_ventas(self.periodo_actual)
        elif indice == 5:
            self.refrescar_envases()
            self.root.after(60, self.entry_env_nombre.focus_set)

    def ir_a_caja(self):
        self.notebook.select(1)
        self.root.after(60, self.entry_scan.focus_set)

    def ir_a_productos(self):
        if not self.verificar_admin():
            return
        self.notebook.select(2)
        self.root.after(60, self.entry_busqueda.focus_set)

    def ir_a_promos(self):
        if not self.verificar_admin():
            return
        self.notebook.select(3)
        self.root.after(60, self.entry_promo_nombre.focus_set)

    def ir_a_conta(self):
        if not self.verificar_admin():
            return
        self.notebook.select(4)

    def ir_a_envases(self):
        self.notebook.select(5)
        self.root.after(60, self.entry_env_nombre.focus_set)

    def actualizar_reloj(self):
        self.lbl_reloj.config(text=datetime.now().strftime("%d/%m/%Y  %H:%M:%S"))
        if self.admin_desbloqueado and self.root.grab_current() is None:
            auto_min = self._obtener_config_backups()["admin_auto_lock_min"]
            if auto_min > 0 and (time.monotonic() - self._ultima_actividad_admin) >= (auto_min * 60):
                self._bloquear_admin(automatico=True)
        self._reloj_id = self.root.after(1000, self.actualizar_reloj)

    def al_cerrar(self):
        if getattr(self, "_cerrando", False):
            return
        if self.carrito:
            if not messagebox.askyesno("Salir", "Hay una venta en curso sin cobrar.\n\n¿Salir igual?",
                                       parent=self.root):
                return
        self._cerrando = True
        if self._actualizacion_pendiente:
            self.crear_backup("antes_actualizar", silencioso=True)
            info = self._actualizacion_pendiente[0]
            self.registrar_auditoria(
                "ACTUALIZAR_APP", "Sistema",
                f"Instalando versión {info.get('version')}",
            )
        cfg = self._obtener_config_backups()
        if cfg["backup_auto_habilitado"] == "1":
            nombre_hoy = f"sistema_negocio_{date.today():%Y-%m-%d}.db"
            falta_local = not (BACKUP_DIR / nombre_hoy).exists()
            sec = cfg["backup_secundario_dir"]
            falta_sec = bool(sec) and not (Path(sec) / nombre_hoy).exists()
            if self._db_modificada or falta_local or falta_sec:
                res = self.crear_backup("diario", sobreescribir_diario=True, silencioso=True)
                if res and res.get("error_secundario"):
                    messagebox.showwarning(
                        "Respaldo en otro disco",
                        "Se guardó la copia local al salir, pero NO se pudo copiar al otro disco:\n"
                        f"{res['error_secundario']}",
                        parent=self.root,
                    )
        try:
            self.conn.commit()
            self.conn.close()
        except Exception:
            pass
        for timer_attr in ("_reloj_id", "_backup_timer_id", "_update_timer_id",
                           "_ui_queue_id", "_limpieza_timer_id"):
            timer_id = getattr(self, timer_attr, None)
            if timer_id:
                try:
                    self.root.after_cancel(timer_id)
                except tk.TclError:
                    pass
        if self._actualizacion_pendiente:
            self._lanzar_actualizador()
        self.root.destroy()

    def refrescar_todo(self):
        self.refrescar_productos()
        self.refrescar_promos()
        self.refrescar_inicio()
        self.refrescar_envases()
        self.actualizar_carrito()

    # ------------------------------------------------------------------
    # Helpers de UI
    # ------------------------------------------------------------------
    def tarjeta(self, padre, borde=BORDER):
        return tk.Frame(padre, bg=CARD, highlightbackground=borde, highlightthickness=1, bd=0)

    def stat_card(self, padre, titulo, icono, color):
        card = self.tarjeta(padre)
        arriba = tk.Frame(card, bg=CARD)
        arriba.pack(fill=tk.X, padx=14, pady=(12, 0))
        tk.Label(arriba, text=icono, font=("Segoe UI Emoji", 13),
                 bg=CARD, fg=color).pack(side=tk.LEFT)
        tk.Label(arriba, text=titulo.upper(), font=(FONT, 8, "bold"), bg=CARD,
                 fg=MUTED).pack(side=tk.LEFT, padx=(6, 0))
        valor = tk.Label(card, text="—", font=(FONT, 18, "bold"), bg=CARD,
                         fg=color, anchor="w")
        valor.pack(fill=tk.X, padx=14, pady=(4, 0))
        sub = tk.Label(card, text="", font=(FONT, 8), bg=CARD, fg=MUTED, anchor="w")
        sub.pack(fill=tk.X, padx=14, pady=(0, 12))
        return card, valor, sub

    def crear_tree(self, padre, columnas, titulos, anchos, anchors=None,
                   height=10, stretch_col=None):
        anchors = anchors or {}
        contenedor = tk.Frame(padre, bg=CARD)
        tree = ttk.Treeview(contenedor, columns=columnas, show="headings",
                            height=height, selectmode="browse")
        for col, titulo, ancho in zip(columnas, titulos, anchos):
            tree.heading(col, text=titulo)
            tree.column(col, width=ancho, anchor=anchors.get(col, "w"),
                        stretch=(col == stretch_col if stretch_col else True))
        vsb = ttk.Scrollbar(contenedor, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        contenedor.rowconfigure(0, weight=1)
        contenedor.columnconfigure(0, weight=1)
        tree.tag_configure("par", background=STRIPE)
        tree.tag_configure("promo", background=PROMO_BG, foreground=PROMO_FG)
        tree.tag_configure("bajo", background=LOW_BG, foreground=LOW_FG)
        tree.tag_configure("agotado", background=OUT_BG, foreground=OUT_FG)
        tree.tag_configure("inactivo", background=INACTIVE_BG, foreground=INACTIVE_FG)
        tree.tag_configure("vacio", foreground=MUTED, font=(FONT, 9, "italic"))
        return contenedor, tree

    def mostrar_ayuda(self):
        texto = (
            "ATAJOS DE TECLADO\n\n"
            "F1  Ayuda\n"
            "F2  Ir a Caja y escanear\n"
            "F3  Ir a Productos\n"
            "F4  Ir a Promos\n"
            "F5  Cobrar la venta\n"
            "F6  Ir a Envases y señas\n"
            "Ctrl+S  Guardar producto\n"
            "Supr  Quitar ítem del carrito\n"
            "Esc  Cerrar listas o ventanas emergentes\n\n"
            "PROMOS Y CAJA\n"
            "• En Promos podés armar combos (ej: 1 Vodka + 2 Jugos) con precio especial.\n"
            "• En Caja, al escribir 'promo', aparecen todas las promos armadas.\n"
            "• Al cobrar una promo se descuenta automáticamente el stock de cada producto que incluye.\n\n"
            "ENVASES Y SEÑAS\n"
            "• Registrá cliente, teléfono, tipo y cantidad de envases y la seña que dejó.\n"
            "• Cuando vuelva, seleccioná el registro y tocá «Devolver seña» para cerrarlo.\n"
            "• La seña en poder se muestra arriba y no se cuenta como venta.\n\n"
            "ACTUALIZACIONES\n"
            "• Herramientas → Buscar actualizaciones consulta si hay una versión nueva.\n"
            "• La base de datos, los productos y las copias de seguridad no se tocan al actualizar."
        )
        messagebox.showinfo("Ayuda", texto, parent=self.root)

    def mostrar_acerca(self):
        messagebox.showinfo(
            "Acerca de",
            f"{APP_NAME} · {APP_SUBTITLE}\n\n"
            f"Versión: {APP_VERSION}\n"
            "Punto de venta, inventario, promos, envases y contabilidad.\n"
            "Hecho con Python y Tkinter.\n"
            "Para actualizar: Herramientas → Buscar actualizaciones...\n\n"
            f"Base de datos: {DB_FILE.name}\n"
            f"Carpeta: {BASE_DIR}",
            parent=self.root,
        )

    # ------------------------------------------------------------------
    # Actualizaciones
    # ------------------------------------------------------------------
    def _programar_en_ui(self, funcion):
        """Encola una acción para ejecutarla en el hilo principal de Tkinter."""
        self._ui_queue.put(funcion)

    def _limpiar_restos_seguro(self):
        self._limpieza_timer_id = None
        if (self._actualizacion_pendiente or self._descarga_en_curso
                or self._update_check_en_curso):
            return
        limpiar_restos_actualizacion(BASE_DIR)

    def _procesar_cola_ui(self):
        self._ui_queue_id = None
        try:
            while True:
                funcion = self._ui_queue.get_nowait()
                try:
                    funcion()
                except Exception:
                    LOGGER.exception("Error al procesar una acción de actualización")
        except queue.Empty:
            pass
        try:
            self._ui_queue_id = self.root.after(75, self._procesar_cola_ui)
        except tk.TclError:
            self._ui_queue_id = None

    def _chequeo_actualizacion_inicial(self):
        self._update_timer_id = None
        if not getattr(sys, "frozen", False):
            return
        if self._actualizacion_pendiente:
            return
        config = cargar_config_actualizacion()
        if not config["verificar_al_iniciar"] or not config["url_version"]:
            return
        if self.carrito or self.root.grab_current() is not None:
            self._update_timer_id = self.root.after(
                10 * 60 * 1000, self._chequeo_actualizacion_inicial
            )
            return
        self.buscar_actualizaciones(manual=False)

    def buscar_actualizaciones(self, manual=True):
        if self._update_check_en_curso:
            if manual:
                messagebox.showinfo("Actualizaciones",
                                    "Ya se está buscando una actualización.",
                                    parent=self.root)
            return
        config = cargar_config_actualizacion()
        url = config["url_version"]
        if not url:
            if manual:
                if messagebox.askyesno(
                    "Actualizaciones",
                    "Todavía no está configurada la dirección de actualizaciones.\n\n"
                    "¿Querés configurarla ahora?",
                    parent=self.root,
                ):
                    self.configurar_actualizaciones()
            return
        try:
            validar_url_actualizacion(url)
        except ValueError as error:
            if manual:
                messagebox.showerror("Actualizaciones", str(error), parent=self.root)
            return

        self._update_check_en_curso = True
        if manual:
            self.set_status("Buscando actualizaciones...", "info")
        hilo = threading.Thread(
            target=self._consultar_version_actualizacion,
            args=(url, config["timeout_segundos"], manual),
            daemon=True,
        )
        hilo.start()

    def _consultar_version_actualizacion(self, url, timeout, manual):
        try:
            info = obtener_info_actualizacion(url, timeout=timeout)
        except Exception as error:
            LOGGER.warning("No se pudo consultar actualizaciones: %s", error)
            self._programar_en_ui(
                lambda error=error: self._error_busqueda_actualizacion(error, manual)
            )
            return
        self._programar_en_ui(
            lambda: self._resultado_busqueda_actualizacion(info, manual)
        )

    def _error_busqueda_actualizacion(self, error, manual):
        self._update_check_en_curso = False
        if manual:
            self.set_status("No se pudo buscar actualizaciones.", "error")
            messagebox.showwarning(
                "No se pudo buscar actualizaciones",
                "No se pudo consultar la última versión.\n\n"
                f"{error}\n\n"
                "Revisá la conexión a internet y la dirección configurada en "
                "Herramientas → Configurar actualizaciones.",
                parent=self.root,
            )
        else:
            LOGGER.info("Chequeo automático de actualizaciones sin respuesta: %s", error)

    def _resultado_busqueda_actualizacion(self, info, manual):
        self._update_check_en_curso = False
        nueva = info["version"]
        if not version_es_mayor(nueva, APP_VERSION):
            self.set_status(f"Ya tenés la última versión ({APP_VERSION}).", "ok")
            if manual:
                messagebox.showinfo(
                    "Actualizaciones",
                    f"Ya tenés la última versión instalada ({APP_VERSION}).",
                    parent=self.root,
                )
            return
        omitida = (self._get_config("actualizacion_omitida", "") or "").strip()
        if not manual and omitida == nueva:
            return
        if not manual and (self.carrito or self.root.grab_current() is not None):
            self._update_timer_id = self.root.after(
                10 * 60 * 1000, self._chequeo_actualizacion_inicial
            )
            return
        self.set_status(f"Actualización disponible: versión {nueva}.", "info")
        self._preguntar_actualizacion(info, manual)

    def _preguntar_actualizacion(self, info, manual):
        notas = info.get("notas") or "Sin novedades."
        resumen = (
            f"Hay una versión nueva: {info['version']}\n"
            f"Versión instalada: {APP_VERSION}\n\n"
            f"{notas}\n\n"
        )
        if manual:
            if messagebox.askyesno(
                "Actualización disponible",
                resumen + "¿Querés descargarla ahora?",
                parent=self.root,
            ):
                self._iniciar_descarga_actualizacion(info)
            else:
                self.set_status("Actualización cancelada.", "info")
        else:
            respuesta = messagebox.askyesnocancel(
                "Actualización disponible",
                resumen
                + "Sí = actualizar ahora.\n"
                + "No = preguntar la próxima vez.\n"
                + "Cancelar = omitir esta versión.",
                parent=self.root,
            )
            if respuesta is None:
                self._set_config("actualizacion_omitida", info["version"])
                self.set_status(f"Actualización {info['version']} omitida.", "info")
            elif respuesta:
                self._iniciar_descarga_actualizacion(info)
            else:
                self.set_status("Actualización postergada.", "info")

    def configurar_actualizaciones(self):
        if not self.verificar_admin():
            return
        config = cargar_config_actualizacion()
        dialogo = DialogoConfigActualizacion(self.root, config)
        self.root.wait_window(dialogo)
        if not dialogo.resultado:
            return
        try:
            guardar_config_actualizacion(dialogo.resultado)
        except OSError as error:
            messagebox.showerror(
                "Actualizaciones",
                f"No se pudo guardar la configuración:\n{error}",
                parent=self.root,
            )
            return
        self._set_config("actualizacion_omitida", "")
        self.set_status("Configuración de actualizaciones guardada.", "ok")
        if dialogo.resultado["url_version"]:
            if messagebox.askyesno("Actualizaciones",
                                   "¿Buscar actualizaciones ahora?",
                                   parent=self.root):
                self.buscar_actualizaciones(manual=True)

    def _iniciar_descarga_actualizacion(self, info):
        if self._actualizacion_pendiente:
            messagebox.showinfo(
                "Actualización pendiente",
                "Ya hay una actualización descargada. Se va a instalar cuando "
                "cierres la aplicación.",
                parent=self.root,
            )
            return
        if not getattr(sys, "frozen", False):
            messagebox.showinfo(
                "Actualizaciones",
                "La actualización automática está pensada para la versión .exe.\n\n"
                "Estás ejecutando la aplicación desde el código fuente (negocio.py).",
                parent=self.root,
            )
            return
        if self.carrito:
            messagebox.showwarning(
                "Venta en curso",
                "Terminá o vaciá la venta actual antes de actualizar la aplicación.",
                parent=self.root,
            )
            return

        destino = Path(sys.executable).resolve()
        nuevo = destino.with_name(f"{destino.stem}_nuevo{destino.suffix}")
        try:
            if nuevo.exists():
                nuevo.unlink()
        except OSError as error:
            messagebox.showerror(
                "Actualizaciones",
                f"No se pudo preparar la descarga:\n{error}",
                parent=self.root,
            )
            return

        dialogo = DialogoDescargaActualizacion(self.root, info["version"])
        self._descarga_en_curso = True
        hilo = threading.Thread(
            target=self._descargar_actualizacion_hilo,
            args=(info, nuevo, dialogo),
            daemon=True,
        )
        hilo.start()

    def _descargar_actualizacion_hilo(self, info, nuevo, dialogo):
        def progreso(recibidos, total):
            self._programar_en_ui(
                lambda recibidos=recibidos, total=total: dialogo.progreso(recibidos, total)
            )

        try:
            descargar_actualizacion(
                info["url_descarga"],
                nuevo,
                info["sha256"],
                progreso=progreso,
                cancelado=dialogo.cancelado,
                timeout=30,
            )
        except ActualizacionCancelada:
            self._programar_en_ui(lambda: self._descarga_cancelada(dialogo, nuevo))
        except Exception as error:
            LOGGER.exception("Error al descargar la actualización")
            self._programar_en_ui(
                lambda error=error: self._descarga_error(dialogo, nuevo, error)
            )
        else:
            self._programar_en_ui(
                lambda: self._descarga_completada(info, nuevo, dialogo)
            )

    def _descarga_cancelada(self, dialogo, nuevo):
        self._descarga_en_curso = False
        dialogo.cerrar()
        try:
            if nuevo.exists():
                nuevo.unlink()
        except OSError:
            pass
        self.set_status("Actualización cancelada.", "info")

    def _descarga_error(self, dialogo, nuevo, error):
        self._descarga_en_curso = False
        dialogo.cerrar()
        try:
            if nuevo.exists():
                nuevo.unlink()
        except OSError:
            pass
        messagebox.showerror(
            "No se pudo descargar la actualización",
            "La actualización no se pudo descargar o verificar.\n\n"
            f"{error}\n\n"
            "La aplicación sigue funcionando normalmente.",
            parent=self.root,
        )

    def _descarga_completada(self, info, nuevo, dialogo):
        self._descarga_en_curso = False
        dialogo.cerrar()
        self.set_status(f"Versión {info['version']} descargada y verificada.", "ok")
        if self.carrito:
            self._actualizacion_pendiente = (info, nuevo)
            messagebox.showinfo(
                "Actualización lista",
                "Hay una venta en curso, así que la actualización se instalará "
                "cuando cierres la aplicación.",
                parent=self.root,
            )
            return
        if messagebox.askyesno(
            "Actualización lista",
            f"Se descargó la versión {info['version']} y se verificó el archivo.\n\n"
            "¿Cerrar la aplicación y reiniciar ahora para instalarla?",
            parent=self.root,
        ):
            self._aplicar_actualizacion(info, nuevo)
        else:
            self._actualizacion_pendiente = (info, nuevo)
            self.set_status(
                f"Actualización {info['version']} lista: se instalará al cerrar.", "ok"
            )
            messagebox.showinfo(
                "Actualización lista",
                "La actualización se instalará automáticamente cuando cierres "
                "la aplicación.",
                parent=self.root,
            )

    def _aplicar_actualizacion(self, info, nuevo):
        self._actualizacion_pendiente = (info, nuevo)
        self.al_cerrar()

    def _lanzar_actualizador(self):
        if self._actualizacion_lanzada or not self._actualizacion_pendiente:
            return
        info, nuevo = self._actualizacion_pendiente
        self._actualizacion_lanzada = True
        destino = Path(sys.executable).resolve()
        try:
            if not nuevo.exists():
                raise FileNotFoundError(f"No se encontró el archivo descargado:\n{nuevo}")
            _escribir_log_actualizacion(
                f"Programando actualización a la versión {info.get('version')}", BASE_DIR
            )
            subprocess.Popen(
                [str(nuevo), "--aplicar-actualizacion", str(os.getpid()), str(destino)],
                cwd=str(BASE_DIR),
                close_fds=True,
            )
        except Exception as error:
            LOGGER.exception("No se pudo iniciar el actualizador")
            self._actualizacion_lanzada = False
            try:
                if nuevo.exists():
                    nuevo.unlink()
            except OSError:
                pass
            messagebox.showerror(
                "Actualización",
                "No se pudo iniciar la instalación de la actualización:\n\n"
                f"{error}\n\n"
                "La aplicación se cerrará. Volvé a abrirla y probá de nuevo.",
                parent=self.root,
            )

    # ------------------------------------------------------------------
    # INICIO / DASHBOARD
    # ------------------------------------------------------------------
    def setup_inicio(self):
        cont = tk.Frame(self.frame_inicio, bg=BG)
        cont.pack(fill="both", expand=True, padx=20, pady=16)

        cabecera = tk.Frame(cont, bg=BG)
        cabecera.pack(fill=tk.X)
        izquierda = tk.Frame(cabecera, bg=BG)
        izquierda.pack(side=tk.LEFT)
        tk.Label(izquierda, text="Resumen del negocio", font=(FONT, 22, "bold"),
                 bg=BG, fg=TEXT).pack(anchor="w")
        self.lbl_fecha_hoy = tk.Label(izquierda, text="", font=(FONT, 10),
                                      bg=BG, fg=MUTED)
        self.lbl_fecha_hoy.pack(anchor="w", pady=(2, 0))

        acciones = tk.Frame(cabecera, bg=BG)
        acciones.pack(side=tk.RIGHT)
        ttk.Button(acciones, text="Ir a Caja", style="Accent.TButton",
                   command=self.ir_a_caja).pack(side=tk.LEFT, padx=4)
        ttk.Button(acciones, text="Envases", style="Ghost.TButton",
                   command=self.ir_a_envases).pack(side=tk.LEFT, padx=4)
        ttk.Button(acciones, text="Nuevo producto", style="Success.TButton",
                   command=self.ir_a_nuevo_producto).pack(side=tk.LEFT, padx=4)
        ttk.Button(acciones, text="Armar promo", style="Ghost.TButton",
                   command=self.ir_a_promos).pack(side=tk.LEFT, padx=4)
        ttk.Button(acciones, text="Contabilidad", style="Ghost.TButton",
                   command=self.ir_a_conta).pack(side=tk.LEFT, padx=4)

        tarjetas = tk.Frame(cont, bg=BG)
        tarjetas.pack(fill=tk.X, pady=(16, 12))
        for i in range(5):
            tarjetas.columnconfigure(i, weight=1, uniform="tarjeta")
        definiciones = (
            ("ventas", "Ventas de hoy", "💰", PRIMARY),
            ("unidades", "Ítems vendidos", "📦", PRIMARY),
            ("promedio", "Ticket promedio", "🧾", PRIMARY),
            ("ganancia", "Ganancia estimada", "📈", SUCCESS),
            ("stock", "Stock bajo", "⚠️", WARNING),
        )
        self.cards_inicio = {}
        for i, (clave, titulo, icono, color) in enumerate(definiciones):
            card, valor, sub = self.stat_card(tarjetas, titulo, icono, color)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 5, 0))
            self.cards_inicio[clave] = (valor, sub)

        paneles = tk.Frame(cont, bg=BG)
        paneles.pack(fill="both", expand=True)
        for i in range(3):
            paneles.columnconfigure(i, weight=1, uniform="panel")
        paneles.rowconfigure(0, weight=1)

        card, cuerpo = self.panel_dashboard(paneles, "Stock bajo", "Reponer pronto")
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        cont_tree, self.tree_stock_bajo = self.crear_tree(
            cuerpo, ("codigo", "nombre", "stock", "min"),
            ("Código", "Producto", "Stock", "Min."), (70, 170, 55, 45),
            {"stock": "center", "min": "center"}, height=8, stretch_col="nombre")
        cont_tree.pack(fill="both", expand=True)

        card, cuerpo = self.panel_dashboard(paneles, "Más vendidos", "Últimos 30 días")
        card.grid(row=0, column=1, sticky="nsew", padx=4)
        cont_tree, self.tree_top = self.crear_tree(
            cuerpo, ("nombre", "unidades", "total"),
            ("Producto / Promo", "Cant.", "Total"), (150, 55, 80),
            {"unidades": "center", "total": "e"}, height=8, stretch_col="nombre")
        cont_tree.pack(fill="both", expand=True)

        card, cuerpo = self.panel_dashboard(paneles, "Últimas ventas", "Doble clic para ver ticket")
        card.grid(row=0, column=2, sticky="nsew", padx=(8, 0))
        cont_tree, self.tree_ultimas = self.crear_tree(
            cuerpo, ("id", "fecha", "total", "metodo"),
            ("#", "Fecha", "Total", "Método"), (45, 95, 85, 80),
            {"id": "center", "total": "e"}, height=8, stretch_col="metodo")
        cont_tree.pack(fill="both", expand=True)
        self.tree_ultimas.bind("<Double-1>", self.abrir_ticket_inicio)

    def panel_dashboard(self, padre, titulo, subtitulo):
        card = self.tarjeta(padre)
        cabecera = tk.Frame(card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=14, pady=(12, 6))
        tk.Label(cabecera, text=titulo, font=(FONT, 11, "bold"),
                 bg=CARD, fg=TEXT).pack(side=tk.LEFT)
        tk.Label(cabecera, text=subtitulo, font=(FONT, 8),
                 bg=CARD, fg=MUTED).pack(side=tk.RIGHT)
        cuerpo = tk.Frame(card, bg=CARD)
        cuerpo.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        return card, cuerpo

    def refrescar_inicio(self):
        self.lbl_fecha_hoy.config(text=fecha_es())

        fila = self.c.execute("""SELECT COUNT(*) AS n, COALESCE(SUM(total), 0) AS t
            FROM ventas WHERE date(fecha) = date('now', 'localtime')""").fetchone()
        cantidad = int(fila["n"] or 0)
        total = float(fila["t"] or 0)

        fila = self.c.execute("""SELECT COALESCE(SUM(d.cantidad), 0) AS u,
                COALESCE(SUM((COALESCE(d.precio_unitario, 0) - COALESCE(d.costo_unitario, p.costo, 0)) * d.cantidad), 0) AS g
            FROM detalle_ventas d
            JOIN ventas v ON v.id_venta = d.id_venta
            LEFT JOIN productos p ON p.codigo_barras = d.codigo_producto
            WHERE date(v.fecha) = date('now', 'localtime')""").fetchone()
        unidades = int(fila["u"] or 0)
        ganancia = float(fila["g"] or 0)

        fila = self.c.execute("""SELECT COUNT(*) AS n FROM productos
            WHERE activo = 1 AND stock <= stock_minimo""").fetchone()
        stock_bajo = int(fila["n"] or 0)

        self.cards_inicio["ventas"][0].config(text=formato_moneda(total))
        self.cards_inicio["ventas"][1].config(
            text=f"{plural(cantidad, 'ticket', 'tickets')} hoy")
        self.cards_inicio["unidades"][0].config(text=str(unidades))
        self.cards_inicio["unidades"][1].config(text="ítems vendidos hoy")
        self.cards_inicio["promedio"][0].config(
            text=formato_moneda(total / cantidad if cantidad else 0))
        self.cards_inicio["promedio"][1].config(text="por venta de hoy")
        if self.admin_desbloqueado:
            self.cards_inicio["ganancia"][0].config(text=formato_moneda(ganancia))
            self.cards_inicio["ganancia"][1].config(text="según costo cargado")
        else:
            self.cards_inicio["ganancia"][0].config(text="🔒 Solo admin")
            self.cards_inicio["ganancia"][1].config(text="desbloqueá para ver")
        self.cards_inicio["stock"][0].config(text=str(stock_bajo))
        self.cards_inicio["stock"][1].config(text="productos a reponer")

        for item in self.tree_stock_bajo.get_children():
            self.tree_stock_bajo.delete(item)
        filas = self.c.execute("""SELECT codigo_barras, nombre, stock, stock_minimo
            FROM productos WHERE activo = 1 AND stock <= stock_minimo
            ORDER BY stock ASC, nombre COLLATE NOCASE LIMIT 60""").fetchall()
        if filas:
            for i, p in enumerate(filas):
                tags = ("agotado",) if int(p["stock"] or 0) <= 0 else ("bajo",)
                self.tree_stock_bajo.insert("", tk.END, values=(
                    p["codigo_barras"], p["nombre"], p["stock"], p["stock_minimo"]), tags=tags)
        else:
            self.tree_stock_bajo.insert("", tk.END,
                                        values=("", "Todo el stock está en orden", "", ""),
                                        tags=("vacio",))

        for item in self.tree_top.get_children():
            self.tree_top.delete(item)
        filas = self.c.execute("""SELECT COALESCE(d.descripcion_item, pr.nombre, p.nombre, d.codigo_producto) AS nombre,
                SUM(d.cantidad) AS unidades, SUM(d.subtotal) AS total
            FROM detalle_ventas d
            JOIN ventas v ON v.id_venta = d.id_venta
            LEFT JOIN productos p ON p.codigo_barras = d.codigo_producto
            LEFT JOIN promos pr ON pr.codigo_promo = d.codigo_producto
            WHERE date(v.fecha) >= date('now', 'localtime', '-30 day')
            GROUP BY d.codigo_producto
            ORDER BY unidades DESC, total DESC LIMIT 15""").fetchall()
        if filas:
            for i, p in enumerate(filas):
                self.tree_top.insert("", tk.END, values=(
                    p["nombre"], p["unidades"], formato_moneda(p["total"])),
                    tags=("par",) if i % 2 else ())
        else:
            self.tree_top.insert("", tk.END, values=("Todavía no hay ventas", "", ""),
                                 tags=("vacio",))

        for item in self.tree_ultimas.get_children():
            self.tree_ultimas.delete(item)
        filas = self.c.execute("""SELECT id_venta, fecha, total, metodo_pago
            FROM ventas ORDER BY fecha DESC, id_venta DESC LIMIT 15""").fetchall()
        if filas:
            for i, v in enumerate(filas):
                self.tree_ultimas.insert("", tk.END, iid=str(v["id_venta"]), values=(
                    v["id_venta"], fecha_corta(v["fecha"]), formato_moneda(v["total"]),
                    v["metodo_pago"] or "Efectivo"), tags=("par",) if i % 2 else ())
        else:
            self.tree_ultimas.insert("", tk.END, values=("", "Sin ventas recientes", "", ""),
                                     tags=("vacio",))

    def abrir_ticket_inicio(self, event=None):
        sel = self.tree_ultimas.selection()
        if not sel:
            return
        try:
            self.mostrar_ticket(int(sel[0]))
        except ValueError:
            pass

    def ir_a_nuevo_producto(self):
        if not self.verificar_admin():
            return False
        self.notebook.select(2)
        self.limpiar_form_inv()
        self.root.after(60, self.entry_codigo.focus_set)
        return True

    # ------------------------------------------------------------------
    # CAJA + AUTOCOMPLETADO EN VIVO (PRODUCTOS + PROMOS)
    # ------------------------------------------------------------------
    def setup_caja(self):
        cont = tk.Frame(self.frame_caja, bg=BG)
        cont.pack(fill="both", expand=True, padx=20, pady=16)

        scan_card = self.tarjeta(cont)
        scan_card.pack(fill=tk.X, pady=(0, 12))
        interior = tk.Frame(scan_card, bg=CARD)
        interior.pack(fill=tk.X, padx=16, pady=14)
        tk.Label(interior, text="ESCANEÁ EL CÓDIGO O BUSCÁ POR NOMBRE / CATEGORÍA / 'PROMO'",
                 font=(FONT, 9, "bold"), bg=CARD, fg=MUTED).pack(anchor="w")
        fila = tk.Frame(interior, bg=CARD)
        fila.pack(fill=tk.X, pady=(6, 0))
        self.var_scan = tk.StringVar()
        self.entry_scan = ttk.Entry(fila, textvariable=self.var_scan,
                                    font=(FONT, 16), style="Scan.TEntry")
        self.entry_scan.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=2)

        self.var_scan.trace_add("write", self._al_escribir_scan)
        self.entry_scan.bind("<Return>", self.agregar_desde_scan)
        self.entry_scan.bind("<Down>", self._mover_sugerencia_abajo)
        self.entry_scan.bind("<Up>", self._mover_sugerencia_arriba)
        self.entry_scan.bind("<Escape>", self._cerrar_sugerencias_esc)
        self.entry_scan.bind("<FocusOut>", self._al_perder_foco_scan)

        ttk.Button(fila, text="Agregar", style="Accent.TButton",
                   command=self.agregar_desde_scan).pack(side=tk.LEFT, padx=(10, 0))
        ttk.Button(fila, text="Buscar", style="Ghost.TButton",
                   command=self.buscar_producto_caja).pack(side=tk.LEFT, padx=(6, 0))
        tk.Label(interior,
                 text="Tip: escribí 'promo' para ver todas las promos armadas, o filtrá por producto, categoría o código.",
                 font=(FONT, 8), bg=CARD, fg=MUTED).pack(anchor="w", pady=(6, 0))

        # Desplegable flotante de autocompletado
        self.panel_sugerencias = tk.Frame(
            self.frame_caja, bg=CARD, highlightbackground=PRIMARY,
            highlightthickness=2, bd=0
        )
        self.tree_sugerencias = ttk.Treeview(
            self.panel_sugerencias,
            columns=("nombre", "categoria", "precio", "stock", "vence", "codigo"),
            show="headings",
            height=7,
            selectmode="browse"
        )
        for col, txt, ancho, anchor in (
            ("nombre", "Producto / Promo disponible", 310, "w"),
            ("categoria", "Categoría / Tipo", 125, "w"),
            ("precio", "Precio", 105, "e"),
            ("stock", "Disp.", 70, "center"),
            ("vence", "Vence / Incluye", 160, "center"),
            ("codigo", "Código", 110, "w"),
        ):
            self.tree_sugerencias.heading(col, text=txt)
            self.tree_sugerencias.column(col, width=ancho, anchor=anchor,
                                         stretch=(col == "nombre"))

        vsb_sug = ttk.Scrollbar(self.panel_sugerencias, orient="vertical",
                                command=self.tree_sugerencias.yview)
        self.tree_sugerencias.configure(yscrollcommand=vsb_sug.set)
        self.tree_sugerencias.pack(side="left", fill="both", expand=True)
        vsb_sug.pack(side="right", fill="y")

        self.tree_sugerencias.tag_configure("par", background=STRIPE)
        self.tree_sugerencias.tag_configure("promo", background=PROMO_BG, foreground=PROMO_FG)
        self.tree_sugerencias.tag_configure("bajo", background=LOW_BG, foreground=LOW_FG)
        self.tree_sugerencias.tag_configure("agotado", background=OUT_BG, foreground=OUT_FG)

        self.tree_sugerencias.bind("<ButtonRelease-1>", self._seleccionar_sugerencia_click)
        self.tree_sugerencias.bind("<Return>", self._confirmar_sugerencia_tree)
        self.tree_sugerencias.bind("<Escape>", self._cerrar_sugerencias_esc)
        self.root.bind("<Button-1>", self._clic_global_caja, add="+")

        principal = tk.Frame(cont, bg=BG)
        principal.pack(fill="both", expand=True)
        principal.columnconfigure(0, weight=1)
        principal.columnconfigure(1, weight=0, minsize=320)
        principal.rowconfigure(0, weight=1)

        cart_card = self.tarjeta(principal)
        cart_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        cabecera = tk.Frame(cart_card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=16, pady=(12, 8))
        tk.Label(cabecera, text="Carrito de venta", font=(FONT, 12, "bold"),
                 bg=CARD, fg=TEXT).pack(side=tk.LEFT)
        self.lbl_carrito_info = tk.Label(cabecera, text="0 ítems", font=(FONT, 9),
                                         bg=CARD, fg=MUTED)
        self.lbl_carrito_info.pack(side=tk.RIGHT)

        cuerpo = tk.Frame(cart_card, bg=CARD)
        cont_tree, self.tree_carrito = self.crear_tree(
            cuerpo, ("codigo", "nombre", "vence", "precio", "cantidad", "subtotal"),
            ("Código", "Producto / Promo", "Vence / Incluye", "Precio", "Cant.", "Subtotal"),
            (95, 240, 145, 90, 55, 105),
            {"vence": "center", "precio": "e", "cantidad": "center", "subtotal": "e"},
            height=12, stretch_col="nombre")
        cont_tree.pack(fill="both", expand=True)
        self.tree_carrito.bind("<Delete>", lambda e: self.quitar_del_carrito())

        botones = tk.Frame(cart_card, bg=CARD)
        botones.pack(fill=tk.X, side=tk.BOTTOM, padx=12, pady=10)
        ttk.Button(botones, text="+ Sumar", style="Ghost.TButton",
                   command=lambda: self.cambiar_cantidad(1)).pack(side=tk.LEFT)
        ttk.Button(botones, text="- Restar", style="Ghost.TButton",
                   command=lambda: self.cambiar_cantidad(-1)).pack(side=tk.LEFT, padx=6)
        ttk.Button(botones, text="Quitar", style="Danger.TButton",
                   command=self.quitar_del_carrito).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(botones, text="Vaciar carrito", style="Ghost.TButton",
                   command=self.vaciar_carrito).pack(side=tk.RIGHT)
        cuerpo.pack(fill=tk.BOTH, expand=True, padx=12)

        resumen = self.tarjeta(principal)
        resumen.grid(row=0, column=1, sticky="nsew")
        tk.Label(resumen, text="RESUMEN", font=(FONT, 9, "bold"), bg=CARD,
                 fg=MUTED).pack(anchor="w", padx=18, pady=(16, 0))
        self.lbl_resumen_items = tk.Label(resumen, text="0 ítems · 0 líneas",
                                          font=(FONT, 9), bg=CARD, fg=MUTED)
        self.lbl_resumen_items.pack(anchor="w", padx=18, pady=(4, 0))
        self.lbl_total_caja = tk.Label(resumen, text="$ 0,00", font=(FONT, 30, "bold"),
                                       bg=CARD, fg=PRIMARY)
        self.lbl_total_caja.pack(anchor="w", padx=18, pady=(8, 0))
        tk.Frame(resumen, bg=BORDER, height=1).pack(fill=tk.X, padx=18, pady=14)
        self.lbl_ultima_venta = tk.Label(resumen, text="Sin ventas en esta sesión.",
                                         font=(FONT, 9), bg=CARD, fg=MUTED,
                                         wraplength=270, justify="left")
        self.lbl_ultima_venta.pack(anchor="w", padx=18)
        self.btn_ver_ticket = ttk.Button(resumen, text="Ver último ticket",
                                         style="Ghost.TButton", state="disabled",
                                         command=self.ver_ultimo_ticket)
        self.btn_ver_ticket.pack(fill=tk.X, padx=18, pady=(8, 0))

        ttk.Button(resumen, text="COBRAR  (F5)", style="Cobrar.TButton",
                   command=self.finalizar_venta).pack(fill=tk.X, padx=18, pady=(18, 6))
        ttk.Button(resumen, text="Vaciar carrito", style="Ghost.TButton",
                   command=self.vaciar_carrito).pack(fill=tk.X, padx=18, pady=(0, 16))
        tk.Label(resumen, text="Atajos: F5 cobrar · Supr quitar\n"
                               "Las promos descuentan stock automáticamente.",
                 font=(FONT, 8), bg=CARD, fg=MUTED, justify="left").pack(
            side=tk.BOTTOM, anchor="w", padx=18, pady=(0, 14))

    def _buscar_promos_coincidentes(self, texto):
        """Devuelve promos activas que coincidan con el texto (o todas si escribe 'promo')."""
        t = texto.strip().lower()
        promos_activas = self.c.execute(
            "SELECT codigo_promo FROM promos WHERE activo = 1 ORDER BY nombre COLLATE NOCASE"
        ).fetchall()
        resultados = []
        es_palabra_promo = t in ("promo", "promos", "combo", "combos") or "promo" in t
        for row in promos_activas:
            info = self._obtener_info_promo(row["codigo_promo"])
            if not info:
                continue
            cadena = f"promo {info['codigo']} {info['nombre']} {info['detalle']}".lower()
            if es_palabra_promo or t in cadena:
                resultados.append(info)
        return resultados

    def _al_escribir_scan(self, *args):
        if self._ignorar_trace_scan:
            return
        texto = self.var_scan.get().strip()
        if not texto:
            self.ocultar_sugerencias_caja()
            return

        exacto_prod = self.c.execute(
            "SELECT 1 FROM productos WHERE codigo_barras = ? AND activo = 1",
            (texto,)
        ).fetchone()
        if exacto_prod and texto.isdigit() and len(texto) >= 6:
            self.ocultar_sugerencias_caja()
            return

        promos_match = self._buscar_promos_coincidentes(texto)

        filas_prod = self.c.execute(
            """SELECT * FROM productos
               WHERE activo = 1
                 AND (
                   nombre LIKE ? OR nombre LIKE ?
                   OR categoria LIKE ? OR categoria LIKE ?
                   OR codigo_barras LIKE ?
                 )
               ORDER BY
                 CASE
                   WHEN LOWER(nombre) LIKE LOWER(?) THEN 0
                   WHEN LOWER(nombre) LIKE LOWER(?) THEN 1
                   WHEN LOWER(categoria) LIKE LOWER(?) THEN 2
                   WHEN LOWER(categoria) LIKE LOWER(?) THEN 3
                   WHEN LOWER(codigo_barras) LIKE LOWER(?) THEN 4
                   ELSE 5
                 END,
                 nombre COLLATE NOCASE
               LIMIT 15""",
            (f"{texto}%", f"% {texto}%",
             f"{texto}%", f"% {texto}%",
             f"{texto}%",
             f"{texto}%", f"% {texto}%",
             f"{texto}%", f"% {texto}%",
             f"{texto}%")
        ).fetchall()

        if not filas_prod:
            filas_prod = self.c.execute(
                """SELECT * FROM productos
                   WHERE activo = 1
                     AND (nombre LIKE ? OR categoria LIKE ? OR codigo_barras LIKE ?)
                   ORDER BY nombre COLLATE NOCASE
                   LIMIT 15""",
                (f"%{texto}%", f"%{texto}%", f"%{texto}%")
            ).fetchall()

        if not promos_match and not filas_prod:
            self.ocultar_sugerencias_caja()
            return

        self._mostrar_sugerencias_caja(promos_match, filas_prod)

    def _mostrar_sugerencias_caja(self, promos_match, filas_prod):
        for item in self.tree_sugerencias.get_children():
            self.tree_sugerencias.delete(item)

        idx = 0
        for pr in promos_match:
            stock = int(pr["stock"] or 0)
            estado_v = pr["estado_v"]
            if estado_v == "vencido" or stock <= 0:
                tags = ("agotado",)
            elif estado_v == "por_vencer":
                tags = ("bajo",)
            else:
                tags = ("promo",)

            self.tree_sugerencias.insert(
                "", tk.END,
                iid=f"PROMO::{pr['codigo']}",
                values=(
                    f"🎁 {pr['nombre']}",
                    "Promo",
                    formato_moneda(pr["precio"]),
                    stock,
                    pr["vence_txt"],
                    pr["codigo"],
                ),
                tags=tags
            )
            idx += 1

        for p in filas_prod:
            stock = int(p["stock"] or 0)
            minimo = int(p["stock_minimo"] or 0)
            estado_v, _ = estado_vencimiento(p["vender_hasta"])
            vence_txt = texto_vencimiento_caja(p["vender_hasta"])

            if estado_v == "vencido" or stock <= 0:
                tags = ("agotado",)
            elif estado_v == "por_vencer" or stock <= minimo:
                tags = ("bajo",)
            else:
                tags = ("par",) if idx % 2 else ()

            self.tree_sugerencias.insert(
                "", tk.END,
                iid=f"PROD::{p['codigo_barras']}",
                values=(
                    p["nombre"],
                    p["categoria"] or "General",
                    formato_moneda(p["precio"]),
                    stock,
                    vence_txt,
                    p["codigo_barras"],
                ),
                tags=tags
            )
            idx += 1

        cantidad = min(idx, 7)
        self.tree_sugerencias.configure(height=max(cantidad, 1))

        hijos = self.tree_sugerencias.get_children()
        if hijos:
            self.tree_sugerencias.selection_set(hijos[0])
            self.tree_sugerencias.focus(hijos[0])

        self.frame_caja.update_idletasks()
        ex = self.entry_scan.winfo_rootx() - self.frame_caja.winfo_rootx()
        ey = (self.entry_scan.winfo_rooty() - self.frame_caja.winfo_rooty()
              + self.entry_scan.winfo_height() + 4)
        ew = max(self.entry_scan.winfo_width(), 680)
        alto = 34 + (cantidad * 30)

        self.panel_sugerencias.place(x=ex, y=ey, width=ew, height=alto)
        self.panel_sugerencias.lift()
        self._sugerencias_visibles = True

    def ocultar_sugerencias_caja(self):
        if self._sugerencias_visibles:
            self.panel_sugerencias.place_forget()
            self._sugerencias_visibles = False

    def _mover_sugerencia_abajo(self, event=None):
        if not self._sugerencias_visibles:
            return
        hijos = self.tree_sugerencias.get_children()
        if not hijos:
            return "break"
        sel = self.tree_sugerencias.selection()
        if not sel or sel[0] not in hijos:
            siguiente = hijos[0]
        else:
            idx = hijos.index(sel[0])
            siguiente = hijos[min(idx + 1, len(hijos) - 1)]
        self.tree_sugerencias.selection_set(siguiente)
        self.tree_sugerencias.focus(siguiente)
        self.tree_sugerencias.see(siguiente)
        return "break"

    def _mover_sugerencia_arriba(self, event=None):
        if not self._sugerencias_visibles:
            return
        hijos = self.tree_sugerencias.get_children()
        if not hijos:
            return "break"
        sel = self.tree_sugerencias.selection()
        if not sel or sel[0] not in hijos:
            anterior = hijos[0]
        else:
            idx = hijos.index(sel[0])
            anterior = hijos[max(idx - 1, 0)]
        self.tree_sugerencias.selection_set(anterior)
        self.tree_sugerencias.focus(anterior)
        self.tree_sugerencias.see(anterior)
        return "break"

    def _cerrar_sugerencias_esc(self, event=None):
        if self._sugerencias_visibles:
            self.ocultar_sugerencias_caja()
            self.entry_scan.focus_set()
            return "break"

    def _al_perder_foco_scan(self, event=None):
        self.root.after(160, self._verificar_cierre_sugerencias)

    def _verificar_cierre_sugerencias(self):
        foco = self.root.focus_get()
        if foco not in (self.entry_scan, self.tree_sugerencias):
            self.ocultar_sugerencias_caja()

    def _clic_global_caja(self, event):
        if not self._sugerencias_visibles:
            return
        widget = event.widget
        if widget in (self.entry_scan, self.tree_sugerencias):
            return
        if str(widget).startswith(str(self.panel_sugerencias)):
            return
        self.ocultar_sugerencias_caja()

    def _agregar_iid_sugerido(self, iid):
        self.ocultar_sugerencias_caja()
        self._ignorar_trace_scan = True
        self.var_scan.set("")
        self._ignorar_trace_scan = False

        if iid.startswith("PROMO::"):
            codigo = iid.split("::", 1)[1]
            info = self._obtener_info_promo(codigo)
            if info and info["activo"]:
                self.agregar_promo_al_carrito(info)
        else:
            codigo = iid.split("::", 1)[1] if "::" in iid else iid
            fila = self.c.execute(
                "SELECT * FROM productos WHERE codigo_barras = ? AND activo = 1",
                (codigo,)
            ).fetchone()
            if fila:
                self.agregar_al_carrito(fila)
        self.entry_scan.focus_set()

    def _seleccionar_sugerencia_click(self, event=None):
        item = self.tree_sugerencias.identify_row(event.y) if event else None
        if not item:
            sel = self.tree_sugerencias.selection()
            item = sel[0] if sel else None
        if item:
            self._agregar_iid_sugerido(item)

    def _confirmar_sugerencia_tree(self, event=None):
        sel = self.tree_sugerencias.selection()
        if sel:
            self._agregar_iid_sugerido(sel[0])
            return "break"

    def agregar_desde_scan(self, event=None):
        texto = self.var_scan.get().strip()
        if not texto:
            self.ocultar_sugerencias_caja()
            return "break"

        if self._sugerencias_visibles:
            exacto_prod = self.c.execute(
                "SELECT * FROM productos WHERE codigo_barras = ? AND activo = 1",
                (texto,)
            ).fetchone()
            if exacto_prod:
                self._agregar_iid_sugerido(f"PROD::{exacto_prod['codigo_barras']}")
                return "break"

            exacto_promo = self.c.execute(
                "SELECT * FROM promos WHERE codigo_promo = ? AND activo = 1",
                (texto,)
            ).fetchone()
            if exacto_promo:
                self._agregar_iid_sugerido(f"PROMO::{exacto_promo['codigo_promo']}")
                return "break"

            sel = self.tree_sugerencias.selection()
            if sel:
                self._agregar_iid_sugerido(sel[0])
                return "break"

        self.ocultar_sugerencias_caja()
        self._ignorar_trace_scan = True
        self.var_scan.set("")
        self._ignorar_trace_scan = False
        self.procesar_agregado(texto)
        return "break"

    def _construir_lista_busqueda_caja(self):
        items = []
        promos = self.c.execute(
            "SELECT codigo_promo FROM promos WHERE activo = 1 ORDER BY nombre COLLATE NOCASE"
        ).fetchall()
        for row in promos:
            info = self._obtener_info_promo(row["codigo_promo"])
            if info:
                items.append({
                    "codigo": f"PROMO::{info['codigo']}",
                    "nombre": info["nombre"],
                    "categoria": "Promo",
                    "precio": info["precio"],
                    "stock": info["stock"],
                    "estado_v": info["estado_v"],
                    "vence_txt": info["vence_txt"],
                    "detalle": info["detalle"],
                    "es_promo": True,
                })
        productos = self.c.execute(
            "SELECT * FROM productos WHERE activo = 1 ORDER BY nombre COLLATE NOCASE"
        ).fetchall()
        for p in productos:
            est_v, _ = estado_vencimiento(p["vender_hasta"])
            items.append({
                "codigo": f"PROD::{p['codigo_barras']}",
                "nombre": p["nombre"],
                "categoria": p["categoria"] or "General",
                "precio": float(p["precio"] or 0),
                "stock": int(p["stock"] or 0),
                "estado_v": est_v,
                "vence_txt": texto_vencimiento_caja(p["vender_hasta"]),
                "detalle": "",
                "es_promo": False,
            })
        return items

    def procesar_agregado(self, texto):
        fila = self.c.execute("SELECT * FROM productos WHERE codigo_barras = ? AND activo = 1",
                              (texto,)).fetchone()
        if fila:
            self.agregar_al_carrito(fila)
            return

        promo = self.c.execute("SELECT * FROM promos WHERE codigo_promo = ? AND activo = 1",
                               (texto,)).fetchone()
        if promo:
            info = self._obtener_info_promo(promo["codigo_promo"])
            if info:
                self.agregar_promo_al_carrito(info)
                return

        todos = self._construir_lista_busqueda_caja()
        t = texto.lower()
        coincidentes = [
            it for it in todos
            if t in f"{'promo ' if it['es_promo'] else ''}{it['codigo']} {it['nombre']} {it['categoria']} {it['detalle']}".lower()
        ]

        if len(coincidentes) == 1:
            self._agregar_iid_sugerido(coincidentes[0]["codigo"])
            return
        if len(coincidentes) > 1:
            dialogo = DialogoSeleccionProducto(self.root, coincidentes, "Resultados encontrados")
            self.root.wait_window(dialogo)
            if dialogo.resultado:
                self._agregar_iid_sugerido(dialogo.resultado)
            return

        if messagebox.askyesno(
                "Producto no encontrado",
                f"No existe ningún producto o promo con «{texto}».\n\n¿Querés crear un producto ahora?",
                parent=self.root):
            if not self.ir_a_nuevo_producto():
                self.root.after(60, self.entry_scan.focus_set)
                return
            es_codigo = texto.replace("-", "").isdigit() and len(texto) >= 6
            if es_codigo:
                self.var_inv_codigo.set(texto)
                self.root.after(80, self.entry_nombre.focus_set)
            else:
                self.var_inv_nombre.set(texto)
                self.root.after(80, self.entry_codigo.focus_set)
            self.set_status("Completá los datos y guarda el producto nuevo.", "warn")

    def buscar_producto_caja(self):
        self.ocultar_sugerencias_caja()
        items = self._construir_lista_busqueda_caja()
        if not items:
            messagebox.showinfo("Sin productos", "Todavía no hay productos ni promos cargadas.",
                                parent=self.root)
            return
        dialogo = DialogoSeleccionProducto(self.root, items, "Buscar producto o promo")
        self.root.wait_window(dialogo)
        if dialogo.resultado:
            self._agregar_iid_sugerido(dialogo.resultado)

    def _stock_comprometido_en_carrito(self, codigo_producto, excluir_codigo_item=None):
        """Calcula cuántas unidades de un producto ya están reservadas en el carrito (sueltas + dentro de promos)."""
        total = 0
        for item in self.carrito:
            if excluir_codigo_item and item["codigo"] == excluir_codigo_item:
                continue
            if item.get("es_promo"):
                for comp in item.get("componentes", []):
                    if comp["codigo_producto"] == codigo_producto:
                        total += int(comp["cantidad"] or 1) * int(item["cantidad"] or 1)
            else:
                if item["codigo"] == codigo_producto:
                    total += int(item["cantidad"] or 1)
        return total

    def agregar_al_carrito(self, fila):
        codigo = fila["codigo_barras"]
        nombre = fila["nombre"]
        stock = int(fila["stock"] or 0)
        precio = float(fila["precio"] or 0)
        vender_hasta = fila["vender_hasta"]
        estado_v, fecha_v = estado_vencimiento(vender_hasta)
        if estado_v == "vencido":
            messagebox.showerror(
                "Producto vencido",
                f"«{nombre}» tenía fecha límite de venta el {fecha_v}.\n\n"
                "No se puede vender.",
                parent=self.root)
            self.set_status(f"Bloqueado por vencimiento: {nombre} ({fecha_v})", "error")
            return

        comprometido = self._stock_comprometido_en_carrito(codigo)
        if stock <= 0 or comprometido + 1 > stock:
            messagebox.showwarning("Sin stock",
                                   f"No hay stock disponible de «{nombre}» (stock actual: {stock}).",
                                   parent=self.root)
            self.set_status(f"Sin stock: {nombre}", "error")
            return

        sin_stock = stock <= 0
        for item in self.carrito:
            if not item.get("es_promo") and item["codigo"] == codigo:
                item["cantidad"] += 1
                item["precio"] = precio
                item["vender_hasta"] = vender_hasta
                item["subtotal"] = round(item["cantidad"] * precio, 2)
                break
        else:
            self.carrito.append({
                "codigo": codigo,
                "nombre": nombre,
                "vender_hasta": vender_hasta,
                "vence_txt": texto_vencimiento_caja(vender_hasta),
                "estado_v": estado_v,
                "precio": precio,
                "cantidad": 1,
                "subtotal": round(precio, 2),
                "es_promo": False,
                "componentes": [],
            })
        self.actualizar_carrito()
        if estado_v == "por_vencer":
            self.set_status(f"Agregado: {nombre} (⚠️ vence el {fecha_v})", "warn")
        elif sin_stock:
            self.set_status(f"Agregado: {nombre} (sin stock cargado)", "warn")
        else:
            self.set_status(f"Agregado: {nombre}", "ok")

    def agregar_promo_al_carrito(self, info):
        codigo = info["codigo"]
        nombre = info["nombre"]
        precio = float(info["precio"] or 0)

        if info["incompleta"]:
            messagebox.showerror(
                "Promo no disponible",
                f"La promo «{nombre}» tiene productos desactivados o eliminados.",
                parent=self.root)
            return

        if info["estado_v"] == "vencido":
            messagebox.showerror(
                "Producto vencido en la promo",
                f"La promo «{nombre}» incluye un producto vencido y no se puede vender.",
                parent=self.root)
            self.set_status(f"Promo bloqueada por vencimiento: {nombre}", "error")
            return

        # Verificar stock disponible de cada ingrediente considerando lo que ya está en el carrito
        for comp in info["componentes"]:
            cod_p = comp["codigo_producto"]
            req = int(comp["cantidad"] or 1)
            stock_p = int(comp["stock"] or 0)
            ya_usado = self._stock_comprometido_en_carrito(cod_p)
            if ya_usado + req > stock_p:
                messagebox.showwarning(
                    "Stock insuficiente para la promo",
                    f"No alcanza el stock de «{comp['nombre']}» para agregar «{nombre}».\n"
                    f"Stock actual: {stock_p} · Necesario: {ya_usado + req}.",
                    parent=self.root)
                return

        for item in self.carrito:
            if item.get("es_promo") and item["codigo"] == codigo:
                item["cantidad"] += 1
                item["precio"] = precio
                item["componentes"] = info["componentes"]
                item["subtotal"] = round(item["cantidad"] * precio, 2)
                break
        else:
            self.carrito.append({
                "codigo": codigo,
                "nombre": f"🎁 {nombre}",
                "vender_hasta": None,
                "vence_txt": info["vence_txt"],
                "estado_v": info["estado_v"],
                "precio": precio,
                "cantidad": 1,
                "subtotal": round(precio, 2),
                "es_promo": True,
                "componentes": info["componentes"],
            })
        self.actualizar_carrito()
        if info["estado_v"] == "por_vencer":
            self.set_status(f"Promo agregada: {nombre} (⚠️ contiene producto próximo a vencer)", "warn")
        else:
            self.set_status(f"Promo agregada: {nombre}", "ok")

    def actualizar_carrito(self):
        for item in self.tree_carrito.get_children():
            self.tree_carrito.delete(item)
        self.total_venta = 0.0
        unidades = 0
        for i, item in enumerate(self.carrito):
            es_promo = bool(item.get("es_promo"))
            estado_v = item.get("estado_v")
            vence_txt = item.get("vence_txt") or "—"

            if estado_v == "vencido":
                tags = ("agotado",)
            elif estado_v == "por_vencer":
                tags = ("bajo",)
            elif es_promo:
                tags = ("promo",)
            else:
                tags = ("par",) if i % 2 else ()

            iid = f"{'PROMO' if es_promo else 'PROD'}::{item['codigo']}"
            self.tree_carrito.insert(
                "", tk.END, iid=iid,
                values=(
                    item["codigo"],
                    item["nombre"],
                    vence_txt,
                    formato_moneda(item["precio"]),
                    item["cantidad"],
                    formato_moneda(item["subtotal"]),
                ),
                tags=tags
            )
            self.total_venta += item["subtotal"]
            unidades += item["cantidad"]
        if not self.carrito:
            self.tree_carrito.insert("", tk.END, values=(
                "", "El carrito está vacío. Escaneá o escribí 'promo' para buscar.", "", "", "", ""),
                tags=("vacio",))
        self.total_venta = round(self.total_venta, 2)
        self.lbl_total_caja.config(text=formato_moneda(self.total_venta))
        self.lbl_resumen_items.config(
            text=f"{plural(unidades, 'ítem', 'ítems')} · "
                 f"{plural(len(self.carrito), 'línea', 'líneas')}")
        self.lbl_carrito_info.config(text=plural(unidades, "ítem", "ítems"))

    def cambiar_cantidad(self, delta):
        sel = self.tree_carrito.selection()
        if not sel:
            self.set_status("Seleccioná un ítem del carrito.", "warn")
            return
        iid = sel[0]
        es_promo = iid.startswith("PROMO::")
        codigo = iid.split("::", 1)[1] if "::" in iid else iid

        for item in list(self.carrito):
            if bool(item.get("es_promo")) != es_promo or item["codigo"] != codigo:
                continue
            nueva = item["cantidad"] + delta
            if nueva <= 0:
                self.carrito.remove(item)
                self.set_status(f"Quitado: {item['nombre']}", "info")
                break

            if delta > 0:
                if es_promo:
                    info = self._obtener_info_promo(codigo)
                    if not info:
                        return
                    for comp in info["componentes"]:
                        cod_p = comp["codigo_producto"]
                        req = int(comp["cantidad"] or 1)
                        stock_p = int(comp["stock"] or 0)
                        otros = self._stock_comprometido_en_carrito(cod_p, excluir_codigo_item=codigo)
                        if otros + (req * nueva) > stock_p:
                            messagebox.showwarning(
                                "Stock insuficiente",
                                f"No alcanza el stock de «{comp['nombre']}» para agregar otra promo.",
                                parent=self.root)
                            return
                else:
                    fila = self.c.execute("SELECT stock, nombre FROM productos WHERE codigo_barras = ?",
                                          (codigo,)).fetchone()
                    stock_disp = int(fila["stock"] or 0) if fila else 0
                    otros = self._stock_comprometido_en_carrito(codigo, excluir_codigo_item=codigo)
                    if stock_disp <= 0 or otros + nueva > stock_disp:
                        messagebox.showwarning("Stock insuficiente",
                                               f"Solo hay {plural(stock_disp, 'unidad', 'unidades')} "
                                               f"de «{fila['nombre']}».",
                                               parent=self.root)
                        return

            item["cantidad"] = nueva
            item["subtotal"] = round(nueva * item["precio"], 2)
            break
        self.actualizar_carrito()

    def quitar_del_carrito(self):
        sel = self.tree_carrito.selection()
        if not sel:
            self.set_status("Seleccioná un ítem para quitarlo.", "warn")
            return
        iid = sel[0]
        es_promo = iid.startswith("PROMO::")
        codigo = iid.split("::", 1)[1] if "::" in iid else iid
        for item in list(self.carrito):
            if bool(item.get("es_promo")) == es_promo and item["codigo"] == codigo:
                self.carrito.remove(item)
                self.set_status(f"Quitado: {item['nombre']}", "info")
                break
        self.actualizar_carrito()

    def vaciar_carrito(self):
        if not self.carrito:
            return
        if messagebox.askyesno("Vaciar carrito", "¿Quitar todos los ítems del carrito?",
                               parent=self.root):
            self.carrito = []
            self.actualizar_carrito()
            self.set_status("Carrito vaciado.", "info")

    def finalizar_venta(self):
        self.ocultar_sugerencias_caja()
        if not self.carrito:
            self.set_status("El carrito está vacío. Escaneá un producto para comenzar.", "warn")
            return "break"

        # Recalcular precios, vencimientos y stock total consolidado (sueltos + promos)
        demanda_productos = {}
        for item in self.carrito:
            if item.get("es_promo"):
                info = self._obtener_info_promo(item["codigo"])
                if not info or not info["activo"] or info["incompleta"]:
                    messagebox.showerror("Promo no disponible",
                                         f"La promo «{item['nombre']}» ya no está disponible.",
                                         parent=self.root)
                    return "break"
                if info["estado_v"] == "vencido":
                    messagebox.showerror("Producto vencido",
                                         f"La promo «{item['nombre']}» contiene un producto vencido.",
                                         parent=self.root)
                    return "break"
                item["precio"] = info["precio"]
                item["componentes"] = info["componentes"]
                item["subtotal"] = round(item["cantidad"] * item["precio"], 2)
                for comp in info["componentes"]:
                    cod_p = comp["codigo_producto"]
                    demanda_productos[cod_p] = demanda_productos.get(cod_p, 0) + (
                        int(comp["cantidad"] or 1) * int(item["cantidad"] or 1)
                    )
            else:
                fila = self.c.execute("""SELECT nombre, stock, precio, vender_hasta FROM productos
                    WHERE codigo_barras = ? AND activo = 1""", (item["codigo"],)).fetchone()
                if not fila:
                    messagebox.showerror("Producto no disponible",
                                         f"«{item['nombre']}» ya no está disponible.",
                                         parent=self.root)
                    return "break"
                estado_v, fecha_v = estado_vencimiento(fila["vender_hasta"])
                if estado_v == "vencido":
                    messagebox.showerror("Producto vencido",
                                         f"«{fila['nombre']}» venció el {fecha_v} y no se puede cobrar.",
                                         parent=self.root)
                    return "break"
                item["precio"] = float(fila["precio"] or 0)
                item["vender_hasta"] = fila["vender_hasta"]
                item["subtotal"] = round(item["cantidad"] * item["precio"], 2)
                demanda_productos[item["codigo"]] = demanda_productos.get(item["codigo"], 0) + int(item["cantidad"] or 1)

        # Validar stock consolidado
        for cod_p, cant_total in demanda_productos.items():
            fila = self.c.execute(
                "SELECT nombre, stock FROM productos WHERE codigo_barras = ?",
                (cod_p,)
            ).fetchone()
            if fila:
                stock_disp = int(fila["stock"] or 0)
                if stock_disp < cant_total:
                    messagebox.showerror(
                        "Stock insuficiente",
                        f"No alcanza el stock de «{fila['nombre']}».\n"
                        f"Disponible: {stock_disp} · Total pedido (incluyendo promos): {cant_total}.",
                        parent=self.root)
                    return "break"

        self.actualizar_carrito()

        unidades = sum(item["cantidad"] for item in self.carrito)
        dialogo = DialogoCobro(self.root, self.total_venta, unidades)
        self.root.wait_window(dialogo)
        if not dialogo.resultado:
            return "break"

        datos = dialogo.resultado
        fecha = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with self.conn:
                self.c.execute("""INSERT INTO ventas
                    (fecha, total, metodo_pago, pago_con, vuelto) VALUES (?, ?, ?, ?, ?)""",
                    (fecha, datos["total"], datos["metodo"], datos["pago_con"],
                     datos["vuelto"]))
                id_venta = self.c.lastrowid

                for item in self.carrito:
                    if item.get("es_promo"):
                        costo_promo = 0.0
                        for comp in item["componentes"]:
                            cant_descontar = int(comp["cantidad"] or 1) * int(item["cantidad"] or 1)
                            costo_promo += float(comp.get("costo") or 0) * int(comp["cantidad"] or 1)
                            self.c.execute("""UPDATE productos
                                SET stock = CASE WHEN stock >= ? THEN stock - ? ELSE 0 END
                                WHERE codigo_barras = ?""",
                                (cant_descontar, cant_descontar, comp["codigo_producto"]))

                        desc = f"{item['nombre']} ({item['vence_txt']})"
                        self.c.execute("""INSERT INTO detalle_ventas
                            (id_venta, codigo_producto, cantidad, precio_unitario, subtotal, costo_unitario, descripcion_item)
                            VALUES (?, ?, ?, ?, ?, ?, ?)""",
                            (id_venta, item["codigo"], item["cantidad"],
                             item["precio"], item["subtotal"], round(costo_promo, 2), desc))
                    else:
                        prod_row = self.c.execute(
                            "SELECT costo FROM productos WHERE codigo_barras = ?",
                            (item["codigo"],)
                        ).fetchone()
                        costo_u = float(prod_row["costo"] or 0) if prod_row else 0.0
                        self.c.execute("""UPDATE productos
                            SET stock = CASE WHEN stock >= ? THEN stock - ? ELSE 0 END
                            WHERE codigo_barras = ?""",
                            (item["cantidad"], item["cantidad"], item["codigo"]))
                        self.c.execute("""INSERT INTO detalle_ventas
                            (id_venta, codigo_producto, cantidad, precio_unitario, subtotal, costo_unitario, descripcion_item)
                            VALUES (?, ?, ?, ?, ?, ?, ?)""",
                            (id_venta, item["codigo"], item["cantidad"],
                             item["precio"], item["subtotal"], costo_u, item["nombre"]))
        except Exception as error:
            messagebox.showerror("Error al cobrar",
                                 f"No se pudo registrar la venta:\n{error}",
                                 parent=self.root)
            self.set_status("La venta no se registro.", "error")
            return "break"

        self._marcar_db_modificada()
        self.ultima_venta_id = id_venta
        self.carrito = []
        self.actualizar_carrito()
        self.lbl_ultima_venta.config(
            text=f"Última venta: #{id_venta} · {formato_moneda(datos['total'])} · {datos['metodo']}")
        self.btn_ver_ticket.config(state="normal")
        self.refrescar_productos()
        self.refrescar_promos()
        self.refrescar_inicio()
        self.filtrar_ventas(self.periodo_actual, *self.rango_actual) \
            if self.rango_actual else self.filtrar_ventas(self.periodo_actual)
        self.set_status(
            f"Venta #{id_venta} registrada por {formato_moneda(datos['total'])}. "
            f"Vuelto: {formato_moneda(datos['vuelto'])}.", "ok")
        self.root.after(60, self.entry_scan.focus_set)
        return "break"

    def ver_ultimo_ticket(self):
        if self.ultima_venta_id:
            self.mostrar_ticket(self.ultima_venta_id)

    def formatear_ticket(self, venta, detalles):
        ancho = 46
        sep = "-" * ancho
        lineas = [APP_NAME.center(ancho), "Ticket de venta".center(ancho), sep]
        lineas.append(f"Ticket #{venta['id_venta']:<8}{fecha_legible(venta['fecha'])}".ljust(ancho))
        lineas.append(f"Método de pago: {venta['metodo_pago'] or 'Efectivo'}")
        lineas.append(sep)
        for d in detalles:
            nombre = str(d["nombre"] or d["codigo_producto"]).replace("🎁 ", "")
            cant = int(d["cantidad"] or 0)
            subtotal = formato_moneda(d["subtotal"]).rjust(13)
            lineas.append((f"{cant} x {nombre}"[:ancho - 13]).ljust(ancho - 13) + subtotal)
            lineas.append(f"    {formato_moneda(d['precio_unitario'])} c/u")
        lineas.append(sep)
        lineas.append(f"TOTAL:{formato_moneda(venta['total']).rjust(ancho - 6)}")
        if (venta["metodo_pago"] or "Efectivo") == "Efectivo":
            lineas.append(f"Pago:{formato_moneda(venta['pago_con']).rjust(ancho - 5)}")
            lineas.append(f"Vuelto:{formato_moneda(venta['vuelto']).rjust(ancho - 7)}")
        lineas.append(sep)
        lineas.append("¡Gracias por su compra!".center(ancho))
        return "\n".join(lineas)

    def mostrar_ticket(self, id_venta):
        venta = self.c.execute("SELECT * FROM ventas WHERE id_venta = ?",
                               (id_venta,)).fetchone()
        if not venta:
            messagebox.showwarning("Ticket", "No se encontro la venta.", parent=self.root)
            return
        detalles = self.c.execute("""SELECT d.cantidad, d.precio_unitario, d.subtotal,
                d.codigo_producto,
                COALESCE(d.descripcion_item, pr.nombre, p.nombre, d.codigo_producto) AS nombre
            FROM detalle_ventas d
            LEFT JOIN productos p ON p.codigo_barras = d.codigo_producto
            LEFT JOIN promos pr ON pr.codigo_promo = d.codigo_producto
            WHERE d.id_venta = ? ORDER BY d.id_detalle""", (id_venta,)).fetchall()
        texto = self.formatear_ticket(venta, detalles)
        DialogoTicket(self.root, texto, f"Ticket #{id_venta}")

    # ------------------------------------------------------------------
    # PRODUCTOS (ADMIN: COSTO + MARGEN EN TIEMPO REAL Y EN TABLA)
    # ------------------------------------------------------------------
    def setup_productos(self):
        cont = tk.Frame(self.frame_productos, bg=BG)
        cont.pack(fill="both", expand=True, padx=20, pady=16)
        cont.columnconfigure(0, weight=0, minsize=345)
        cont.columnconfigure(1, weight=1)
        cont.rowconfigure(0, weight=1)

        form_card = self.tarjeta(cont)
        form_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        cabecera = tk.Frame(form_card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=18, pady=(14, 0))
        tk.Label(cabecera, text="Datos del producto", font=(FONT, 13, "bold"),
                 bg=CARD, fg=TEXT).pack(anchor="w")
        self.lbl_modo_form = tk.Label(cabecera, text="Nuevo producto", font=(FONT, 9),
                                      bg=CARD, fg=MUTED)
        self.lbl_modo_form.pack(anchor="w", pady=(2, 0))

        cuerpo = tk.Frame(form_card, bg=CARD)

        self.var_inv_codigo = tk.StringVar()
        self.var_inv_nombre = tk.StringVar()
        self.var_inv_categoria = tk.StringVar(value="General")
        self.var_inv_precio = tk.StringVar()
        self.var_inv_costo = tk.StringVar()
        self.var_inv_stock = tk.StringVar()
        self.var_inv_stock_minimo = tk.StringVar(value="5")
        self.var_inv_vender_hasta = tk.StringVar()

        self.entry_codigo = self.campo_form(cuerpo, "Código de barras *",
                                            self.var_inv_codigo)
        self.entry_codigo.bind("<Return>", self.buscar_producto_codigo)
        self.entry_nombre = self.campo_form(cuerpo, "Nombre del producto *",
                                            self.var_inv_nombre)
        self.entry_nombre.bind("<Return>", lambda e: self.entry_precio.focus_set())

        tk.Label(cuerpo, text="Categoría", font=(FONT, 8, "bold"),
                 bg=CARD, fg=MUTED).pack(anchor="w", pady=(8, 2))
        fila_cat = tk.Frame(cuerpo, bg=CARD)
        fila_cat.pack(fill=tk.X)
        self.combo_categoria = ttk.Combobox(fila_cat, textvariable=self.var_inv_categoria,
                                            values=["General"], font=(FONT, 11))
        self.combo_categoria.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(fila_cat, text="🗑", style="Mini.TButton",
                   command=self.eliminar_categoria).pack(side=tk.LEFT, padx=(6, 0))

        fila_precios = tk.Frame(cuerpo, bg=CARD)
        fila_precios.pack(fill=tk.X, pady=(8, 0))
        col_precio = tk.Frame(fila_precios, bg=CARD)
        col_precio.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        col_costo = tk.Frame(fila_precios, bg=CARD)
        col_costo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        self.entry_precio = self.campo_form(col_precio, "Precio de venta *",
                                            self.var_inv_precio)
        self.entry_precio.bind("<Return>", lambda e: self.entry_costo.focus_set())
        self.entry_costo = self.campo_form(col_costo, "Precio de costo",
                                           self.var_inv_costo)
        self.entry_costo.bind("<Return>", lambda e: self.entry_stock.focus_set())

        panel_margen = tk.Frame(cuerpo, bg=STRIPE, highlightbackground=BORDER,
                                highlightthickness=1)
        panel_margen.pack(fill=tk.X, pady=(8, 0))
        self.lbl_margen_preview = tk.Label(
            panel_margen,
            text="Margen estimado: $ 0,00 (0,0%)",
            font=(FONT, 9, "bold"),
            bg=STRIPE,
            fg=MUTED,
            anchor="w",
            padx=10,
            pady=6,
        )
        self.lbl_margen_preview.pack(fill=tk.X)
        self.var_inv_precio.trace_add("write", self._actualizar_preview_margen)
        self.var_inv_costo.trace_add("write", self._actualizar_preview_margen)

        fila_stock = tk.Frame(cuerpo, bg=CARD)
        fila_stock.pack(fill=tk.X, pady=(8, 0))
        col_stock = tk.Frame(fila_stock, bg=CARD)
        col_stock.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        col_minimo = tk.Frame(fila_stock, bg=CARD)
        col_minimo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        self.entry_stock = self.campo_form(col_stock, "Stock actual *",
                                           self.var_inv_stock)
        self.entry_stock.bind("<Return>", lambda e: self.entry_stock_minimo.focus_set())
        self.entry_stock_minimo = self.campo_form(col_minimo, "Stock mínimo (alerta)",
                                                  self.var_inv_stock_minimo)
        self.entry_stock_minimo.bind("<Return>", lambda e: self.entry_vender_hasta.focus_set())
        self.entry_vender_hasta = self.campo_form(
            cuerpo, "Vender hasta (dd/mm/aaaa · opcional)", self.var_inv_vender_hasta)
        self.entry_vender_hasta.bind("<Return>", lambda e: self.guardar_producto())

        botones = tk.Frame(form_card, bg=CARD)
        botones.pack(fill=tk.X, side=tk.BOTTOM, padx=18, pady=(0, 14))
        ttk.Button(botones, text="GUARDAR PRODUCTO  (Ctrl+S)", style="Success.TButton",
                   command=self.guardar_producto).pack(fill=tk.X)
        fila = tk.Frame(botones, bg=CARD)
        fila.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(fila, text="Limpiar", style="Ghost.TButton",
                   command=self.limpiar_form_inv).pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.btn_estado_producto = ttk.Button(fila, text="Desactivar", style="Danger.TButton",
                                              command=self.cambiar_estado_producto)
        self.btn_estado_producto.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0))
        cuerpo.pack(fill=tk.BOTH, expand=True, padx=18, pady=(8, 12))

        lista_card = self.tarjeta(cont)
        lista_card.grid(row=0, column=1, sticky="nsew")
        cabecera = tk.Frame(lista_card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=16, pady=(14, 8))
        tk.Label(cabecera, text="Inventario", font=(FONT, 13, "bold"),
                 bg=CARD, fg=TEXT).pack(side=tk.LEFT)
        self.lbl_inv_resumen = tk.Label(cabecera, text="", font=(FONT, 9),
                                        bg=CARD, fg=MUTED)
        self.lbl_inv_resumen.pack(side=tk.RIGHT)

        toolbar = tk.Frame(lista_card, bg=CARD)
        toolbar.pack(fill=tk.X, padx=16, pady=(0, 6))
        tk.Label(toolbar, text="Buscar:", font=(FONT, 9), bg=CARD,
                 fg=MUTED).pack(side=tk.LEFT, padx=(0, 6))
        self.var_busqueda = tk.StringVar()
        self.entry_busqueda = ttk.Entry(toolbar, textvariable=self.var_busqueda,
                                        font=(FONT, 10))
        self.entry_busqueda.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.entry_busqueda.bind("<Return>", lambda e: self.refrescar_productos())
        self.var_busqueda.trace_add("write", lambda *a: self.refrescar_productos())
        ttk.Button(toolbar, text="Ver todos", style="Ghost.TButton",
                   command=self.limpiar_busqueda_inv).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(toolbar, text="Importar", style="Accent.TButton",
                   command=self.importar_inventario).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(toolbar, text="Exportar", style="Ghost.TButton",
                   command=self.exportar_inventario_csv).pack(side=tk.RIGHT, padx=(8, 0))

        filtros = tk.Frame(lista_card, bg=CARD)
        filtros.pack(fill=tk.X, padx=16, pady=(0, 8))
        tk.Label(filtros, text="Categoría:", font=(FONT, 9), bg=CARD,
                 fg=MUTED).pack(side=tk.LEFT)
        self.var_categoria_filtro = tk.StringVar(value="Todas")
        self.combo_filtro_categoria = ttk.Combobox(
            filtros, textvariable=self.var_categoria_filtro, values=["Todas"],
            font=(FONT, 9), width=18, state="readonly")
        self.combo_filtro_categoria.pack(side=tk.LEFT, padx=(6, 14))
        self.combo_filtro_categoria.bind(
            "<<ComboboxSelected>>", lambda e: self.refrescar_productos())
        self.var_solo_bajo = tk.BooleanVar(value=False)
        ttk.Checkbutton(filtros, text="Solo stock bajo", variable=self.var_solo_bajo,
                        style="Card.TCheckbutton",
                        command=self.refrescar_productos).pack(side=tk.LEFT)
        self.var_mostrar_inactivos = tk.BooleanVar(value=False)
        ttk.Checkbutton(filtros, text="Mostrar desactivados",
                        variable=self.var_mostrar_inactivos,
                        style="Card.TCheckbutton",
                        command=self.refrescar_productos).pack(side=tk.LEFT, padx=(14, 0))

        cuerpo_lista = tk.Frame(lista_card, bg=CARD)
        cuerpo_lista.pack(fill="both", expand=True, padx=12)
        cont_tree, self.tree_inv = self.crear_tree(
            cuerpo_lista,
            ("codigo", "nombre", "categoria", "costo", "precio", "margen", "stock", "minimo", "vence", "estado"),
            ("Código", "Producto", "Categoría", "Costo", "Venta", "Margen", "Stock", "Min.", "Vence", "Estado"),
            (80, 165, 85, 80, 80, 110, 50, 42, 82, 72),
            {"costo": "e", "precio": "e", "margen": "e", "stock": "center", "minimo": "center",
             "vence": "center", "estado": "center"},
            height=14, stretch_col="nombre")
        cont_tree.pack(fill="both", expand=True)
        self.tree_inv.bind("<<TreeviewSelect>>", self.seleccionar_producto)
        for col in ("codigo", "nombre", "categoria", "costo", "precio", "margen", "stock", "minimo", "vence", "estado"):
            self.tree_inv.heading(col, command=lambda c=col: self.ordenar_productos(c))

        pie = tk.Frame(lista_card, bg=CARD)
        pie.pack(fill=tk.X, padx=16, pady=8)
        tk.Label(pie, text="Doble clic o selecciona un producto para editarlo. Margen calculado sobre costo.",
                 font=(FONT, 8), bg=CARD, fg=MUTED).pack(side=tk.LEFT)

        self.refrescar_productos()

    def _actualizar_preview_margen(self, *args):
        try:
            precio = parsear_numero(self.var_inv_precio.get()) if self.var_inv_precio.get().strip() else 0.0
        except ValueError:
            precio = 0.0
        try:
            costo = parsear_numero(self.var_inv_costo.get()) if self.var_inv_costo.get().strip() else 0.0
        except ValueError:
            costo = 0.0

        ganancia, porcentaje = calcular_margen(precio, costo)
        pct_txt = f"{porcentaje:.1f}%".replace(".", ",")
        if precio <= 0 and costo <= 0:
            self.lbl_margen_preview.config(
                text="Margen estimado: $ 0,00 (0,0%)",
                fg=MUTED
            )
        elif ganancia < 0:
            self.lbl_margen_preview.config(
                text=f"Pérdida por unidad: {formato_moneda(ganancia)} ({pct_txt})",
                fg=DANGER
            )
        else:
            self.lbl_margen_preview.config(
                text=f"Ganancia: {formato_moneda(ganancia)} ({pct_txt})",
                fg=SUCCESS_DARK
            )

    def campo_form(self, padre, etiqueta, variable):
        tk.Label(padre, text=etiqueta, font=(FONT, 8, "bold"), bg=CARD,
                 fg=MUTED).pack(anchor="w", pady=(10, 2))
        entrada = ttk.Entry(padre, textvariable=variable, font=(FONT, 11))
        entrada.pack(fill=tk.X)
        return entrada

    def limpiar_busqueda_inv(self):
        self.var_busqueda.set("")
        self.var_categoria_filtro.set("Todas")
        self.var_solo_bajo.set(False)
        self.refrescar_productos()
        self.entry_busqueda.focus_set()

    def refrescar_productos(self):
        categorias = [f["categoria"] for f in self.c.execute(
            "SELECT DISTINCT categoria FROM productos ORDER BY categoria COLLATE NOCASE")]
        valores = ["Todas"] + [c for c in categorias if c]
        self.combo_filtro_categoria.config(values=valores)
        self.combo_categoria.config(values=[c for c in categorias if c] or ["General"])
        if self.var_categoria_filtro.get() not in valores:
            self.var_categoria_filtro.set("Todas")

        texto = self.var_busqueda.get().strip()
        categoria = self.var_categoria_filtro.get()
        condiciones = []
        parametros = []
        if not self.var_mostrar_inactivos.get():
            condiciones.append("activo = 1")
        if categoria and categoria != "Todas":
            condiciones.append("categoria = ?")
            parametros.append(categoria)
        if self.var_solo_bajo.get():
            condiciones.append("stock <= stock_minimo")
        if texto:
            condiciones.append("(nombre LIKE ? OR codigo_barras LIKE ? OR categoria LIKE ?)")
            parametros.extend([f"%{texto}%", f"%{texto}%", f"%{texto}%"])
        sql = "SELECT * FROM productos"
        if condiciones:
            sql += " WHERE " + " AND ".join(condiciones)
        sql += " ORDER BY nombre COLLATE NOCASE"
        filas = self.c.execute(sql, parametros).fetchall()
        self.inv_data = [dict(f) for f in filas]

        self.render_inventario()

        fila = self.c.execute("""SELECT COUNT(*) AS n,
                COALESCE(SUM(precio * stock), 0) AS valor_venta,
                COALESCE(SUM(costo * stock), 0) AS valor_costo
            FROM productos WHERE activo = 1""").fetchone()
        self.lbl_inv_resumen.config(
            text=f"{len(self.inv_data)} mostrados · {fila['n']} activos · "
                 f"Costo: {formato_moneda(fila['valor_costo'])} · Venta: {formato_moneda(fila['valor_venta'])}")

    def render_inventario(self):
        for item in self.tree_inv.get_children():
            self.tree_inv.delete(item)
        columna, reversa = self.inv_sort

        def clave(fila):
            if columna in ("precio", "costo", "stock", "stock_minimo"):
                return float(fila.get(columna) or 0)
            if columna == "margen":
                ganancia, _ = calcular_margen(fila.get("precio"), fila.get("costo"))
                return ganancia
            if columna == "vence":
                return str(fila.get("vender_hasta") or "9999-12-31")
            return str(fila.get(columna) or "").lower()

        datos = sorted(self.inv_data, key=clave, reverse=reversa)
        titulos = {"codigo": "Código", "nombre": "Producto", "categoria": "Categoría",
                   "costo": "Costo", "precio": "Venta", "margen": "Margen",
                   "stock": "Stock", "minimo": "Min.",
                   "vence": "Vence", "estado": "Estado"}
        for col, titulo in titulos.items():
            flecha = ""
            if col == columna:
                flecha = " ▼" if reversa else " ▲"
            self.tree_inv.heading(col, text=titulo + flecha)

        if not datos:
            self.tree_inv.insert("", tk.END,
                                 values=("", "No hay productos que coincidan", "", "", "", "", "", "", "", ""),
                                 tags=("vacio",))
            return

        for i, fila in enumerate(datos):
            stock = int(fila.get("stock") or 0)
            minimo = int(fila.get("stock_minimo") or 0)
            precio = float(fila.get("precio") or 0)
            costo = float(fila.get("costo") or 0)
            ganancia, porcentaje = calcular_margen(precio, costo)
            pct_txt = f"{porcentaje:.0f}%"
            margen_txt = f"{formato_moneda(ganancia)} ({pct_txt})"

            estado_v, fecha_v = estado_vencimiento(fila.get("vender_hasta"))
            if not int(fila.get("activo") or 0):
                tags = ("inactivo",)
                estado = "Inactivo"
            elif estado_v == "vencido":
                tags = ("agotado",)
                estado = "Vencido"
            elif stock <= 0:
                tags = ("agotado",)
                estado = "Agotado"
            elif estado_v == "por_vencer":
                tags = ("bajo",)
                estado = "Por vencer"
            elif stock <= minimo:
                tags = ("bajo",)
                estado = "Stock bajo"
            else:
                tags = ("par",) if i % 2 else ()
                estado = "Activo"
            self.tree_inv.insert("", tk.END, iid=str(fila["codigo_barras"]), values=(
                fila["codigo_barras"],
                fila["nombre"],
                fila.get("categoria") or "General",
                formato_moneda(costo),
                formato_moneda(precio),
                margen_txt,
                stock,
                minimo,
                fecha_v or "—",
                estado,
            ), tags=tags)

    def ordenar_productos(self, columna):
        if self.inv_sort[0] == columna:
            self.inv_sort = (columna, not self.inv_sort[1])
        else:
            self.inv_sort = (columna, False)
        self.render_inventario()

    def seleccionar_producto(self, event=None):
        sel = self.tree_inv.selection()
        if not sel:
            return
        fila = self.c.execute("SELECT * FROM productos WHERE codigo_barras = ?",
                              (sel[0],)).fetchone()
        if fila:
            self.cargar_producto_form(fila)

    def buscar_producto_codigo(self, event=None):
        codigo = self.var_inv_codigo.get().strip()
        if not codigo:
            return "break"
        fila = self.c.execute("SELECT * FROM productos WHERE codigo_barras = ?",
                              (codigo,)).fetchone()
        if fila:
            self.cargar_producto_form(fila)
            if not int(fila["activo"] or 0):
                self.set_status("Este producto está desactivado. Podés reactivarlo.", "warn")
        else:
            self.var_inv_nombre.set("")
            self.var_inv_precio.set("")
            self.var_inv_costo.set("")
            self.var_inv_stock.set("")
            self.var_inv_stock_minimo.set("5")
            self.var_inv_vender_hasta.set("")
            self.lbl_modo_form.config(text="Nuevo producto")
            self.btn_estado_producto.config(text="Desactivar", style="Danger.TButton")
            self.entry_nombre.focus_set()
        return "break"

    def cargar_producto_form(self, fila):
        self.var_inv_codigo.set(fila["codigo_barras"])
        self.var_inv_nombre.set(fila["nombre"])
        self.var_inv_categoria.set(fila["categoria"] or "General")
        self.var_inv_precio.set(str(fila["precio"] or 0).replace(".", ","))
        self.var_inv_costo.set(str(fila["costo"] or 0).replace(".", ","))
        self.var_inv_stock.set(str(fila["stock"] or 0))
        self.var_inv_stock_minimo.set(str(fila["stock_minimo"] or 0))
        _, fecha_v = estado_vencimiento(fila["vender_hasta"])
        self.var_inv_vender_hasta.set(fecha_v)
        if int(fila["activo"] or 0):
            self.lbl_modo_form.config(text=f"Editando: {fila['nombre']}")
            self.btn_estado_producto.config(text="Desactivar", style="Danger.TButton")
        else:
            self.lbl_modo_form.config(text=f"Desactivado: {fila['nombre']}")
            self.btn_estado_producto.config(text="Reactivar", style="Success.TButton")

    def guardar_producto(self):
        codigo = self.var_inv_codigo.get().strip()
        nombre = self.var_inv_nombre.get().strip()
        categoria = self.var_inv_categoria.get().strip() or "General"
        if not codigo or not nombre:
            messagebox.showwarning("Faltan datos",
                                   "El código de barras y el nombre son obligatorios.",
                                   parent=self.root)
            self.entry_codigo.focus_set()
            return "break"
        try:
            precio = parsear_numero(self.var_inv_precio.get())
            costo = parsear_numero(self.var_inv_costo.get()) \
                if self.var_inv_costo.get().strip() else 0.0
            stock = parsear_entero(self.var_inv_stock.get())
            minimo = parsear_entero(self.var_inv_stock_minimo.get()) \
                if self.var_inv_stock_minimo.get().strip() else 5
        except ValueError:
            messagebox.showerror("Datos inválidos",
                                 "Revisá los campos numéricos. Ejemplo: 1500 o 1500,50.",
                                 parent=self.root)
            return "break"
        if precio < 0 or costo < 0 or stock < 0 or minimo < 0:
            messagebox.showerror("Datos inválidos",
                                 "El precio, el costo y el stock no pueden ser negativos.",
                                 parent=self.root)
            return "break"

        vender_hasta_txt = self.var_inv_vender_hasta.get().strip()
        if vender_hasta_txt:
            try:
                vender_hasta_iso = parsear_fecha(vender_hasta_txt).isoformat()
            except ValueError:
                messagebox.showerror("Fecha inválida",
                                     "En «Vender hasta» usá el formato dd/mm/aaaa (ej: 20/12/2026) o dejalo vacío.",
                                     parent=self.root)
                self.entry_vender_hasta.focus_set()
                return "break"
        else:
            vender_hasta_iso = None

        previo = self.c.execute(
            """SELECT nombre, precio, costo, stock, categoria, stock_minimo, vender_hasta
               FROM productos WHERE codigo_barras = ?""",
            (codigo,),
        ).fetchone()

        try:
            with self.conn:
                self.c.execute("""INSERT INTO productos
                    (codigo_barras, nombre, precio, stock, costo, categoria, stock_minimo, activo, vender_hasta)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(codigo_barras) DO UPDATE SET
                        nombre = excluded.nombre,
                        precio = excluded.precio,
                        stock = excluded.stock,
                        costo = excluded.costo,
                        categoria = excluded.categoria,
                        stock_minimo = excluded.stock_minimo,
                        vender_hasta = excluded.vender_hasta""",
                    (codigo, nombre, precio, stock, costo, categoria, minimo, vender_hasta_iso))
        except Exception as error:
            messagebox.showerror("Error al guardar", str(error), parent=self.root)
            return "break"
        if previo is None:
            self.registrar_auditoria(
                "CREAR_PRODUCTO",
                f"{codigo} · {nombre}",
                f"Precio: {formato_moneda(precio)} | Costo: {formato_moneda(costo)} | Stock: {stock} | Cat: {categoria}",
            )
        else:
            cambios = []
            if previo["nombre"] != nombre:
                cambios.append(f"Nombre: {previo['nombre']} → {nombre}")
            if round(float(previo["precio"] or 0), 2) != round(float(precio), 2):
                cambios.append(f"Precio: {formato_moneda(previo['precio'])} → {formato_moneda(precio)}")
            if round(float(previo["costo"] or 0), 2) != round(float(costo), 2):
                cambios.append(f"Costo: {formato_moneda(previo['costo'])} → {formato_moneda(costo)}")
            if int(previo["stock"] or 0) != int(stock):
                cambios.append(f"Stock: {int(previo['stock'] or 0)} → {int(stock)}")
            if (previo["categoria"] or "General") != categoria:
                cambios.append(f"Categoría: {previo['categoria']} → {categoria}")
            if int(previo["stock_minimo"] or 0) != int(minimo):
                cambios.append(f"Mínimo: {int(previo['stock_minimo'] or 0)} → {int(minimo)}")
            if (previo["vender_hasta"] or None) != vender_hasta_iso:
                cambios.append(f"Vencimiento: {previo['vender_hasta'] or '—'} → {vender_hasta_iso or '—'}")
            if cambios:
                self.registrar_auditoria(
                    "EDITAR_PRODUCTO",
                    f"{codigo} · {nombre}",
                    " | ".join(cambios),
                )
        self._marcar_db_modificada()
        self.refrescar_productos()
        self.refrescar_promos()
        self.refrescar_inicio()
        self.set_status(f"Producto «{nombre}» guardado correctamente.", "ok")
        self.limpiar_form_inv()
        return "break"

    def limpiar_form_inv(self):
        for variable in (self.var_inv_codigo, self.var_inv_nombre, self.var_inv_precio,
                         self.var_inv_costo, self.var_inv_stock, self.var_inv_vender_hasta):
            variable.set("")
        self.var_inv_categoria.set("General")
        self.var_inv_stock_minimo.set("5")
        self.lbl_modo_form.config(text="Nuevo producto")
        self.btn_estado_producto.config(text="Desactivar", style="Danger.TButton")
        self.entry_codigo.focus_set()

    def cambiar_estado_producto(self):
        codigo = self.var_inv_codigo.get().strip()
        if not codigo:
            self.set_status("Seleccioná o carga un producto primero.", "warn")
            return
        fila = self.c.execute("SELECT * FROM productos WHERE codigo_barras = ?",
                              (codigo,)).fetchone()
        if not fila:
            messagebox.showwarning("Producto", "No se encontro el producto.", parent=self.root)
            return
        if int(fila["activo"] or 0):
            if not messagebox.askyesno(
                    "Desactivar producto",
                    f"¿Desactivar «{fila['nombre']}»?\n\n"
                    "No aparecera en Caja ni en la lista, pero se conserva en el historial de ventas.",
                    parent=self.root):
                return
            with self.conn:
                self.c.execute("UPDATE productos SET activo = 0 WHERE codigo_barras = ?",
                               (codigo,))
            self.registrar_auditoria("DESACTIVAR_PRODUCTO", f"{codigo} · {fila['nombre']}", "Producto desactivado")
            self._marcar_db_modificada()
            self.refrescar_productos()
            self.refrescar_promos()
            self.refrescar_inicio()
            self.limpiar_form_inv()
            self.set_status(f"Producto «{fila['nombre']}» desactivado.", "info")
        else:
            if not messagebox.askyesno("Reactivar producto",
                                       f"¿Reactivar «{fila['nombre']}»?",
                                       parent=self.root):
                return
            with self.conn:
                self.c.execute("UPDATE productos SET activo = 1 WHERE codigo_barras = ?",
                               (codigo,))
            self.registrar_auditoria("REACTIVAR_PRODUCTO", f"{codigo} · {fila['nombre']}", "Producto reactivado")
            self._marcar_db_modificada()
            self.refrescar_productos()
            self.refrescar_promos()
            self.refrescar_inicio()
            fila = self.c.execute("SELECT * FROM productos WHERE codigo_barras = ?",
                                  (codigo,)).fetchone()
            if fila:
                self.cargar_producto_form(fila)
            self.set_status(f"Producto «{codigo}» reactivado.", "ok")
    def eliminar_categoria(self):
        cat = self.var_inv_categoria.get().strip()
        if not cat or cat.lower() == "general":
            messagebox.showwarning("Categoría",
                                   "Seleccioná una categoría distinta de «General» para eliminar.",
                                   parent=self.root)
            return
        cantidad = self.c.execute(
            "SELECT COUNT(*) AS n FROM productos WHERE categoria = ?",
            (cat,)
        ).fetchone()["n"]
        if cantidad == 0:
            self.var_inv_categoria.set("General")
            self.refrescar_productos()
            return
        if not messagebox.askyesno(
                "Eliminar categoría",
                f"¿Eliminar la categoría «{cat}»?\n\n"
                f"Los {plural(cantidad, 'producto', 'productos')} que la tienen pasarán a «General».",
                parent=self.root):
            return
        with self.conn:
            self.c.execute("UPDATE productos SET categoria = 'General' WHERE categoria = ?",
                           (cat,))
        self.registrar_auditoria(
            "ELIMINAR_CATEGORIA",
            cat,
            f"{plural(cantidad, 'producto movido', 'productos movidos')} a General",
        )
        self._marcar_db_modificada()
        self.var_inv_categoria.set("General")
        self.refrescar_productos()
        self.set_status(f"Categoría «{cat}» eliminada. Productos movidos a General.", "ok")

    # ------------------------------------------------------------------
    # PROMOS (ARMADOR DE COMBOS + DESCUENTO AUTOMÁTICO DE STOCK)
    # ------------------------------------------------------------------
    def setup_promos(self):
        cont = tk.Frame(self.frame_promos, bg=BG)
        cont.pack(fill="both", expand=True, padx=20, pady=16)
        cont.columnconfigure(0, weight=0, minsize=430)
        cont.columnconfigure(1, weight=1)
        cont.rowconfigure(0, weight=1)

        # Panel izquierdo: Constructor de promo
        form_card = self.tarjeta(cont)
        form_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))

        cabecera = tk.Frame(form_card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=18, pady=(14, 0))
        tk.Label(cabecera, text="Armar Promo / Combo", font=(FONT, 13, "bold"),
                 bg=CARD, fg=TEXT).pack(anchor="w")
        self.lbl_modo_promo = tk.Label(cabecera, text="Nueva promo", font=(FONT, 9),
                                       bg=CARD, fg=MUTED)
        self.lbl_modo_promo.pack(anchor="w", pady=(2, 0))

        cuerpo = tk.Frame(form_card, bg=CARD)
        cuerpo.pack(fill="both", expand=True, padx=18, pady=(6, 8))

        self.var_promo_codigo = tk.StringVar()
        self.var_promo_nombre = tk.StringVar()
        self.var_promo_precio = tk.StringVar()
        self.var_promo_buscar_prod = tk.StringVar()

        fila_top = tk.Frame(cuerpo, bg=CARD)
        fila_top.pack(fill=tk.X)
        col_cod = tk.Frame(fila_top, bg=CARD)
        col_cod.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        col_nom = tk.Frame(fila_top, bg=CARD)
        col_nom.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))

        self.entry_promo_codigo = self.campo_form(col_cod, "Código promo (opcional)",
                                                  self.var_promo_codigo)
        self.entry_promo_nombre = self.campo_form(col_nom, "Nombre de la promo *",
                                                  self.var_promo_nombre)

        # Buscador / Selector para agregar productos al combo
        tk.Label(cuerpo, text="Agregar productos al combo", font=(FONT, 8, "bold"),
                 bg=CARD, fg=MUTED).pack(anchor="w", pady=(12, 2))
        fila_add = tk.Frame(cuerpo, bg=CARD)
        fila_add.pack(fill=tk.X)
        self.entry_promo_prod = ttk.Entry(fila_add, textvariable=self.var_promo_buscar_prod,
                                          font=(FONT, 10))
        self.entry_promo_prod.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.entry_promo_prod.bind("<Return>", lambda e: self.agregar_producto_a_promo())
        ttk.Button(fila_add, text="+ Agregar", style="Accent.TButton",
                   command=self.agregar_producto_a_promo).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(fila_add, text="Lista", style="Ghost.TButton",
                   command=self.elegir_producto_para_promo).pack(side=tk.LEFT, padx=(4, 0))

        # Tabla de ingredientes de la promo actual
        marco_items = tk.Frame(cuerpo, bg=CARD)
        marco_items.pack(fill="both", expand=True, pady=(8, 6))
        cont_t, self.tree_promo_items = self.crear_tree(
            marco_items,
            ("nombre", "cant", "subtotal"),
            ("Producto incluido", "Cant.", "Valor"),
            (210, 50, 95),
            {"cant": "center", "subtotal": "e"},
            height=6, stretch_col="nombre"
        )
        cont_t.pack(fill="both", expand=True)

        fila_cant_promo = tk.Frame(cuerpo, bg=CARD)
        fila_cant_promo.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(fila_cant_promo, text="+1 Unidad", style="Mini.TButton",
                   command=lambda: self.cambiar_cant_item_promo(1)).pack(side=tk.LEFT)
        ttk.Button(fila_cant_promo, text="-1 Unidad", style="Mini.TButton",
                   command=lambda: self.cambiar_cant_item_promo(-1)).pack(side=tk.LEFT, padx=6)
        ttk.Button(fila_cant_promo, text="Quitar ítem", style="Mini.TButton",
                   command=self.quitar_item_promo).pack(side=tk.LEFT)

        # Precio final del combo y resumen de rentabilidad
        self.entry_promo_precio = self.campo_form(cuerpo, "Precio final de la promo *",
                                                  self.var_promo_precio)
        self.entry_promo_precio.bind("<Return>", lambda e: self.guardar_promo())
        self.var_promo_precio.trace_add("write", self._actualizar_preview_promo)

        panel_res = tk.Frame(cuerpo, bg=STRIPE, highlightbackground=BORDER, highlightthickness=1)
        panel_res.pack(fill=tk.X, pady=(8, 0))
        self.lbl_promo_resumen = tk.Label(
            panel_res,
            text="Precio individual: $ 0,00 · Costo: $ 0,00\nGanancia promo: $ 0,00 (0,0%)",
            font=(FONT, 9, "bold"),
            bg=STRIPE,
            fg=MUTED,
            justify="left",
            anchor="w",
            padx=10,
            pady=6,
        )
        self.lbl_promo_resumen.pack(fill=tk.X)

        botones = tk.Frame(form_card, bg=CARD)
        botones.pack(fill=tk.X, side=tk.BOTTOM, padx=18, pady=(4, 14))
        ttk.Button(botones, text="GUARDAR PROMO", style="Success.TButton",
                   command=self.guardar_promo).pack(fill=tk.X)
        fila_btn = tk.Frame(botones, bg=CARD)
        fila_btn.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(fila_btn, text="Nueva / Limpiar", style="Ghost.TButton",
                   command=self.limpiar_form_promo).pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.btn_eliminar_promo = ttk.Button(fila_btn, text="Eliminar promo", style="Danger.TButton",
                                             command=self.eliminar_promo)
        self.btn_eliminar_promo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 0))

        # Panel derecho: Listado de promos creadas
        lista_card = self.tarjeta(cont)
        lista_card.grid(row=0, column=1, sticky="nsew")
        cab_lista = tk.Frame(lista_card, bg=CARD)
        cab_lista.pack(fill=tk.X, padx=16, pady=(14, 8))
        tk.Label(cab_lista, text="Promos creadas", font=(FONT, 13, "bold"),
                 bg=CARD, fg=TEXT).pack(side=tk.LEFT)
        self.lbl_promos_count = tk.Label(cab_lista, text="", font=(FONT, 9),
                                         bg=CARD, fg=MUTED)
        self.lbl_promos_count.pack(side=tk.RIGHT)

        cuerpo_lista = tk.Frame(lista_card, bg=CARD)
        cuerpo_lista.pack(fill="both", expand=True, padx=12)
        cont_tp, self.tree_promos = self.crear_tree(
            cuerpo_lista,
            ("codigo", "nombre", "incluye", "individual", "precio", "margen", "disp"),
            ("Código", "Nombre Promo", "Productos incluidos", "Suma indiv.", "Precio Promo", "Ganancia", "Disp."),
            (95, 165, 220, 85, 95, 100, 55),
            {"individual": "e", "precio": "e", "margen": "e", "disp": "center"},
            height=14, stretch_col="incluye"
        )
        cont_tp.pack(fill="both", expand=True)
        self.tree_promos.bind("<<TreeviewSelect>>", self.seleccionar_promo)

        pie = tk.Frame(lista_card, bg=CARD)
        pie.pack(fill=tk.X, padx=16, pady=8)
        tk.Label(pie, text="Escribí 'promo' en Caja para ver y vender cualquiera de estas promos.",
                 font=(FONT, 8), bg=CARD, fg=MUTED).pack(side=tk.LEFT)

        self.refrescar_promos()

    def elegir_producto_para_promo(self):
        filas = self.c.execute(
            "SELECT * FROM productos WHERE activo = 1 ORDER BY nombre COLLATE NOCASE"
        ).fetchall()
        if not filas:
            messagebox.showinfo("Sin productos", "Primero cargá productos en el inventario.",
                                parent=self.root)
            return
        items = [{
            "codigo": p["codigo_barras"],
            "nombre": p["nombre"],
            "categoria": p["categoria"] or "General",
            "precio": float(p["precio"] or 0),
            "stock": int(p["stock"] or 0),
            "estado_v": estado_vencimiento(p["vender_hasta"])[0],
            "vence_txt": texto_vencimiento_caja(p["vender_hasta"]),
            "detalle": "",
            "es_promo": False,
        } for p in filas]
        dialogo = DialogoSeleccionProducto(self.root, items, "Elegir producto para la promo",
                                           solo_productos=True)
        self.root.wait_window(dialogo)
        if dialogo.resultado:
            prod = self.c.execute("SELECT * FROM productos WHERE codigo_barras = ?",
                                  (dialogo.resultado,)).fetchone()
            if prod:
                self._sumar_ingrediente_promo(prod)

    def agregar_producto_a_promo(self):
        texto = self.var_promo_buscar_prod.get().strip()
        if not texto:
            self.elegir_producto_para_promo()
            return

        exacto = self.c.execute(
            "SELECT * FROM productos WHERE codigo_barras = ? AND activo = 1",
            (texto,)
        ).fetchone()
        if exacto:
            self.var_promo_buscar_prod.set("")
            self._sumar_ingrediente_promo(exacto)
            return

        filas = self.c.execute(
            """SELECT * FROM productos
               WHERE activo = 1 AND (nombre LIKE ? OR codigo_barras LIKE ? OR categoria LIKE ?)
               ORDER BY nombre COLLATE NOCASE LIMIT 30""",
            (f"%{texto}%", f"%{texto}%", f"%{texto}%")
        ).fetchall()
        if len(filas) == 1:
            self.var_promo_buscar_prod.set("")
            self._sumar_ingrediente_promo(filas[0])
            return
        if len(filas) > 1:
            items = [{
                "codigo": p["codigo_barras"],
                "nombre": p["nombre"],
                "categoria": p["categoria"] or "General",
                "precio": float(p["precio"] or 0),
                "stock": int(p["stock"] or 0),
                "estado_v": estado_vencimiento(p["vender_hasta"])[0],
                "vence_txt": texto_vencimiento_caja(p["vender_hasta"]),
                "detalle": "",
                "es_promo": False,
            } for p in filas]
            dialogo = DialogoSeleccionProducto(self.root, items, "Elegir producto para la promo",
                                               solo_productos=True)
            self.root.wait_window(dialogo)
            if dialogo.resultado:
                prod = self.c.execute("SELECT * FROM productos WHERE codigo_barras = ?",
                                      (dialogo.resultado,)).fetchone()
                if prod:
                    self.var_promo_buscar_prod.set("")
                    self._sumar_ingrediente_promo(prod)
            return

        messagebox.showwarning("No encontrado",
                               f"No se encontró ningún producto activo con «{texto}».",
                               parent=self.root)

    def _sumar_ingrediente_promo(self, prod):
        codigo = prod["codigo_barras"]
        for item in self.promo_items:
            if item["codigo_producto"] == codigo:
                item["cantidad"] += 1
                break
        else:
            self.promo_items.append({
                "codigo_producto": codigo,
                "nombre": prod["nombre"],
                "precio": float(prod["precio"] or 0),
                "costo": float(prod["costo"] or 0),
                "cantidad": 1,
            })
        self._render_promo_items()

    def _render_promo_items(self):
        for item in self.tree_promo_items.get_children():
            self.tree_promo_items.delete(item)
        for i, it in enumerate(self.promo_items):
            sub = float(it["precio"]) * int(it["cantidad"])
            self.tree_promo_items.insert(
                "", tk.END, iid=it["codigo_producto"],
                values=(it["nombre"], it["cantidad"], formato_moneda(sub)),
                tags=("par",) if i % 2 else ()
            )
        if not self.promo_items:
            self.tree_promo_items.insert(
                "", tk.END,
                values=("Agregá productos arriba (ej: Vodka + Jugo)", "", ""),
                tags=("vacio",)
            )
        self._actualizar_preview_promo()

    def cambiar_cant_item_promo(self, delta):
        sel = self.tree_promo_items.selection()
        if not sel or sel[0] not in {it["codigo_producto"] for it in self.promo_items}:
            return
        cod = sel[0]
        for it in list(self.promo_items):
            if it["codigo_producto"] == cod:
                nueva = it["cantidad"] + delta
                if nueva <= 0:
                    self.promo_items.remove(it)
                else:
                    it["cantidad"] = nueva
                break
        self._render_promo_items()

    def quitar_item_promo(self):
        sel = self.tree_promo_items.selection()
        if not sel:
            return
        cod = sel[0]
        self.promo_items = [it for it in self.promo_items if it["codigo_producto"] != cod]
        self._render_promo_items()

    def _actualizar_preview_promo(self, *args):
        suma_indiv = sum(float(it["precio"]) * int(it["cantidad"]) for it in self.promo_items)
        costo_tot = sum(float(it["costo"]) * int(it["cantidad"]) for it in self.promo_items)
        try:
            precio_promo = parsear_numero(self.var_promo_precio.get()) if self.var_promo_precio.get().strip() else 0.0
        except ValueError:
            precio_promo = 0.0

        ganancia, pct = calcular_margen(precio_promo, costo_tot)
        pct_txt = f"{pct:.1f}%".replace(".", ",")
        ahorro = max(0.0, round(suma_indiv - precio_promo, 2)) if precio_promo > 0 else 0.0

        linea1 = f"Suma individual: {formato_moneda(suma_indiv)} · Costo combo: {formato_moneda(costo_tot)}"
        if precio_promo <= 0:
            linea2 = "Ganancia promo: $ 0,00 (0,0%)"
            color = MUTED
        elif ganancia < 0:
            linea2 = f"Pérdida en combo: {formato_moneda(ganancia)} ({pct_txt})"
            color = DANGER
        else:
            linea2 = f"Ganancia promo: {formato_moneda(ganancia)} ({pct_txt}) · Ahorro cliente: {formato_moneda(ahorro)}"
            color = SUCCESS_DARK

        self.lbl_promo_resumen.config(text=f"{linea1}\n{linea2}", fg=color)

    def guardar_promo(self):
        nombre = self.var_promo_nombre.get().strip()
        if not nombre:
            messagebox.showwarning("Faltan datos",
                                   "Ingresá un nombre para la promo (ej: Promo Vodka + Jugo).",
                                   parent=self.root)
            self.entry_promo_nombre.focus_set()
            return
        if not self.promo_items:
            messagebox.showwarning("Promo vacía",
                                   "Agregá al menos un producto dentro de la promo.",
                                   parent=self.root)
            self.entry_promo_prod.focus_set()
            return
        try:
            precio = parsear_numero(self.var_promo_precio.get())
        except ValueError:
            messagebox.showerror("Precio inválido",
                                 "Ingresá un precio válido para la promo.",
                                 parent=self.root)
            self.entry_promo_precio.focus_set()
            return
        if precio < 0:
            messagebox.showerror("Precio inválido", "El precio no puede ser negativo.",
                                 parent=self.root)
            return

        codigo = self.var_promo_codigo.get().strip()
        if not codigo:
            usados = {r["codigo_promo"] for r in self.c.execute("SELECT codigo_promo FROM promos")}
            usados.update(r["codigo_barras"] for r in self.c.execute("SELECT codigo_barras FROM productos"))
            codigo = generar_codigo_unico(nombre, usados, prefijo="PROMO-")

        promo_previa = self.c.execute(
            "SELECT nombre, precio, activo FROM promos WHERE codigo_promo = ?",
            (codigo,),
        ).fetchone()

        try:
            with self.conn:
                self.c.execute(
                    """INSERT INTO promos (codigo_promo, nombre, precio, activo)
                       VALUES (?, ?, ?, 1)
                       ON CONFLICT(codigo_promo) DO UPDATE SET
                           nombre = excluded.nombre,
                           precio = excluded.precio,
                           activo = 1""",
                    (codigo, nombre, round(precio, 2))
                )
                self.c.execute("DELETE FROM promo_items WHERE codigo_promo = ?", (codigo,))
                for it in self.promo_items:
                    self.c.execute(
                        """INSERT INTO promo_items (codigo_promo, codigo_producto, cantidad)
                           VALUES (?, ?, ?)""",
                        (codigo, it["codigo_producto"], int(it["cantidad"]))
                    )
        except Exception as error:
            messagebox.showerror("Error al guardar promo", str(error), parent=self.root)
            return

        accion_promo = "EDITAR_PROMO" if (promo_previa and int(promo_previa["activo"] or 0) == 1) else "CREAR_PROMO"
        self.registrar_auditoria(
            accion_promo,
            f"{codigo} · {nombre}",
            f"Precio: {formato_moneda(precio)} | {plural(len(self.promo_items), 'producto', 'productos')}",
        )
        self._marcar_db_modificada()
        self.refrescar_promos()
        self.limpiar_form_promo()
        self.set_status(f"Promo «{nombre}» guardada ({codigo}).", "ok")

    def limpiar_form_promo(self):
        self.var_promo_codigo.set("")
        self.var_promo_nombre.set("")
        self.var_promo_precio.set("")
        self.var_promo_buscar_prod.set("")
        self.promo_items = []
        self.lbl_modo_promo.config(text="Nueva promo")
        self._render_promo_items()
        self.entry_promo_nombre.focus_set()

    def refrescar_promos(self):
        filas = self.c.execute(
            "SELECT codigo_promo FROM promos WHERE activo = 1 ORDER BY nombre COLLATE NOCASE"
        ).fetchall()
        self.promos_data = []
        for row in filas:
            info = self._obtener_info_promo(row["codigo_promo"])
            if info:
                self.promos_data.append(info)

        for item in self.tree_promos.get_children():
            self.tree_promos.delete(item)

        if not self.promos_data:
            self.tree_promos.insert(
                "", tk.END,
                values=("", "Todavía no hay promos armadas", "", "", "", "", ""),
                tags=("vacio",)
            )
            self.lbl_promos_count.config(text="0 promos activas")
            return

        for i, pr in enumerate(self.promos_data):
            disp = int(pr["stock"] or 0)
            ganancia, pct = calcular_margen(pr["precio"], pr["costo_total"])
            margen_txt = f"{formato_moneda(ganancia)} ({pct:.0f}%)"
            if pr["estado_v"] == "vencido" or disp <= 0:
                tags = ("agotado",)
            elif pr["estado_v"] == "por_vencer":
                tags = ("bajo",)
            else:
                tags = ("promo",) if i % 2 == 0 else ("par",)

            self.tree_promos.insert(
                "", tk.END, iid=pr["codigo"],
                values=(
                    pr["codigo"],
                    pr["nombre"],
                    pr["detalle"],
                    formato_moneda(pr["precio_individual"]),
                    formato_moneda(pr["precio"]),
                    margen_txt,
                    disp,
                ),
                tags=tags
            )
        self.lbl_promos_count.config(text=plural(len(self.promos_data), "promo activa", "promos activas"))

    def seleccionar_promo(self, event=None):
        sel = self.tree_promos.selection()
        if not sel:
            return
        info = self._obtener_info_promo(sel[0])
        if not info:
            return
        self.var_promo_codigo.set(info["codigo"])
        self.var_promo_nombre.set(info["nombre"])
        self.var_promo_precio.set(str(info["precio"]).replace(".", ","))
        self.lbl_modo_promo.config(text=f"Editando promo: {info['nombre']}")
        self.promo_items = [{
            "codigo_producto": c["codigo_producto"],
            "nombre": c["nombre"] or c["codigo_producto"],
            "precio": float(c["precio"] or 0),
            "costo": float(c["costo"] or 0),
            "cantidad": int(c["cantidad"] or 1),
        } for c in info["componentes"]]
        self._render_promo_items()

    def eliminar_promo(self):
        codigo = self.var_promo_codigo.get().strip()
        if not codigo:
            self.set_status("Seleccioná una promo de la lista para eliminar.", "warn")
            return
        fila = self.c.execute("SELECT nombre FROM promos WHERE codigo_promo = ?",
                              (codigo,)).fetchone()
        if not fila:
            return
        if not messagebox.askyesno(
                "Eliminar promo",
                f"¿Eliminar la promo «{fila['nombre']}»?\n\nLos productos individuales no se borran.",
                parent=self.root):
            return
        with self.conn:
            self.c.execute("UPDATE promos SET activo = 0 WHERE codigo_promo = ?", (codigo,))
        self.registrar_auditoria("ELIMINAR_PROMO", f"{codigo} · {fila['nombre']}", "Promo desactivada")
        self._marcar_db_modificada()
        self.refrescar_promos()
        self.limpiar_form_promo()
        self.set_status(f"Promo «{fila['nombre']}» eliminada.", "info")

    # ------------------------------------------------------------------
    # ENVASES Y SEÑAS
    # ------------------------------------------------------------------
    def setup_envases(self):
        cont = tk.Frame(self.frame_envases, bg=BG)
        cont.pack(fill="both", expand=True, padx=20, pady=16)

        tarjetas = tk.Frame(cont, bg=BG)
        tarjetas.pack(fill=tk.X, pady=(0, 12))
        for i in range(3):
            tarjetas.columnconfigure(i, weight=1, uniform="envases")
        definiciones = (
            ("senias", "Señas en poder", "💵", PRIMARY),
            ("envases", "Envases entregados", "🍾", WARNING),
            ("pendientes", "Registros pendientes", "📋", PRIMARY),
        )
        self.cards_envases = {}
        for i, (clave, titulo, icono, color) in enumerate(definiciones):
            card, valor, sub = self.stat_card(tarjetas, titulo, icono, color)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 6, 0))
            self.cards_envases[clave] = (valor, sub)

        cuerpo = tk.Frame(cont, bg=BG)
        cuerpo.pack(fill="both", expand=True)
        cuerpo.columnconfigure(0, weight=0, minsize=345)
        cuerpo.columnconfigure(1, weight=1)
        cuerpo.rowconfigure(0, weight=1)

        form_card = self.tarjeta(cuerpo)
        form_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        cabecera = tk.Frame(form_card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=18, pady=(14, 0))
        tk.Label(cabecera, text="Envases y señas", font=(FONT, 13, "bold"),
                 bg=CARD, fg=TEXT).pack(anchor="w")
        self.lbl_env_modo = tk.Label(cabecera, text="Nuevo registro", font=(FONT, 9),
                                     bg=CARD, fg=MUTED)
        self.lbl_env_modo.pack(anchor="w", pady=(2, 0))

        self.var_env_nombre = tk.StringVar()
        self.var_env_telefono = tk.StringVar()
        self.var_env_tipo = tk.StringVar()
        self.var_env_cantidad = tk.StringVar(value="1")
        self.var_env_senia = tk.StringVar()
        self.var_env_nota = tk.StringVar()
        self.env_editando = None

        cuerpo_form = tk.Frame(form_card, bg=CARD)
        self.entry_env_nombre = self.campo_form(cuerpo_form, "Nombre del cliente *",
                                                self.var_env_nombre)
        self.entry_env_nombre.bind("<Return>", lambda e: self.entry_env_telefono.focus_set())
        self.entry_env_telefono = self.campo_form(cuerpo_form, "Teléfono",
                                                  self.var_env_telefono)
        self.entry_env_telefono.bind("<Return>", lambda e: self.combo_env_tipo.focus_set())

        tk.Label(cuerpo_form, text="Tipo de envase *", font=(FONT, 8, "bold"),
                 bg=CARD, fg=MUTED).pack(anchor="w", pady=(10, 2))
        self.combo_env_tipo = ttk.Combobox(
            cuerpo_form, textvariable=self.var_env_tipo, font=(FONT, 11),
            values=["Envases de cerveza", "Envases de gaseosa", "Cajón de cerveza",
                    "Cajón de gaseosa", "Bidón", "Otro"])
        self.combo_env_tipo.pack(fill=tk.X)
        self.combo_env_tipo.bind("<Return>", lambda e: self.entry_env_cantidad.focus_set())

        fila_numeros = tk.Frame(cuerpo_form, bg=CARD)
        fila_numeros.pack(fill=tk.X)
        col_cantidad = tk.Frame(fila_numeros, bg=CARD)
        col_cantidad.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        col_senia = tk.Frame(fila_numeros, bg=CARD)
        col_senia.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        self.entry_env_cantidad = self.campo_form(col_cantidad, "Cantidad *",
                                                  self.var_env_cantidad)
        self.entry_env_cantidad.bind("<Return>", lambda e: self.entry_env_senia.focus_set())
        self.entry_env_senia = self.campo_form(col_senia, "Seña dejada ($)",
                                               self.var_env_senia)
        self.entry_env_senia.bind("<Return>", lambda e: self.entry_env_nota.focus_set())
        self.entry_env_nota = self.campo_form(cuerpo_form, "Nota (opcional)",
                                              self.var_env_nota)
        self.entry_env_nota.bind("<Return>", lambda e: self.guardar_envase())

        botones = tk.Frame(form_card, bg=CARD)
        botones.pack(fill=tk.X, side=tk.BOTTOM, padx=18, pady=(0, 14))
        self.btn_env_guardar = ttk.Button(botones, text="REGISTRAR SEÑA",
                                          style="Success.TButton",
                                          command=self.guardar_envase)
        self.btn_env_guardar.pack(fill=tk.X)
        ttk.Button(botones, text="Limpiar", style="Ghost.TButton",
                   command=self.limpiar_form_envase).pack(fill=tk.X, pady=(8, 0))
        cuerpo_form.pack(fill=tk.BOTH, expand=True, padx=18, pady=(6, 10))

        lista_card = self.tarjeta(cuerpo)
        lista_card.grid(row=0, column=1, sticky="nsew")
        cabecera = tk.Frame(lista_card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=16, pady=(14, 8))
        tk.Label(cabecera, text="Envases entregados", font=(FONT, 13, "bold"),
                 bg=CARD, fg=TEXT).pack(side=tk.LEFT)
        self.lbl_env_resumen = tk.Label(cabecera, text="", font=(FONT, 9),
                                        bg=CARD, fg=MUTED)
        self.lbl_env_resumen.pack(side=tk.RIGHT)

        toolbar = tk.Frame(lista_card, bg=CARD)
        toolbar.pack(fill=tk.X, padx=16, pady=(0, 8))
        tk.Label(toolbar, text="Buscar:", font=(FONT, 9), bg=CARD,
                 fg=MUTED).pack(side=tk.LEFT, padx=(0, 6))
        self.var_env_busqueda = tk.StringVar()
        self.entry_env_busqueda = ttk.Entry(toolbar, textvariable=self.var_env_busqueda,
                                            font=(FONT, 10))
        self.entry_env_busqueda.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.var_env_busqueda.trace_add("write", lambda *a: self.refrescar_envases())
        tk.Label(toolbar, text="Ver:", font=(FONT, 9), bg=CARD,
                 fg=MUTED).pack(side=tk.LEFT, padx=(10, 6))
        self.var_env_filtro = tk.StringVar(value="Pendientes")
        combo_filtro = ttk.Combobox(toolbar, textvariable=self.var_env_filtro,
                                    values=["Pendientes", "Devueltos", "Todos"],
                                    state="readonly", width=11, font=(FONT, 9))
        combo_filtro.pack(side=tk.LEFT)
        combo_filtro.bind("<<ComboboxSelected>>", lambda e: self.refrescar_envases())

        contenedor, self.tree_envases = self.crear_tree(
            lista_card,
            ("cliente", "telefono", "envase", "cantidad", "senia", "fecha", "estado"),
            ("Cliente", "Teléfono", "Envase", "Cant.", "Seña", "Fecha", "Estado"),
            (150, 110, 150, 55, 95, 110, 130),
            anchors={"cantidad": "center", "senia": "e"},
            height=14, stretch_col="cliente")
        contenedor.pack(fill="both", expand=True, padx=14, pady=(0, 6))
        self.tree_envases.tag_configure("devuelto", background=INACTIVE_BG,
                                        foreground=INACTIVE_FG)
        self.tree_envases.bind("<<TreeviewSelect>>",
                               lambda e: self._actualizar_botones_envases())
        self.tree_envases.bind("<Double-1>", lambda e: self.devolver_envase())

        acciones = tk.Frame(lista_card, bg=CARD)
        acciones.pack(fill=tk.X, padx=16, pady=(0, 14))
        self.btn_env_devolver = ttk.Button(
            acciones, text="DEVOLVER SEÑA", style="Success.TButton",
            state="disabled", command=self.devolver_envase)
        self.btn_env_devolver.pack(side=tk.LEFT)
        self.btn_env_editar = ttk.Button(acciones, text="Editar", style="Ghost.TButton",
                                         state="disabled", command=self.editar_envase)
        self.btn_env_editar.pack(side=tk.LEFT, padx=6)
        self.btn_env_eliminar = ttk.Button(acciones, text="Eliminar", style="Ghost.TButton",
                                           state="disabled", command=self.eliminar_envase)
        self.btn_env_eliminar.pack(side=tk.LEFT)

    def refrescar_envases(self):
        if not hasattr(self, "tree_envases"):
            return
        filas = [dict(f) for f in self.c.execute(
            """SELECT * FROM envases
               ORDER BY CASE estado WHEN 'pendiente' THEN 0 ELSE 1 END,
                        fecha_alta DESC, id DESC""").fetchall()]

        pendientes = [f for f in filas if f["estado"] == "pendiente"]
        total_senia = sum(float(f["senia"] or 0) for f in pendientes)
        total_envases = sum(int(f["cantidad"] or 0) for f in pendientes)

        self.cards_envases["senias"][0].config(text=formato_moneda(total_senia))
        self.cards_envases["senias"][1].config(
            text=plural(len(pendientes), "registro pendiente", "registros pendientes")
            if pendientes else "Nada en poder")
        self.cards_envases["envases"][0].config(text=str(total_envases))
        self.cards_envases["envases"][1].config(
            text="esperando devolución" if total_envases else "sin envases entregados")
        self.cards_envases["pendientes"][0].config(text=str(len(pendientes)))
        self.cards_envases["pendientes"][1].config(
            text="esperando devolución" if pendientes else "todo devuelto")

        texto = normalizar_texto(self.var_env_busqueda.get())
        filtro = self.var_env_filtro.get()
        visibles = []
        for fila in filas:
            if filtro == "Pendientes" and fila["estado"] != "pendiente":
                continue
            if filtro == "Devueltos" and fila["estado"] != "devuelto":
                continue
            if texto:
                buscable = normalizar_texto(
                    f"{fila['nombre']} {fila['telefono']} "
                    f"{fila['tipo_envase']} {fila['nota']}")
                if texto not in buscable:
                    continue
            visibles.append(fila)

        self.tree_envases.delete(*self.tree_envases.get_children())
        for i, fila in enumerate(visibles):
            if fila["estado"] == "devuelto":
                tags = ("devuelto",)
                estado = "Devuelto"
                if fila["fecha_devolucion"]:
                    estado += f" {fecha_corta(fila['fecha_devolucion'])}"
            else:
                tags = ("par",) if i % 2 else ()
                estado = "Pendiente"
            self.tree_envases.insert(
                "", "end", iid=str(fila["id"]),
                values=(fila["nombre"], fila["telefono"] or "—", fila["tipo_envase"],
                        int(fila["cantidad"] or 0), formato_moneda(fila["senia"]),
                        fecha_corta(fila["fecha_alta"]), estado),
                tags=tags)

        self.lbl_env_resumen.config(
            text=f"{len(visibles)} de {len(filas)} · {formato_moneda(total_senia)} en señas")
        self._actualizar_botones_envases()

    def _envase_seleccionado(self):
        seleccion = self.tree_envases.selection()
        if not seleccion:
            return None
        return self.c.execute("SELECT * FROM envases WHERE id = ?",
                              (int(seleccion[0]),)).fetchone()

    def _actualizar_botones_envases(self):
        if not hasattr(self, "btn_env_devolver"):
            return
        fila = self._envase_seleccionado()
        hay = fila is not None
        self.btn_env_editar.config(state="normal" if hay else "disabled")
        self.btn_env_eliminar.config(state="normal" if hay else "disabled")
        pendiente = bool(hay and fila["estado"] == "pendiente")
        self.btn_env_devolver.config(state="normal" if pendiente else "disabled")

    def limpiar_form_envase(self):
        self.env_editando = None
        self.var_env_nombre.set("")
        self.var_env_telefono.set("")
        self.var_env_tipo.set("")
        self.var_env_cantidad.set("1")
        self.var_env_senia.set("")
        self.var_env_nota.set("")
        self.btn_env_guardar.config(text="REGISTRAR SEÑA")
        self.lbl_env_modo.config(text="Nuevo registro")
        if hasattr(self, "tree_envases"):
            for item in self.tree_envases.selection():
                self.tree_envases.selection_remove(item)
            self._actualizar_botones_envases()
        self.entry_env_nombre.focus_set()

    def guardar_envase(self):
        nombre = self.var_env_nombre.get().strip()
        telefono = self.var_env_telefono.get().strip()
        tipo = self.var_env_tipo.get().strip()
        nota = self.var_env_nota.get().strip()

        if not nombre:
            messagebox.showwarning("Falta el nombre",
                                   "Escribí el nombre del cliente.", parent=self.root)
            self.entry_env_nombre.focus_set()
            return
        if not tipo:
            messagebox.showwarning("Falta el envase",
                                   "Indicá qué tipo de envase se lleva el cliente.",
                                   parent=self.root)
            self.combo_env_tipo.focus_set()
            return
        try:
            cantidad = parsear_entero(self.var_env_cantidad.get() or "1")
        except (TypeError, ValueError):
            messagebox.showwarning("Cantidad inválida",
                                   "La cantidad de envases debe ser un número entero.",
                                   parent=self.root)
            self.entry_env_cantidad.focus_set()
            return
        if cantidad < 1:
            messagebox.showwarning("Cantidad inválida",
                                   "La cantidad de envases debe ser 1 o más.",
                                   parent=self.root)
            self.entry_env_cantidad.focus_set()
            return
        try:
            senia = parsear_numero(self.var_env_senia.get() or "0")
        except (TypeError, ValueError):
            messagebox.showwarning("Seña inválida",
                                   "Escribí la seña como número, por ejemplo 10000 o 10.000.",
                                   parent=self.root)
            self.entry_env_senia.focus_set()
            return
        if senia < 0:
            messagebox.showwarning("Seña inválida",
                                   "La seña no puede ser negativa.", parent=self.root)
            self.entry_env_senia.focus_set()
            return

        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        editando = self.env_editando is not None
        try:
            if not editando:
                self.c.execute(
                    """INSERT INTO envases (nombre, telefono, tipo_envase, cantidad,
                       senia, fecha_alta, estado, nota)
                       VALUES (?, ?, ?, ?, ?, ?, 'pendiente', ?)""",
                    (nombre, telefono, tipo, cantidad, round(senia, 2), ahora, nota))
            else:
                self.c.execute(
                    """UPDATE envases SET nombre = ?, telefono = ?, tipo_envase = ?,
                       cantidad = ?, senia = ?, nota = ? WHERE id = ?""",
                    (nombre, telefono, tipo, cantidad, round(senia, 2), nota,
                     self.env_editando))
            self.conn.commit()
        except Exception as error:
            self.conn.rollback()
            messagebox.showerror("No se pudo guardar",
                                 f"El registro no se guardó.\n\n{error}", parent=self.root)
            return

        detalle = f"{nombre} · {cantidad} × {tipo} · seña {formato_moneda(senia)}"
        self.registrar_auditoria(
            "EDITAR_ENVASE" if editando else "REGISTRAR_ENVASE", nombre, detalle)
        self._marcar_db_modificada()
        self.limpiar_form_envase()
        self.refrescar_envases()
        if editando:
            self.set_status("Registro actualizado.", "ok")
        else:
            self.set_status(
                f"Seña registrada: {nombre} · {formato_moneda(senia)} en poder.", "ok")

    def editar_envase(self):
        fila = self._envase_seleccionado()
        if not fila:
            self.set_status("Seleccioná un registro de la lista.", "warn")
            return
        self.env_editando = int(fila["id"])
        self.var_env_nombre.set(fila["nombre"])
        self.var_env_telefono.set(fila["telefono"] or "")
        self.var_env_tipo.set(fila["tipo_envase"])
        self.var_env_cantidad.set(str(fila["cantidad"]))
        self.var_env_senia.set(str(fila["senia"]).replace(".", ","))
        self.var_env_nota.set(fila["nota"] or "")
        self.btn_env_guardar.config(text="GUARDAR CAMBIOS")
        self.lbl_env_modo.config(text=f"Editando el registro #{fila['id']}")
        self.entry_env_nombre.focus_set()
        self.set_status(
            "Editando el registro. Guardá los cambios o tocá «Limpiar» para cancelar.",
            "info")

    def devolver_envase(self):
        fila = self._envase_seleccionado()
        if not fila:
            self.set_status("Seleccioná un registro para devolver la seña.", "warn")
            return
        if fila["estado"] != "pendiente":
            messagebox.showinfo("Ya devuelto",
                                "Ese registro ya tiene la seña devuelta.",
                                parent=self.root)
            return
        confirmacion = (
            f"¿Confirmás la devolución?\n\n"
            f"Cliente: {fila['nombre']}\n"
            f"Envases: {fila['cantidad']} × {fila['tipo_envase']}\n"
            f"Seña a devolver: {formato_moneda(fila['senia'])}")
        if not messagebox.askyesno("Devolver seña", confirmacion, parent=self.root):
            return
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            self.c.execute(
                "UPDATE envases SET estado = 'devuelto', fecha_devolucion = ? "
                "WHERE id = ?", (ahora, int(fila["id"])))
            self.conn.commit()
        except Exception as error:
            self.conn.rollback()
            messagebox.showerror("No se pudo registrar la devolución",
                                 str(error), parent=self.root)
            return
        self.registrar_auditoria(
            "DEVOLVER_ENVASE", fila["nombre"],
            f"{fila['cantidad']} × {fila['tipo_envase']} · "
            f"seña {formato_moneda(fila['senia'])}")
        self._marcar_db_modificada()
        if self.env_editando == int(fila["id"]):
            self.limpiar_form_envase()
        self.refrescar_envases()
        self.set_status(
            f"Devolución registrada: {formato_moneda(fila['senia'])} a {fila['nombre']}.",
            "ok")

    def eliminar_envase(self):
        fila = self._envase_seleccionado()
        if not fila:
            self.set_status("Seleccioná un registro para eliminar.", "warn")
            return
        estado = "pendiente" if fila["estado"] == "pendiente" else "devuelto"
        if not messagebox.askyesno(
                "Eliminar registro",
                f"¿Eliminar el registro de {fila['nombre']} ({estado})?\n\n"
                f"{fila['cantidad']} × {fila['tipo_envase']} · "
                f"{formato_moneda(fila['senia'])}\n\n"
                "Si estaba pendiente, la seña dejará de figurar en poder.",
                parent=self.root):
            return
        try:
            self.c.execute("DELETE FROM envases WHERE id = ?", (int(fila["id"]),))
            self.conn.commit()
        except Exception as error:
            self.conn.rollback()
            messagebox.showerror("No se pudo eliminar", str(error), parent=self.root)
            return
        self.registrar_auditoria("ELIMINAR_ENVASE", fila["nombre"],
                                 f"{fila['cantidad']} × {fila['tipo_envase']}")
        self._marcar_db_modificada()
        if self.env_editando == int(fila["id"]):
            self.limpiar_form_envase()
        self.refrescar_envases()
        self.set_status("Registro eliminado.", "info")

    # ------------------------------------------------------------------
    # CONTABILIDAD
    # ------------------------------------------------------------------
    def setup_conta(self):
        cont = tk.Frame(self.frame_conta, bg=BG)
        cont.pack(fill="both", expand=True, padx=20, pady=16)

        filtros = self.tarjeta(cont)
        filtros.pack(fill=tk.X, pady=(0, 12))
        fila1 = tk.Frame(filtros, bg=CARD)
        fila1.pack(fill=tk.X, padx=16, pady=(12, 6))
        tk.Label(fila1, text="Periodo:", font=(FONT, 9, "bold"),
                 bg=CARD, fg=MUTED).pack(side=tk.LEFT, padx=(0, 8))
        self.botones_periodo = {}
        for texto, periodo in (("Hoy", "hoy"), ("Ayer", "ayer"), ("Semana", "semana"),
                               ("Mes", "mes"), ("Año", "anio"), ("Todo", "todo")):
            boton = ttk.Button(fila1, text=texto, style="Ghost.TButton",
                               command=lambda p=periodo: self.filtrar_ventas(p))
            boton.pack(side=tk.LEFT, padx=3)
            self.botones_periodo[periodo] = boton
        ttk.Button(fila1, text="Exportar CSV", style="Accent.TButton",
                   command=self.exportar_ventas_csv).pack(side=tk.RIGHT)
        ttk.Button(fila1, text="Auditoría", style="Ghost.TButton",
                   command=self.ver_auditoria).pack(side=tk.RIGHT, padx=(0, 8))

        fila2 = tk.Frame(filtros, bg=CARD)
        fila2.pack(fill=tk.X, padx=16, pady=(0, 12))
        tk.Label(fila2, text="Rango personalizado:", font=(FONT, 9),
                 bg=CARD, fg=MUTED).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(fila2, text="Desde", font=(FONT, 8), bg=CARD,
                 fg=MUTED).pack(side=tk.LEFT)
        self.var_desde = tk.StringVar()
        ttk.Entry(fila2, textvariable=self.var_desde, width=11,
                  font=(FONT, 9)).pack(side=tk.LEFT, padx=(4, 8))
        tk.Label(fila2, text="Hasta", font=(FONT, 8), bg=CARD,
                 fg=MUTED).pack(side=tk.LEFT)
        self.var_hasta = tk.StringVar()
        ttk.Entry(fila2, textvariable=self.var_hasta, width=11,
                  font=(FONT, 9)).pack(side=tk.LEFT, padx=(4, 8))
        ttk.Button(fila2, text="Aplicar", style="Ghost.TButton",
                   command=self.aplicar_rango).pack(side=tk.LEFT)
        tk.Label(fila2, text="Formato: dd/mm/aaaa", font=(FONT, 8),
                 bg=CARD, fg=MUTED).pack(side=tk.LEFT, padx=(10, 0))
        self.lbl_conta_periodo = tk.Label(fila2, text="", font=(FONT, 9, "bold"),
                                          bg=CARD, fg=PRIMARY)
        self.lbl_conta_periodo.pack(side=tk.RIGHT)

        tarjetas = tk.Frame(cont, bg=BG)
        tarjetas.pack(fill=tk.X, pady=(0, 12))
        for i in range(5):
            tarjetas.columnconfigure(i, weight=1, uniform="conta")
        definiciones = (
            ("total", "Total vendido", "💰", PRIMARY),
            ("ventas", "Ventas", "🧾", PRIMARY),
            ("promedio", "Ticket promedio", "📊", PRIMARY),
            ("unidades", "Ítems vendidos", "📦", PRIMARY),
            ("ganancia", "Ganancia estimada", "📈", SUCCESS),
        )
        self.cards_conta = {}
        for i, (clave, titulo, icono, color) in enumerate(definiciones):
            card, valor, sub = self.stat_card(tarjetas, titulo, icono, color)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 5, 0))
            self.cards_conta[clave] = (valor, sub)

        cuerpo = tk.Frame(cont, bg=BG)
        cuerpo.pack(fill="both", expand=True)
        cuerpo.columnconfigure(0, weight=1)
        cuerpo.columnconfigure(1, weight=0, minsize=380)
        cuerpo.rowconfigure(0, weight=1)

        ventas_card = self.tarjeta(cuerpo)
        ventas_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        cabecera = tk.Frame(ventas_card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=16, pady=(12, 8))
        tk.Label(cabecera, text="Ventas del periodo", font=(FONT, 12, "bold"),
                 bg=CARD, fg=TEXT).pack(side=tk.LEFT)
        self.lbl_conta_count = tk.Label(cabecera, text="", font=(FONT, 9),
                                        bg=CARD, fg=MUTED)
        self.lbl_conta_count.pack(side=tk.RIGHT)
        cuerpo_ventas = tk.Frame(ventas_card, bg=CARD)
        cuerpo_ventas.pack(fill="both", expand=True, padx=12)
        cont_tree, self.tree_conta = self.crear_tree(
            cuerpo_ventas, ("id", "fecha", "metodo", "total"),
            ("Ticket", "Fecha y hora", "Método", "Total"),
            (65, 170, 120, 110), {"id": "center", "total": "e"},
            height=14, stretch_col="metodo")
        cont_tree.pack(fill="both", expand=True)
        self.tree_conta.bind("<<TreeviewSelect>>", self.cargar_detalle_seleccionado)
        self.tree_conta.bind("<Double-1>", lambda e: self.ver_ticket_conta())

        detalle_card = self.tarjeta(cuerpo)
        detalle_card.grid(row=0, column=1, sticky="nsew")
        cabecera = tk.Frame(detalle_card, bg=CARD)
        cabecera.pack(fill=tk.X, padx=16, pady=(12, 4))
        self.lbl_detalle_titulo = tk.Label(cabecera, text="Detalle de la venta",
                                            font=(FONT, 12, "bold"), bg=CARD, fg=TEXT)
        self.lbl_detalle_titulo.pack(anchor="w")
        self.lbl_detalle_info = tk.Label(cabecera, text="Seleccioná una venta de la lista.",
                                         font=(FONT, 9), bg=CARD, fg=MUTED)
        self.lbl_detalle_info.pack(anchor="w", pady=(2, 0))
        cuerpo_detalle = tk.Frame(detalle_card, bg=CARD)
        cont_tree, self.tree_detalle = self.crear_tree(
            cuerpo_detalle, ("cantidad", "nombre", "precio", "subtotal"),
            ("Cant.", "Producto / Promo", "Precio", "Subtotal"),
            (45, 145, 75, 85), {"cantidad": "center", "precio": "e", "subtotal": "e"},
            height=8, stretch_col="nombre")
        cont_tree.pack(fill="both", expand=True)

        totales = tk.Frame(detalle_card, bg=CARD)
        self.lbl_detalle_total = tk.Label(totales, text="", font=(FONT, 18, "bold"),
                                          bg=CARD, fg=PRIMARY)
        self.lbl_detalle_total.pack(anchor="w")
        self.lbl_detalle_pago = tk.Label(totales, text="", font=(FONT, 9),
                                         bg=CARD, fg=MUTED)
        self.lbl_detalle_pago.pack(anchor="w", pady=(2, 0))

        botones = tk.Frame(detalle_card, bg=CARD)
        botones.pack(fill=tk.X, side=tk.BOTTOM, padx=16, pady=(8, 14))
        totales.pack(fill=tk.X, side=tk.BOTTOM, padx=16, pady=(10, 4))
        self.btn_ver_ticket_conta = ttk.Button(botones, text="Ver ticket",
                                               style="Accent.TButton", state="disabled",
                                               command=self.ver_ticket_conta)
        self.btn_ver_ticket_conta.pack(side=tk.LEFT)
        self.btn_eliminar_venta = ttk.Button(botones, text="Eliminar venta",
                                             style="Danger.TButton", state="disabled",
                                             command=self.eliminar_venta)
        self.btn_eliminar_venta.pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(botones, text="Reiniciar historial", style="Ghost.TButton",
                   command=self.reiniciar_historial).pack(side=tk.RIGHT)
        cuerpo_detalle.pack(fill=tk.BOTH, expand=True, padx=12, pady=(8, 0))

        self.filtrar_ventas("hoy")

    def _where_periodo(self, periodo, desde=None, hasta=None):
        if periodo == "hoy":
            return "date(v.fecha) = date('now', 'localtime')", [], "Hoy"
        if periodo == "ayer":
            return "date(v.fecha) = date('now', 'localtime', '-1 day')", [], "Ayer"
        if periodo == "semana":
            return ("strftime('%Y-%W', v.fecha) = strftime('%Y-%W', 'now', 'localtime')",
                    [], "Esta semana")
        if periodo == "mes":
            return ("strftime('%Y-%m', v.fecha) = strftime('%Y-%m', 'now', 'localtime')",
                    [], "Este mes")
        if periodo == "anio":
            return ("strftime('%Y', v.fecha) = strftime('%Y', 'now', 'localtime')",
                    [], "Este año")
        if periodo == "rango" and desde and hasta:
            titulo = (f"Del {datetime.strptime(desde, '%Y-%m-%d'):%d/%m/%Y} "
                      f"al {datetime.strptime(hasta, '%Y-%m-%d'):%d/%m/%Y}")
            return "date(v.fecha) BETWEEN date(?) AND date(?)", [desde, hasta], titulo
        return "1 = 1", [], "Histórico"

    def filtrar_ventas(self, periodo=None, desde=None, hasta=None):
        periodo = periodo or self.periodo_actual
        self.periodo_actual = periodo
        self.rango_actual = (desde, hasta) if periodo == "rango" else None
        for clave, boton in self.botones_periodo.items():
            boton.config(style="Accent.TButton" if clave == periodo else "Ghost.TButton")
        where, parametros, titulo = self._where_periodo(periodo, desde, hasta)

        filas = self.c.execute(f"""SELECT v.id_venta, v.fecha, v.total, v.metodo_pago,
                v.pago_con, v.vuelto
            FROM ventas v WHERE {where}
            ORDER BY v.fecha DESC, v.id_venta DESC""", parametros).fetchall()
        self.conta_ventas = [dict(f) for f in filas]

        for item in self.tree_conta.get_children():
            self.tree_conta.delete(item)
        for i, v in enumerate(self.conta_ventas):
            self.tree_conta.insert("", tk.END, iid=str(v["id_venta"]), values=(
                v["id_venta"], fecha_legible(v["fecha"]),
                v["metodo_pago"] or "Efectivo", formato_moneda(v["total"])),
                tags=("par",) if i % 2 else ())

        total = sum(float(v["total"] or 0) for v in self.conta_ventas)
        cantidad = len(self.conta_ventas)
        fila = self.c.execute(f"""SELECT COALESCE(SUM(d.cantidad), 0) AS unidades,
                COALESCE(SUM((COALESCE(d.precio_unitario, 0) - COALESCE(d.costo_unitario, p.costo, 0))
                    * d.cantidad), 0) AS ganancia
            FROM detalle_ventas d
            JOIN ventas v ON v.id_venta = d.id_venta
            LEFT JOIN productos p ON p.codigo_barras = d.codigo_producto
            WHERE {where}""", parametros).fetchone()
        unidades = int(fila["unidades"] or 0)
        ganancia = float(fila["ganancia"] or 0)

        self.cards_conta["total"][0].config(text=formato_moneda(total))
        self.cards_conta["total"][1].config(text="en el periodo")
        self.cards_conta["ventas"][0].config(text=str(cantidad))
        self.cards_conta["ventas"][1].config(text="tickets registrados")
        self.cards_conta["promedio"][0].config(
            text=formato_moneda(total / cantidad if cantidad else 0))
        self.cards_conta["promedio"][1].config(text="por ticket")
        self.cards_conta["unidades"][0].config(text=str(unidades))
        self.cards_conta["unidades"][1].config(text="ítems vendidos")
        self.cards_conta["ganancia"][0].config(text=formato_moneda(ganancia))
        self.cards_conta["ganancia"][1].config(text="según costo cargado")
        self.lbl_conta_periodo.config(text=f"Mostrando: {titulo}")
        self.lbl_conta_count.config(text=plural(cantidad, "venta", "ventas"))

        hijos = self.tree_conta.get_children()
        if hijos:
            self.tree_conta.selection_set(hijos[0])
            self.tree_conta.focus(hijos[0])
            self.cargar_detalle_venta(int(hijos[0]))
        else:
            self.limpiar_detalle()

    def aplicar_rango(self):
        desde_txt = self.var_desde.get().strip()
        hasta_txt = self.var_hasta.get().strip()
        if not desde_txt or not hasta_txt:
            messagebox.showwarning("Rango incompleto",
                                   "Ingresá la fecha desde y hasta (dd/mm/aaaa).",
                                   parent=self.root)
            return
        try:
            desde = parsear_fecha(desde_txt)
            hasta = parsear_fecha(hasta_txt)
        except ValueError:
            messagebox.showerror("Fecha inválida",
                                 "Usa el formato dd/mm/aaaa. Por ejemplo: 01/12/2026.",
                                 parent=self.root)
            return
        if desde > hasta:
            desde, hasta = hasta, desde
        self.filtrar_ventas("rango", desde.isoformat(), hasta.isoformat())

    def cargar_detalle_seleccionado(self, event=None):
        sel = self.tree_conta.selection()
        if not sel:
            return
        try:
            self.cargar_detalle_venta(int(sel[0]))
        except ValueError:
            pass

    def cargar_detalle_venta(self, id_venta):
        venta = self.c.execute("SELECT * FROM ventas WHERE id_venta = ?",
                               (id_venta,)).fetchone()
        if not venta:
            self.limpiar_detalle()
            return
        detalles = self.c.execute("""SELECT d.cantidad, d.precio_unitario, d.subtotal,
                d.codigo_producto,
                COALESCE(d.descripcion_item, pr.nombre, p.nombre, d.codigo_producto) AS nombre
            FROM detalle_ventas d
            LEFT JOIN productos p ON p.codigo_barras = d.codigo_producto
            LEFT JOIN promos pr ON pr.codigo_promo = d.codigo_producto
            WHERE d.id_venta = ? ORDER BY d.id_detalle""", (id_venta,)).fetchall()
        for item in self.tree_detalle.get_children():
            self.tree_detalle.delete(item)
        for i, d in enumerate(detalles):
            self.tree_detalle.insert("", tk.END, values=(
                d["cantidad"], d["nombre"], formato_moneda(d["precio_unitario"]),
                formato_moneda(d["subtotal"])), tags=("par",) if i % 2 else ())
        self.lbl_detalle_titulo.config(text=f"Ticket #{venta['id_venta']}")
        self.lbl_detalle_info.config(
            text=f"{fecha_legible(venta['fecha'])} · {venta['metodo_pago'] or 'Efectivo'}")
        self.lbl_detalle_total.config(text=f"Total: {formato_moneda(venta['total'])}")
        if (venta["metodo_pago"] or "Efectivo") == "Efectivo":
            self.lbl_detalle_pago.config(
                text=f"Pago: {formato_moneda(venta['pago_con'])} · "
                     f"Vuelto: {formato_moneda(venta['vuelto'])}")
        else:
            self.lbl_detalle_pago.config(text=f"Pago: {venta['metodo_pago']}")
        self.btn_ver_ticket_conta.config(state="normal")
        self.btn_eliminar_venta.config(state="normal")

    def limpiar_detalle(self):
        for item in self.tree_detalle.get_children():
            self.tree_detalle.delete(item)
        self.lbl_detalle_titulo.config(text="Detalle de la venta")
        self.lbl_detalle_info.config(text="Seleccioná una venta de la lista.")
        self.lbl_detalle_total.config(text="")
        self.lbl_detalle_pago.config(text="")
        self.btn_ver_ticket_conta.config(state="disabled")
        self.btn_eliminar_venta.config(state="disabled")

    def ver_ticket_conta(self):
        sel = self.tree_conta.selection()
        if sel:
            self.mostrar_ticket(int(sel[0]))

    def eliminar_venta(self):
        if not self.verificar_admin():
            return
        sel = self.tree_conta.selection()
        if not sel:
            messagebox.showwarning("Atención", "Seleccioná una venta para eliminar.",
                                   parent=self.root)
            return
        id_venta = int(sel[0])
        venta = self.c.execute("SELECT * FROM ventas WHERE id_venta = ?",
                               (id_venta,)).fetchone()
        if not venta:
            return
        if not messagebox.askyesno(
                "Eliminar venta",
                f"¿Eliminar la venta #{id_venta} de {formato_moneda(venta['total'])}?\n\n"
                "Los productos volverán al stock.",
                parent=self.root):
            return
        self.crear_backup("antes_borrar_venta")
        items_eliminados = []
        try:
            with self.conn:
                detalles = self.c.execute("""SELECT d.codigo_producto, d.cantidad,
                        COALESCE(d.descripcion_item, pr.nombre, p.nombre, d.codigo_producto) AS nombre
                    FROM detalle_ventas d
                    LEFT JOIN productos p ON p.codigo_barras = d.codigo_producto
                    LEFT JOIN promos pr ON pr.codigo_promo = d.codigo_producto
                    WHERE d.id_venta = ?""", (id_venta,)).fetchall()
                for d in detalles:
                    cod = d["codigo_producto"]
                    cant = int(d["cantidad"] or 0)
                    items_eliminados.append(f"{cant}x {d['nombre']}")
                    # Verificar si era una promo para restaurar sus ingredientes
                    comps = self.c.execute(
                        "SELECT codigo_producto, cantidad FROM promo_items WHERE codigo_promo = ?",
                        (cod,)
                    ).fetchall()
                    if comps:
                        for c_item in comps:
                            self.c.execute("""UPDATE productos SET stock = stock + ?
                                WHERE codigo_barras = ?""",
                                (int(c_item["cantidad"] or 1) * cant, c_item["codigo_producto"]))
                    else:
                        self.c.execute("""UPDATE productos SET stock = stock + ?
                            WHERE codigo_barras = ?""",
                            (cant, cod))
                self.c.execute("DELETE FROM detalle_ventas WHERE id_venta = ?", (id_venta,))
                self.c.execute("DELETE FROM ventas WHERE id_venta = ?", (id_venta,))
        except Exception as error:
            messagebox.showerror("Error", f"No se pudo eliminar la venta:\n{error}",
                                 parent=self.root)
            return
        self.registrar_auditoria(
            "ELIMINAR_VENTA",
            f"Ticket #{id_venta}",
            f"Total: {formato_moneda(venta['total'])} | {venta['metodo_pago'] or 'Efectivo'} | "
            f"Ítems: {' | '.join(items_eliminados)}",
        )
        self._marcar_db_modificada()
        if self.periodo_actual == "rango" and self.rango_actual:
            self.filtrar_ventas("rango", *self.rango_actual)
        else:
            self.filtrar_ventas(self.periodo_actual)
        self.refrescar_productos()
        self.refrescar_promos()
        self.refrescar_inicio()
        self.set_status(f"Venta #{id_venta} eliminada. Stock restaurado.", "ok")

    def reiniciar_historial(self):
        if not self.verificar_admin(forzar=True):
            return
        if not messagebox.askyesno(
                "Reiniciar historial",
                "Se borraran TODAS las ventas y sus detalles.\n\n"
                "El stock y los productos NO se modifican.\n\n¿Querés continuar?",
                parent=self.root):
            return
        dialogo = DialogoConfirmacionTexto(
            self.root, "Confirmación final",
            "Esta acción no se puede deshacer. Se eliminará todo el historial de ventas "
            "registrado hasta hoy.\n\nSe creara una copia de seguridad automaticamente.",
            "BORRAR")
        self.root.wait_window(dialogo)
        if not dialogo.confirmado:
            return
        self.crear_backup("antes_reiniciar_historial")
        resumen_previo = self.c.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(total), 0) AS t FROM ventas"
        ).fetchone()
        try:
            with self.conn:
                self.c.execute("DELETE FROM detalle_ventas")
                self.c.execute("DELETE FROM ventas")
                self.c.execute("DELETE FROM sqlite_sequence WHERE name IN ('ventas', 'detalle_ventas')")
        except Exception as error:
            messagebox.showerror("Error", f"No se pudo reiniciar el historial:\n{error}",
                                 parent=self.root)
            return
        self.registrar_auditoria(
            "REINICIAR_HISTORIAL",
            "Historial completo",
            f"Eliminadas {int(resumen_previo['n'] or 0)} ventas por {formato_moneda(resumen_previo['t'] or 0)}",
        )
        self._marcar_db_modificada()
        self.ultima_venta_id = None
        self.btn_ver_ticket.config(state="disabled")
        self.lbl_ultima_venta.config(text="Sin ventas en esta sesión.")
        self.filtrar_ventas("hoy")
        self.refrescar_inicio()
        self.refrescar_productos()
        self.set_status("Historial de ventas reiniciado. El stock no se modifico.", "ok")
        messagebox.showinfo("Listo",
                            "El historial de ventas fue eliminado.\n"
                            "El stock de productos se mantiene intacto.",
                            parent=self.root)

    def _num_csv(self, valor):
        try:
            return f"{float(valor or 0):.2f}".replace(".", ",")
        except (TypeError, ValueError):
            return "0,00"

    def exportar_ventas_csv(self):
        if not self.verificar_admin():
            return
        if not self.conta_ventas:
            messagebox.showwarning("Sin ventas", "No hay ventas para exportar en este periodo.",
                                   parent=self.root)
            return
        ruta = filedialog.asksaveasfilename(
            parent=self.root, title="Exportar ventas",
            defaultextension=".csv",
            initialfile=f"ventas_{date.today():%Y-%m-%d}.csv",
            filetypes=[("Archivo CSV", "*.csv")])
        if not ruta:
            return
        try:
            with open(ruta, "w", newline="", encoding="utf-8-sig") as archivo:
                writer = csv.writer(archivo, delimiter=";")
                writer.writerow(["Ticket", "Fecha", "Método", "Total", "Pago con",
                                 "Vuelto", "Productos"])
                for v in self.conta_ventas:
                    detalles = self.c.execute("""SELECT d.cantidad, d.codigo_producto,
                            COALESCE(d.descripcion_item, pr.nombre, p.nombre, d.codigo_producto) AS nombre
                        FROM detalle_ventas d
                        LEFT JOIN productos p ON p.codigo_barras = d.codigo_producto
                        LEFT JOIN promos pr ON pr.codigo_promo = d.codigo_producto
                        WHERE d.id_venta = ?""", (v["id_venta"],)).fetchall()
                    resumen = " | ".join(f"{d['cantidad']}x {d['nombre']}" for d in detalles)
                    writer.writerow([
                        v["id_venta"], fecha_legible(v["fecha"]),
                        v["metodo_pago"] or "Efectivo", self._num_csv(v["total"]),
                        self._num_csv(v["pago_con"]), self._num_csv(v["vuelto"]),
                        resumen])
        except Exception as error:
            messagebox.showerror("Error al exportar", str(error), parent=self.root)
            return
        self.registrar_auditoria(
            "EXPORTAR_VENTAS",
            Path(ruta).name,
            f"{plural(len(self.conta_ventas), 'venta exportada', 'ventas exportadas')} ({self.periodo_actual})",
        )
        self.set_status(f"Ventas exportadas a {Path(ruta).name}", "ok")
        messagebox.showinfo("Exportado", f"Archivo guardado en:\n{ruta}", parent=self.root)

    def importar_inventario(self):
        if not self.verificar_admin():
            return
        ruta = filedialog.askopenfilename(
            parent=self.root, title="Importar productos desde Excel o CSV",
            filetypes=[("Excel o CSV", "*.xlsx *.xlsm *.csv"),
                       ("Excel (*.xlsx)", "*.xlsx *.xlsm"),
                       ("CSV (*.csv)", "*.csv"),
                       ("Todos los archivos", "*.*")])
        if not ruta:
            return
        try:
            filas = leer_archivo_productos(ruta)
            registros, errores = interpretar_productos(filas)
        except Exception as error:
            messagebox.showerror(
                "No se pudo leer el archivo",
                f"{error}\n\nEl archivo debe ser .xlsx o .csv y tener al menos "
                "una columna con el nombre del producto. El código es opcional.",
                parent=self.root)
            return

        if not registros:
            mensaje = "No se encontraron productos válidos en el archivo."
            if errores:
                mensaje += "\n\n" + "\n".join(errores[:8])
            messagebox.showwarning("Sin productos", mensaje, parent=self.root)
            return

        filas_existentes = self.c.execute("SELECT * FROM productos").fetchall()
        existentes = {fila["codigo_barras"] for fila in filas_existentes}
        actuales = {fila["codigo_barras"]: dict(fila) for fila in filas_existentes}
        por_nombre = {}
        for fila in filas_existentes:
            clave = (normalizar_texto(fila["nombre"]),
                     normalizar_texto(fila["categoria"]))
            por_nombre.setdefault(clave, fila["codigo_barras"])

        usados = set(existentes)
        asignados = {}
        generados = 0
        for registro in registros:
            if not registro.get("sin_codigo"):
                usados.add(registro["codigo"])
                continue
            clave = (normalizar_texto(registro["nombre"]),
                     normalizar_texto(registro["categoria"]))
            codigo = por_nombre.get(clave) or asignados.get(clave)
            if not codigo:
                codigo = generar_codigo_unico(registro["nombre"], usados)
                asignados[clave] = codigo
                generados += 1
            registro["codigo"] = codigo
            usados.add(codigo)

        unicos = {}
        for registro in registros:
            unicos[registro["codigo"]] = registro
        registros = list(unicos.values())

        nuevos = [r for r in registros if r["codigo"] not in existentes]
        repetidos = [r for r in registros if r["codigo"] in existentes]

        actualizar = False
        if repetidos:
            respuesta = messagebox.askyesnocancel(
                "Productos existentes",
                f"El archivo tiene {plural(len(registros), 'producto', 'productos')}.\n"
                f"{len(nuevos)} son nuevos y {len(repetidos)} ya existen.\n\n"
                "Sí: actualizar los existentes con los datos del archivo.\n"
                "No: conservar los existentes y agregar solo los nuevos.",
                parent=self.root)
            if respuesta is None:
                return
            actualizar = bool(respuesta)

        insertados = actualizados = omitidos = 0
        try:
            for registro in registros:
                if registro["codigo"] in existentes:
                    if not actualizar:
                        omitidos += 1
                        continue
                    campos = registro.get("_campos", set())
                    actual = actuales[registro["codigo"]]
                    nombre_upd = registro["nombre"] if "nombre" in campos else actual["nombre"]
                    precio_upd = registro["precio"] if "precio" in campos else actual["precio"]
                    costo_upd = registro["costo"] if "costo" in campos else actual["costo"]
                    cat_upd = registro["categoria"] if "categoria" in campos else actual["categoria"]
                    stock_upd = registro["stock"] if "stock" in campos else actual["stock"]
                    min_upd = registro["stock_minimo"] if "stock_minimo" in campos else actual["stock_minimo"]
                    activo_upd = registro["activo"] if "activo" in campos else actual["activo"]

                    self.c.execute(
                        """UPDATE productos SET nombre = ?, precio = ?, costo = ?,
                           categoria = ?, stock = ?, stock_minimo = ?, activo = ?
                           WHERE codigo_barras = ?""",
                        (nombre_upd, precio_upd, costo_upd, cat_upd,
                         stock_upd, min_upd, activo_upd, registro["codigo"]))
                    actualizados += 1
                else:
                    self.c.execute(
                        """INSERT INTO productos (codigo_barras, nombre, precio, stock,
                           costo, categoria, stock_minimo, activo)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (registro["codigo"], registro["nombre"], registro["precio"],
                         registro["stock"], registro["costo"], registro["categoria"],
                         registro["stock_minimo"], registro["activo"]))
                    insertados += 1
            self.conn.commit()
            if insertados or actualizados:
                self._marcar_db_modificada()
            self.registrar_auditoria(
                "IMPORTAR_INVENTARIO",
                Path(ruta).name,
                f"Nuevos: {insertados} | Actualizados: {actualizados} | Omitidos: {omitidos}",
            )
        except Exception as error:
            self.conn.rollback()
            messagebox.showerror(
                "Error al importar",
                f"No se guardó ningún cambio.\n\n{error}", parent=self.root)
            return

        self.refrescar_productos()
        self.refrescar_promos()
        self.refrescar_inicio()

        resumen = [f"Archivo: {Path(ruta).name}", "",
                   f"Productos nuevos: {insertados}",
                   f"Productos actualizados: {actualizados}",
                   f"Productos omitidos: {omitidos}"]
        if generados:
            resumen.append(f"Códigos generados automáticamente: {generados}")
        if errores:
            resumen += ["", f"Filas con problemas: {len(errores)}", ""] + errores[:8]
            if len(errores) > 8:
                resumen.append(f"... y {len(errores) - 8} más.")
        self.set_status(
            f"Importación lista: {insertados} nuevos, {actualizados} actualizados.", "ok")
        messagebox.showinfo("Importación terminada", "\n".join(resumen),
                            parent=self.root)

    def exportar_inventario_csv(self):
        if not self.verificar_admin():
            return
        if not self.inv_data:
            messagebox.showwarning("Sin productos", "No hay productos para exportar.",
                                   parent=self.root)
            return
        ruta = filedialog.asksaveasfilename(
            parent=self.root, title="Exportar inventario",
            defaultextension=".csv",
            initialfile=f"inventario_{date.today():%Y-%m-%d}.csv",
            filetypes=[("Archivo CSV", "*.csv")])
        if not ruta:
            return
        try:
            with open(ruta, "w", newline="", encoding="utf-8-sig") as archivo:
                writer = csv.writer(archivo, delimiter=";")
                writer.writerow(["Código", "Producto", "Categoría", "Costo", "Precio",
                                 "Ganancia", "Margen %", "Stock", "Stock mínimo",
                                 "Vender hasta", "Estado"])
                for p in self.inv_data:
                    _, fecha_v = estado_vencimiento(p.get("vender_hasta"))
                    ganancia, pct = calcular_margen(p["precio"], p["costo"])
                    writer.writerow([
                        p["codigo_barras"], p["nombre"], p["categoria"] or "General",
                        self._num_csv(p["costo"]), self._num_csv(p["precio"]),
                        self._num_csv(ganancia), self._num_csv(pct),
                        p["stock"], p["stock_minimo"], fecha_v,
                        "Activo" if int(p["activo"] or 0) else "Inactivo"])
        except Exception as error:
            messagebox.showerror("Error al exportar", str(error), parent=self.root)
            return
        self.registrar_auditoria(
            "EXPORTAR_INVENTARIO",
            Path(ruta).name,
            f"{plural(len(self.inv_data), 'producto exportado', 'productos exportados')}",
        )
        self.set_status(f"Inventario exportado a {Path(ruta).name}", "ok")
        messagebox.showinfo("Exportado", f"Archivo guardado en:\n{ruta}", parent=self.root)


def ejecutar_backup_cli():
    """Ejecuta respaldo diario verificado en modo silencioso (para Tarea Programada de Windows)."""
    if not DB_FILE.exists():
        LOGGER.warning("Backup CLI omitido: no existe %s", DB_FILE)
        return 0
    conn = None
    try:
        conn = sqlite3.connect(DB_FILE, timeout=15)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        tablas = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        sec = ""
        ret_d = DEFAULT_RETENCION_DIARIOS
        ret_e = DEFAULT_RETENCION_EVENTOS
        if "configuracion" in tablas:
            sec = (db_get_config(c, "backup_secundario_dir", "") or "").strip()
            try:
                ret_d = max(1, int(db_get_config(c, "backup_retencion_diarios", DEFAULT_RETENCION_DIARIOS)))
            except (TypeError, ValueError):
                pass
            try:
                ret_e = max(1, int(db_get_config(c, "backup_retencion_eventos", DEFAULT_RETENCION_EVENTOS)))
            except (TypeError, ValueError):
                pass
        res = ejecutar_respaldo_completo(
            conn,
            BACKUP_DIR,
            secundario_dir=sec,
            etiqueta="diario",
            sobreescribir_diario=True,
            retencion_diarios=ret_d,
            retencion_eventos=ret_e,
        )
        if res.get("secundario") and "configuracion" in tablas:
            db_set_config(conn, c, "ultimo_backup_secundario", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        LOGGER.info(
            "Backup CLI OK. local=%s secundario=%s error_sec=%s",
            res.get("local"), res.get("secundario"), res.get("error_secundario"),
        )
        return 1 if res.get("error_secundario") else 0
    except Exception:
        LOGGER.exception("Fallo en backup CLI")
        return 1
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


_INSTANCIA_MUTEX = None


def adquirir_instancia_unica():
    """Evita abrir dos ventanas del sistema al mismo tiempo en la misma carpeta."""
    global _INSTANCIA_MUTEX
    if os.name != "nt":
        return True
    try:
        clave = hashlib.sha1(str(BASE_DIR).lower().encode("utf-8")).hexdigest()[:12]
        nombre = f"Local\\ShekenKiosco_{clave}"
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, nombre)
        err = kernel32.GetLastError()
        if not handle:
            return True
        if err == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        _INSTANCIA_MUTEX = handle
        return True
    except Exception:
        return True


def enfocar_instancia_existente():
    """Intenta traer al frente la ventana abierta y avisa al usuario."""
    titulo = f"{APP_NAME} · {APP_SUBTITLE}"
    if os.name == "nt":
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, titulo)
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
            user32.MessageBoxW(
                hwnd or 0,
                f"El sistema «{APP_NAME}» ya se encuentra abierto.",
                APP_NAME,
                0x30,  # MB_ICONWARNING | MB_OK
            )
            return
        except Exception:
            pass
    root = tk.Tk()
    root.withdraw()
    messagebox.showwarning(APP_NAME, f"El sistema «{APP_NAME}» ya se encuentra abierto.", parent=root)
    root.destroy()


def liberar_instancia_unica():
    global _INSTANCIA_MUTEX
    if os.name == "nt" and _INSTANCIA_MUTEX:
        try:
            ctypes.windll.kernel32.CloseHandle(_INSTANCIA_MUTEX)
        except Exception:
            pass
        _INSTANCIA_MUTEX = None


def main():
    if "--aplicar-actualizacion" in sys.argv[1:]:
        raise SystemExit(aplicar_actualizacion_cli(sys.argv[1:]))
    if "--backup-solo" in sys.argv[1:]:
        raise SystemExit(ejecutar_backup_cli())
    if not adquirir_instancia_unica():
        enfocar_instancia_existente()
        return
    try:
        root = tk.Tk()
        app = SistemaKiosco(root)
        root.mainloop()
    except Exception as error:
        LOGGER.exception("Error inesperado en la aplicación")
        try:
            if os.name == "nt":
                ctypes.windll.user32.MessageBoxW(
                    0,
                    f"Ocurrió un error al iniciar o ejecutar el sistema:\n\n{error}\n\n"
                    f"Revisá el archivo de registro:\n{LOG_FILE}",
                    APP_NAME,
                    0x10,  # MB_ICONERROR
                )
        except Exception:
            pass
        raise
    finally:
        liberar_instancia_unica()


if __name__ == "__main__":
    main()