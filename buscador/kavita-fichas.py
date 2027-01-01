#!/usr/bin/env python3
"""Pide a Komf las fichas de las series que no tienen: portada, estado, etiquetas… Si Komf no está en marcha, no hace nada.

Komf solo completa lo que llega mientras está conectado, y si entonces falla un catálogo no lo vuelve a intentar. Lo que ya estaba en Kavita, porque Komf
se ha puesto después o porque Kavita se ha instalado de cero, se quedaría como venga en sus archivos. A las que ya tienen una portada puesta o enlaces a un
catálogo no se les pide.

Las que completó y han perdido en un escaneo el estado, el año y las etiquetas los recuperan de lo que apunta kavita-escanear.py o, si no está, de los
mismos catálogos, por los enlaces que dejó. A Komf no se le piden porque pondría también su portada, y el usuario puede haber elegido otra.

Van unas pocas cada vez: por cada una, Komf pregunta en catálogos públicos. La que no encuentre se vuelve a pedir a la hora y al día, y ya no más. Si es
Komf el que falla, no cuenta, y a la tercera seguida se deja para la próxima pasada.
Con --forzar se piden ahora todas las que falten.

Variables: las de kavita-escanear.py.
"""
import fcntl, importlib.util, os, sys, time, urllib.request

import catalogo as cat

APP = os.path.dirname(os.path.realpath(__file__))
_s = importlib.util.spec_from_file_location("kavita_escanear", os.path.join(APP, "kavita-escanear.py"))
k = importlib.util.module_from_spec(_s)
_s.loader.exec_module(k)          # lo que se habla con Kavita

PEDIDAS = os.path.join(k.BASE, "fichas.json")     # {serie: [cuántas veces se ha pedido, cuándo la última]}
ESPERAS = (0, 3600, 24 * 3600)    # antes de pedir la misma por primera, segunda y tercera vez
POR_VEZ, FALLOS = 20, 3
PAUSA = float(os.environ.get("KOMF_PAUSA") or 5)  # segundos entre una y otra: Komf las hace a la vez, y preguntaría por todas de golpe
SIN_ETIQUETAS = {"field": 6, "comparison": 16, "value": ""}      # como lo pide la web de Kavita


def pedir_ficha(s):
    ruta = f"/api/kavita/metadata/match/library/{s['libraryId']}/series/{s['id']}"
    urllib.request.urlopen(urllib.request.Request(k.KOMF + ruta, b"", method="POST"), timeout=30).close()


def recuperar(s, f, token):
    """Lo que tenía, si está apuntado, o lo que digan los catálogos. Si ha cambiado algo."""
    suyo = k.apuntada(s, f, k.leer(k.APUNTADO), True)
    if not suyo or not suyo["tags"]:        # sin etiquetas, puede que se apuntara cuando ya las había perdido
        suyo = cat.como_komf(f["webLinks"])
    f = k.ficha(s, token)         # los catálogos tardan, y mientras puede haberla cambiado alguien
    return not f["tags"] and k.cambiar(f, suyo, token)


def lista(nombres):
    return ", ".join(nombres[:5]) + (f" y {len(nombres) - 5} más" if len(nombres) > 5 else "")


def main():
    forzar, ahora, nombres, recuperadas, hechas, fallos = "--forzar" in sys.argv, time.time(), [], [], 0, 0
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
        sin_etiquetas = {s["id"] for s in k.series(token, SIN_ETIQUETAS)}
        faltan = [s for s in k.series(token) if s["id"] in sin_etiquetas or not s["coverImageLocked"]]
    except Exception as e:        # sin la dirección, que lleva la clave
        print(f"No se ha podido mirar qué fichas faltan en Kavita ({type(e).__name__})", flush=True)
        return 1

    def clave(s):                 # a la que ya no le faltaba nada, si pierde después las etiquetas, hay que volver a mirarla
        return k.clave(s) + " sin etiquetas" * (s["id"] in sin_etiquetas)

    antes = k.leer(PEDIDAS)
    pedidas = {clave(s): antes.get(clave(s), (0, ahora)) for s in faltan}
    for s in faltan:
        veces, cuando = pedidas[clave(s)]
        # La primera vez que se ve una no se pide: si acaba de llegar, Komf la está haciendo.
        if not forzar and (hechas >= POR_VEZ or clave(s) not in antes or veces >= len(ESPERAS) or ahora - cuando < ESPERAS[veces]):
            continue
        try:
            f = k.ficha(s, token)
            if k.completada(f) and s["id"] in sin_etiquetas:
                if recuperar(s, f, token):
                    recuperadas.append(s["name"])
            elif k.completada(f) or s["coverImageLocked"]:      # no le falta nada, aunque le hayan quitado la portada; o le han puesto una a mano
                pedidas[clave(s)] = len(ESPERAS), cuando
                continue
            else:
                pedir_ficha(s)
                nombres.append(s["name"])
            pedidas[clave(s)], fallos = (veces + 1, ahora), 0
            k.guardar(PEDIDAS, pedidas)
            if forzar:          # lo está esperando alguien
                print("  " + s["name"], flush=True)
        except Exception as e:
            fallos += 1
            print(f"No se ha podido pedir la ficha de {s['name']}: {e}", flush=True)
            if fallos == FALLOS:
                break
        hechas += 1
        time.sleep(PAUSA)
    k.guardar(PEDIDAS, pedidas)
    if nombres or forzar and not recuperadas:
        print("Fichas pedidas a Komf: " + (lista(nombres) or "ninguna, no falta nada"), flush=True)
    if recuperadas:
        print("Fichas que recuperan el estado, el año y las etiquetas: " + lista(recuperadas), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
