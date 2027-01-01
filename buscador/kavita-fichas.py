#!/usr/bin/env python3
"""Pide a Komf las fichas de las series que no tienen: portada, sinopsis, géneros… Si Komf no está en marcha, no hace nada.

Komf solo completa lo que llega mientras está conectado, y si entonces falla un catálogo no lo vuelve a intentar. Lo que ya estaba en Kavita, porque Komf
se ha puesto después o porque Kavita se ha instalado de cero, se quedaría como venga en sus archivos. A las que ya tienen una portada puesta o enlaces a un
catálogo no se les toca nada.

Van unas pocas cada vez: por cada una, Komf pregunta en catálogos públicos. La que no encuentre se vuelve a pedir a la hora y al día, y ya no más. Si es
Komf el que falla, no cuenta, y a la tercera seguida se deja para la próxima pasada.
Con --forzar se piden ahora todas las que falten.

Variables: KOMF_URL y las de kavita-escanear.py.
"""
import fcntl, importlib.util, json, os, socket, sys, time, urllib.parse, urllib.request

APP = os.path.dirname(os.path.realpath(__file__))
_s = importlib.util.spec_from_file_location("kavita_escanear", os.path.join(APP, "kavita-escanear.py"))
k = importlib.util.module_from_spec(_s)
_s.loader.exec_module(k)          # entrar y pedir

KOMF = os.environ.get("KOMF_URL", "http://komf:8085").rstrip("/")
PEDIDAS = os.path.join(k.BASE, "fichas.json")     # {serie: [cuántas veces se ha pedido, cuándo la última]}
ESPERAS = (0, 3600, 24 * 3600)    # antes de pedir la misma por primera, segunda y tercera vez
POR_VEZ, FALLOS = 20, 3
PAUSA = float(os.environ.get("KOMF_PAUSA") or 5)  # segundos entre una y otra: Komf las hace a la vez, y preguntaría por todas de golpe
CATALOGOS = ("mangaupdates.com/", "anilist.co/", "myanimelist.net/")


def en_marcha():
    u = urllib.parse.urlsplit(KOMF)
    try:
        socket.create_connection((u.hostname, u.port or 80), 5).close()
        return True
    except OSError:               # sin el perfil «fichas» no existe ni ese nombre
        return False


def series(token):
    """Las de las bibliotecas de mangas y de novelas."""
    nuestras = {int(os.environ.get("KAVITA_BIBLIOTECA_MANGA") or 1), int(os.environ.get("KAVITA_BIBLIOTECA_NOVELAS") or 2)}
    todas = {"statements": [], "combination": 1, "limitTo": 0, "sortOptions": {"sortField": 1, "isAscending": True}}
    pagina, lote = 1, [None] * 100
    while len(lote) == 100:
        lote = json.loads(k.pedir(f"/api/Series/v2?PageNumber={pagina}&PageSize=100", token, cuerpo=todas))
        yield from (s for s in lote if s["libraryId"] in nuestras)
        pagina += 1


def enlazada(s, token):
    """Si ya tiene enlaces a un catálogo: se completó, aunque no hubiera portada o se la hayan quitado."""
    enlaces = json.loads(k.pedir(f"/api/Series/metadata?seriesId={s['id']}", token, "GET")).get("webLinks") or ""
    return any(c in enlaces for c in CATALOGOS)


def pedir_ficha(s):
    ruta = f"/api/kavita/metadata/match/library/{s['libraryId']}/series/{s['id']}"
    urllib.request.urlopen(urllib.request.Request(KOMF + ruta, b"", method="POST"), timeout=30).close()


def leer():
    try:
        with open(PEDIDAS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def guardar(pedidas):
    with open(PEDIDAS + ".tmp", "w", encoding="utf-8") as f:
        json.dump(pedidas, f)
    os.replace(PEDIDAS + ".tmp", PEDIDAS)


def main():
    forzar, ahora, nombres, fallos = "--forzar" in sys.argv, time.time(), [], 0
    if not k.CLAVE or not en_marcha():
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
        faltan = [s for s in series(token) if not s["coverImageLocked"]]
    except Exception as e:        # sin la dirección, que lleva la clave
        print(f"No se ha podido mirar qué fichas faltan en Kavita ({type(e).__name__})", flush=True)
        return 1
    antes, clave = leer(), lambda s: f"{s['id']} {s['created']}"       # si Kavita se instala de cero, el mismo número es de otra
    pedidas = {clave(s): antes.get(clave(s), (0, ahora)) for s in faltan}
    for s in faltan:
        veces, cuando = pedidas[clave(s)]
        # La primera vez que se ve una no se pide: si acaba de llegar, Komf la está haciendo.
        if not forzar and (len(nombres) + fallos >= POR_VEZ or clave(s) not in antes or veces >= len(ESPERAS) or ahora - cuando < ESPERAS[veces]):
            continue
        try:
            if enlazada(s, token):
                pedidas[clave(s)] = len(ESPERAS), cuando
                continue
            pedir_ficha(s)
            pedidas[clave(s)], fallos = (veces + 1, ahora), 0
            guardar(pedidas)
            nombres.append(s["name"])
            if forzar:          # lo está esperando alguien
                print("  " + s["name"], flush=True)
        except Exception as e:
            fallos += 1
            print(f"No se ha podido pedir la ficha de {s['name']}: {e}", flush=True)
            if fallos == FALLOS:
                break
        time.sleep(PAUSA)
    guardar(pedidas)
    if nombres or forzar:
        print("Fichas pedidas a Komf: " + (", ".join(nombres[:5]) or "ninguna, no falta nada") + (f" y {len(nombres) - 5} más" if len(nombres) > 5 else ""), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
