#!/usr/bin/env python3
"""Pide a Komf las fichas de las series que no tienen: estado, año, etiquetas… y la portada. Si Komf no está en marcha, no hace nada.

Komf solo completa lo que llega mientras está conectado, y si entonces falla un catálogo no lo vuelve a intentar. Lo que ya estaba en Kavita, porque Komf
se ha puesto después o porque Kavita se ha instalado de cero, se quedaría como venga en sus archivos. A las que ya tienen una portada puesta o enlaces a un
catálogo no se les pide.

Las que completó y han perdido en un escaneo el estado, el año y las etiquetas los recuperan de lo que apunta kavita-escanear.py o, si no está, de los
mismos catálogos, por los enlaces que dejó. A Komf no se le piden porque, si conserva la configuración de antes, pondría también su portada.

La portada se le pide a Komf, pero se pone aquí: él la volvería a subir con cada capítulo nuevo, aunque el usuario hubiera elegido otra. Solo se le pone a
la serie que no tiene ninguna, y si después se la quitan en Kavita, se queda sin ella.

Van unas pocas cada vez: por cada una, Komf pregunta en catálogos públicos. La que no encuentre se vuelve a pedir a la hora y al día, y ya no más hasta
que le llegue otro capítulo. Si es Komf el que falla, no cuenta, y a la tercera seguida se deja para la próxima pasada.
Con --forzar se piden ahora todas las que falten.

Variables: las de kavita-escanear.py.
"""
import base64, fcntl, hashlib, importlib.util, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request

import catalogo as cat

APP = os.path.dirname(os.path.realpath(__file__))
_s = importlib.util.spec_from_file_location("kavita_escanear", os.path.join(APP, "kavita-escanear.py"))
k = importlib.util.module_from_spec(_s)
_s.loader.exec_module(k)          # lo que se habla con Kavita

PEDIDAS = os.path.join(k.BASE, "fichas.json")     # {serie: [cuántas veces se ha pedido, cuándo la última]}
CON_PORTADA = os.path.join(k.BASE, "con-portada.json")      # {serie: true} de las que tienen una puesta o la han tenido
ESPERAS = (0, 3600, 24 * 3600)    # antes de pedir la misma por primera, segunda y tercera vez
POR_VEZ, FALLOS = 20, 3
PAUSA = float(os.environ.get("KOMF_PAUSA") or 5)  # segundos entre una y otra: Komf las hace a la vez, y preguntaría por todas de golpe
SIN_ETIQUETAS = {"field": 6, "comparison": 16, "value": ""}      # como lo pide la web de Kavita
CATALOGOS = {"MANGA_UPDATES": (r"mangaupdates\.com/series/([0-9a-z]+)", 36), "ANILIST": (r"anilist\.co/manga/(\d+)", 10),    # cómo los llama Komf
             "MAL": (r"myanimelist\.net/manga/(\d+)", 10)}
SIN_IMAGEN = "8139b9fe18458cfbacadf3b2e76a35b2"     # la que da AniList de las obras sin portada, que es la misma para todas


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


def portada(s, f):
    """La que pondría Komf: la del primero de sus enlaces que tenga una."""
    for enlace in f["webLinks"].split(","):
        for catalogo, (forma, base) in CATALOGOS.items():
            if m := re.search(forma, enlace):
                cual = {"libraryId": s["libraryId"], "provider": catalogo, "providerSeriesId": int(m[1], base)}
                try:
                    with urllib.request.urlopen(f"{k.KOMF}/api/kavita/metadata/series-cover?{urllib.parse.urlencode(cual)}", timeout=60) as r:
                        if (imagen := r.read()) and hashlib.md5(imagen).hexdigest() != SIN_IMAGEN:
                            return imagen
                except urllib.error.HTTPError:      # no tiene, o ese catálogo no responde
                    pass


def poner_portada(s, f, token):
    """Si se la ha puesto."""
    imagen = portada(s, f)
    if not imagen or json.loads(k.pedir(f"/api/Series/{s['id']}", token, "GET"))["coverImageLocked"]:      # mientras, el usuario puede haber puesto otra
        return False
    try:
        k.pedir("/api/Upload/series", token, cuerpo={"id": s["id"], "url": base64.b64encode(imagen).decode(), "lockCover": True})
        return True
    except urllib.error.HTTPError as e:
        print(f"Kavita no ha aceptado la portada de {s['name']}: {e}", flush=True)
        return False


def lista(nombres):
    return ", ".join(nombres[:5]) + (f" y {len(nombres) - 5} más" if len(nombres) > 5 else "")


def main():
    forzar, ahora, nombres, recuperadas, portadas, hechas, fallos = "--forzar" in sys.argv, time.time(), [], [], [], 0, 0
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
        todas = list(k.series(token))
    except Exception as e:        # sin la dirección, que lleva la clave
        print(f"No se ha podido mirar qué fichas faltan en Kavita ({type(e).__name__})", flush=True)
        return 1

    def clave(s):                 # con un capítulo nuevo o si pierde las etiquetas hay que volver a mirarla, aunque no le faltara nada
        return f"{k.clave(s)} {s['lastChapterAddedUtc']}" + " sin etiquetas" * (s["id"] in sin_etiquetas)

    antes, con_portada = k.leer(PEDIDAS), k.leer(CON_PORTADA)
    con_portada = {k.clave(s): True for s in todas if s["coverImageLocked"] or k.clave(s) in con_portada}
    k.guardar(CON_PORTADA, con_portada)
    faltan = [s for s in todas if s["id"] in sin_etiquetas or not s["coverImageLocked"]]
    pedidas = {clave(s): antes.get(clave(s), (0, ahora)) for s in faltan}
    for s in faltan:
        veces, cuando = pedidas[clave(s)]
        # La primera vez que se ve una sin etiquetas no se pide: si acaba de llegar, Komf la está haciendo.
        if not forzar and (hechas >= POR_VEZ or s["id"] in sin_etiquetas and clave(s) not in antes or veces >= len(ESPERAS) or ahora - cuando < ESPERAS[veces]):
            continue
        try:
            f, falta_portada = k.ficha(s, token), k.clave(s) not in con_portada
            if not k.completada(f) and not s["coverImageLocked"]:
                pedir_ficha(s)
                nombres.append(s["name"])
            elif k.completada(f) and (s["id"] in sin_etiquetas or falta_portada):
                if s["id"] in sin_etiquetas and recuperar(s, f, token):
                    recuperadas.append(s["name"])
                if falta_portada and poner_portada(s, f, token):
                    portadas.append(s["name"])
                    con_portada[k.clave(s)] = True
                    k.guardar(CON_PORTADA, con_portada)
            else:               # le han puesto una portada a mano, o no le falta nada aunque se la hayan quitado
                pedidas[clave(s)] = len(ESPERAS), cuando
                continue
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
    if nombres or forzar and not recuperadas and not portadas:
        print("Fichas pedidas a Komf: " + (lista(nombres) or "ninguna, no falta nada"), flush=True)
    if recuperadas:
        print("Fichas que recuperan el estado, el año y las etiquetas: " + lista(recuperadas), flush=True)
    if portadas:
        print("Portadas de Komf puestas: " + lista(portadas), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
