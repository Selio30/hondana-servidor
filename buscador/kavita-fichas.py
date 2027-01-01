#!/usr/bin/env python3
"""Pide a Komf las fichas de las series que no tienen: portada, sinopsis, géneros… Si Komf no está en marcha, no hace nada.

Komf solo completa lo que llega mientras está conectado, y si entonces falla un catálogo no lo vuelve a intentar. Lo que ya estaba en Kavita, porque Komf
se ha puesto después o porque Kavita se ha instalado de cero, se quedaría como venga en sus archivos. A las que ya tienen una portada puesta o enlaces a un
catálogo no se les toca nada.

Van unas pocas cada vez: por cada una, Komf pregunta en catálogos públicos. La que no encuentre se vuelve a pedir a la hora y al día, y ya no más. Si es
Komf el que falla, no cuenta, y a la tercera seguida se deja para la próxima pasada.
Con --forzar se piden ahora todas las que falten.

Variables: las de kavita-escanear.py.
"""
import fcntl, importlib.util, os, sys, time, urllib.request

APP = os.path.dirname(os.path.realpath(__file__))
_s = importlib.util.spec_from_file_location("kavita_escanear", os.path.join(APP, "kavita-escanear.py"))
k = importlib.util.module_from_spec(_s)
_s.loader.exec_module(k)          # lo que se habla con Kavita

PEDIDAS = os.path.join(k.BASE, "fichas.json")     # {serie: [cuántas veces se ha pedido, cuándo la última]}
ESPERAS = (0, 3600, 24 * 3600)    # antes de pedir la misma por primera, segunda y tercera vez
POR_VEZ, FALLOS = 20, 3
PAUSA = float(os.environ.get("KOMF_PAUSA") or 5)  # segundos entre una y otra: Komf las hace a la vez, y preguntaría por todas de golpe


def pedir_ficha(s):
    ruta = f"/api/kavita/metadata/match/library/{s['libraryId']}/series/{s['id']}"
    urllib.request.urlopen(urllib.request.Request(k.KOMF + ruta, b"", method="POST"), timeout=30).close()


def main():
    forzar, ahora, nombres, fallos = "--forzar" in sys.argv, time.time(), [], 0
    if not k.CLAVE or not k.komf_en_marcha():
        if forzar:
            print("Falta KAVITA_API_KEY" if not k.CLAVE else "Komf no está en marcha: docker compose --profile fichas up -d", flush=True)
        return int(forzar)
    candado = open(os.path.join(k.BASE, ".fichas.lock"), "w")
    try:
        fcntl.flock(candado, fcntl.LOCK_EX | (0 if forzar else fcntl.LOCK_NB))
    except BlockingIOError:       # ya las está pidiendo otro
        return 0
    try:
        token = k.entrar()
        faltan = [s for s in k.series(token) if not s["coverImageLocked"]]
    except Exception as e:        # sin la dirección, que lleva la clave
        print(f"No se ha podido mirar qué fichas faltan en Kavita ({type(e).__name__})", flush=True)
        return 1
    antes = k.leer(PEDIDAS)
    pedidas = {k.clave(s): antes.get(k.clave(s), (0, ahora)) for s in faltan}
    for s in faltan:
        veces, cuando = pedidas[k.clave(s)]
        # La primera vez que se ve una no se pide: si acaba de llegar, Komf la está haciendo.
        if not forzar and (len(nombres) + fallos >= POR_VEZ or k.clave(s) not in antes or veces >= len(ESPERAS) or ahora - cuando < ESPERAS[veces]):
            continue
        try:
            if k.completada(k.ficha(s, token)):       # aunque no hubiera portada, o se la hayan quitado
                pedidas[k.clave(s)] = len(ESPERAS), cuando
                continue
            pedir_ficha(s)
            pedidas[k.clave(s)], fallos = (veces + 1, ahora), 0
            k.guardar(PEDIDAS, pedidas)
            nombres.append(s["name"])
            if forzar:          # lo está esperando alguien
                print("  " + s["name"], flush=True)
        except Exception as e:
            fallos += 1
            print(f"No se ha podido pedir la ficha de {s['name']}: {e}", flush=True)
            if fallos == FALLOS:
                break
        time.sleep(PAUSA)
    k.guardar(PEDIDAS, pedidas)
    if nombres or forzar:
        print("Fichas pedidas a Komf: " + (", ".join(nombres[:5]) or "ninguna, no falta nada") + (f" y {len(nombres) - 5} más" if len(nombres) > 5 else ""), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
