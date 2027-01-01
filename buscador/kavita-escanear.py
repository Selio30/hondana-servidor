#!/usr/bin/env python3
"""Pide a Kavita que escanee las bibliotecas que hayan cambiado desde su último escaneo (--forzar: todas, siempre).

Los mangas se escanean siempre con force=true: cada serie puede estar repartida en varias carpetas, una por fuente, y el escaneo
normal se salta las que no han cambiado y borra de su índice esos capítulos, aunque sigan en el disco.

Antes, lo recién bajado tiene que pasar por revisar-capitulos.py, y se unifican los títulos: cada fuente pone el suyo, y Kavita
haría una serie con cada uno. Si algo de eso no se puede todavía, se deja para la siguiente pasada; con --forzar, no.

Variables: KAVITA_URL, KAVITA_API_KEY y, si no son la 1 y la 2, KAVITA_BIBLIOTECA_MANGA y KAVITA_BIBLIOTECA_NOVELAS. Sin la clave no hace nada.
"""
import fcntl, importlib.util, json, os, sys, time, urllib.parse, urllib.request

APP = os.path.dirname(os.path.realpath(__file__))
_s = importlib.util.spec_from_file_location("manga_add", os.path.join(APP, "manga-add.py"))
b = importlib.util.module_from_spec(_s)
_s.loader.exec_module(b)          # sin_revisar y unificar_antes_de_escanear

BASE = b.BASE
BIBLIOTECA = os.environ.get("BIBLIOTECA", "/biblioteca")
KAVITA = os.environ.get("KAVITA_URL", "http://kavita:5000").rstrip("/")
CLAVE = os.environ.get("KAVITA_API_KEY", "")
MINIMO = 8 * 60   # segundos entre escaneos de mangas: si se pide uno con otro en marcha, Kavita lo retrasa 3 horas


def ultimo_cambio(carpeta):
    ultimo = 0
    for ruta, _, archivos in os.walk(carpeta):
        for x in [ruta] + [os.path.join(ruta, a) for a in archivos]:
            try:
                ultimo = max(ultimo, os.path.getmtime(x))
            except OSError:
                pass
    return ultimo


def pendiente(carpeta, marca, minimo, ahora):
    if not os.path.isdir(carpeta):
        return False
    if not os.path.exists(marca):
        return True
    hecho = os.path.getmtime(marca)
    return ahora - hecho >= minimo and ultimo_cambio(carpeta) > hecho


def listos(forzar):
    """Si los mangas ya se pueden enseñar: revisados y con el título de su serie."""
    if not forzar and b.sin_revisar():
        return False
    try:
        return b.unificar_antes_de_escanear() or forzar
    except Exception as e:
        print(f"No se han podido unificar los títulos: {str(e)[:150]}", flush=True)
        return forzar


def pedir(ruta, token=None, metodo="POST", cuerpo=None):
    cab = {"Content-Type": "application/json"} if cuerpo else {}
    if token:
        cab["Authorization"] = "Bearer " + token
    with urllib.request.urlopen(urllib.request.Request(KAVITA + ruta, json.dumps(cuerpo).encode() if cuerpo else None, cab, method=metodo), timeout=60) as r:
        return r.read()


def entrar():
    return json.loads(pedir("/api/Plugin/authenticate?" + urllib.parse.urlencode({"apiKey": CLAVE, "pluginName": "hondana-servidor"})))["token"]


def ultimo_escaneo(numero, token):
    """Cuándo acabó el último de esa biblioteca, o None si Kavita no lo dice."""
    try:
        return next((x["lastScanned"] for x in json.loads(pedir("/api/Library/libraries", token, "GET")) if x["id"] == int(numero)), None)
    except Exception:
        return None


def esperar(numero, token, antes, maximo=600):
    """Lo que se pide a Kavita con otro escaneo en marcha lo retrasa 3 horas: antes de pedir otro, se espera a que acabe."""
    fin = time.time() + maximo
    while antes and time.time() < fin and ultimo_escaneo(numero, token) in (antes, None):
        time.sleep(2)


def main():
    if not CLAVE:
        return 0
    forzar = "--forzar" in sys.argv
    candado = open(os.path.join(BASE, ".escaneo.lock"), "w")
    try:
        fcntl.flock(candado, fcntl.LOCK_EX | (0 if forzar else fcntl.LOCK_NB))
    except BlockingIOError:       # ya lo está pidiendo otro
        return 0
    trabajos = []
    for carpeta, numero, siempre, minimo in (("mangas", os.environ.get("KAVITA_BIBLIOTECA_MANGA") or "1", True, MINIMO),
                                             ("novelas", os.environ.get("KAVITA_BIBLIOTECA_NOVELAS") or "2", False, 0)):
        marca = os.path.join(BASE, f".escaneo-{carpeta}")
        ruta = os.path.join(BIBLIOTECA, carpeta)
        if (forzar and os.path.isdir(ruta)) or pendiente(ruta, marca, minimo, time.time()):
            if carpeta != "mangas" or listos(forzar):
                trabajos.append((carpeta, numero, siempre or forzar, marca))
    if not trabajos:
        return 0
    ahora = time.time()           # después de unificar, que también cambia archivos
    try:
        token = entrar()
    except Exception as e:   # sin la dirección, que lleva la clave
        print(f"No se puede entrar en Kavita ({type(e).__name__}): revisa KAVITA_API_KEY", flush=True)
        return 1
    fallos = 0
    for i, (carpeta, numero, force, marca) in enumerate(trabajos):
        try:
            antes = ultimo_escaneo(numero, token)
            pedir(f"/api/Library/scan?libraryId={int(numero)}&force={str(force).lower()}", token)
            # La marca lleva la hora de antes de pedirlo, y solo se guarda si Kavita lo acepta
            with open(marca, "w"):
                pass
            os.utime(marca, (ahora, ahora))
            print(f"Escaneo de {carpeta} pedido a Kavita", flush=True)
            if i < len(trabajos) - 1:
                esperar(numero, token, antes)
        except Exception as e:
            fallos = 1
            print(f"Kavita no ha aceptado el escaneo de {carpeta} (biblioteca {numero}): {e}", flush=True)
    return fallos


if __name__ == "__main__":
    sys.exit(main())
