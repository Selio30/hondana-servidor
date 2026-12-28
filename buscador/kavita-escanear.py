#!/usr/bin/env python3
"""Pide a Kavita que escanee las bibliotecas que hayan cambiado desde su último escaneo (--forzar: todas, siempre).

Los mangas se escanean siempre con force=true: cada serie puede estar repartida en varias carpetas, una por fuente, y el escaneo
normal se salta las que no han cambiado y borra de su índice esos capítulos, aunque sigan en el disco.

Variables: KAVITA_URL, KAVITA_API_KEY y, si no son la 1 y la 2, KAVITA_BIBLIOTECA_MANGA y KAVITA_BIBLIOTECA_NOVELAS. Sin la clave no hace nada.
"""
import json, os, sys, time, urllib.parse, urllib.request

BASE = os.environ.get("BUSCADOR_DATOS", "/datos")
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


def pedir(ruta, token=None):
    cab = {"Authorization": "Bearer " + token} if token else {}
    with urllib.request.urlopen(urllib.request.Request(KAVITA + ruta, None, cab, method="POST"), timeout=60) as r:
        return r.read()


def main():
    if not CLAVE:
        return 0
    forzar, ahora = "--forzar" in sys.argv, time.time()
    trabajos = []
    for carpeta, numero, siempre, minimo in (("mangas", os.environ.get("KAVITA_BIBLIOTECA_MANGA") or "1", True, MINIMO),
                                             ("novelas", os.environ.get("KAVITA_BIBLIOTECA_NOVELAS") or "2", False, 0)):
        marca = os.path.join(BASE, f".escaneo-{carpeta}")
        ruta = os.path.join(BIBLIOTECA, carpeta)
        if (forzar and os.path.isdir(ruta)) or pendiente(ruta, marca, minimo, ahora):
            trabajos.append((carpeta, numero, siempre or forzar, marca))
    if not trabajos:
        return 0
    try:
        q = urllib.parse.urlencode({"apiKey": CLAVE, "pluginName": "hondana-servidor"})
        token = json.loads(pedir("/api/Plugin/authenticate?" + q))["token"]
    except Exception as e:   # sin la dirección, que lleva la clave
        print(f"No se puede entrar en Kavita ({type(e).__name__}): revisa KAVITA_API_KEY", flush=True)
        return 1
    fallos = 0
    for carpeta, numero, force, marca in trabajos:
        try:
            pedir(f"/api/Library/scan?libraryId={int(numero)}&force={str(force).lower()}", token)
            # La marca lleva la hora de antes de pedirlo, y solo se guarda si Kavita lo acepta
            with open(marca, "w"):
                pass
            os.utime(marca, (ahora, ahora))
            print(f"Escaneo de {carpeta} pedido a Kavita", flush=True)
        except Exception as e:
            fallos = 1
            print(f"Kavita no ha aceptado el escaneo de {carpeta} (biblioteca {numero}): {e}", flush=True)
    return fallos


if __name__ == "__main__":
    sys.exit(main())
