#!/usr/bin/env python3
"""Pide a Kavita que escanee las bibliotecas que hayan cambiado desde su último escaneo (--forzar: todas, siempre).

Desde Kavita 0.9.2, a los mangas les basta con un escaneo normal, que solo lee los archivos que han cambiado. En los anteriores, el normal se
salta las carpetas sin cambios y borra de su índice esos capítulos, aunque sigan en el disco: cada serie puede estar repartida en varias, una
por fuente. Se sigue pidiendo con force=true, que lee la biblioteca entera, cuando con el normal no quedaría igual:
  - Si el anterior no llegó a acabar, porque Kavita se paró: habría series sin portada.
  - Si un capítulo pasa a estar en dos archivos, o deja de estarlo: puede conservar el título y la sinopsis del que ya no está.
  - Mientras Komf ponga la sinopsis, los autores o los géneros, en inglés: solo así vuelven a ser los del archivo.
Y una vez por semana, o si cambia la versión de Kavita, por lo que se haya podido escapar.

Antes, lo recién bajado tiene que pasar por revisar-capitulos.py, y se unifican los títulos: cada fuente pone el suyo, y Kavita
haría una serie con cada uno. Si algo de eso no se puede todavía, se deja para la siguiente pasada; con --forzar, no.

El escaneo rehace con los archivos las fichas de lo que lee, y les quita el estado, el año y las etiquetas que hubiera puesto Komf. Se
apuntan antes y, cuando acaba, se devuelven; la sinopsis, los autores y los géneros se quedan con los del archivo, que están en español.
Las novelas no traen géneros, así que se les devuelven también. Bloquearlo en Kavita no sirve: Komf tampoco podría cambiar el estado
cuando la obra termine. En cada pasada se mira además si ha habido otro escaneo, porque se puede pedir también desde Kavita.

Variables: KAVITA_URL, KAVITA_API_KEY, KOMF_URL y, si no son la 1 y la 2, KAVITA_BIBLIOTECA_MANGA y KAVITA_BIBLIOTECA_NOVELAS. Sin la clave no
hace nada.
"""
import fcntl, importlib.util, json, os, socket, sys, time, urllib.error, urllib.parse, urllib.request

APP = os.path.dirname(os.path.realpath(__file__))
_s = importlib.util.spec_from_file_location("manga_add", os.path.join(APP, "manga-add.py"))
b = importlib.util.module_from_spec(_s)
_s.loader.exec_module(b)          # sin_revisar, unificar_antes_de_escanear y repetidos

BASE = b.BASE
BIBLIOTECA = os.environ.get("BIBLIOTECA", "/biblioteca")
KAVITA = os.environ.get("KAVITA_URL", "http://kavita:5000").rstrip("/")
CLAVE = os.environ.get("KAVITA_API_KEY", "")
KOMF = os.environ.get("KOMF_URL", "http://komf:8085").rstrip("/")
MINIMO = 8 * 60   # segundos entre escaneos de mangas: si se pide uno con otro en marcha, Kavita lo retrasa 3 horas
ESPERA = 10 * 60  # cuánto se le espera: quien lanza este programa le da un cuarto de hora
CATALOGOS = ("mangaupdates.com/", "anilist.co/", "myanimelist.net/")
DE_KOMF = ("publicationStatus", "releaseYear", "tags")
BASTA_EL_NORMAL = [0, 9, 2]     # desde qué Kavita
# {biblioteca: {"series": de_komf, "escaneo": cuándo acabó el último que se ha visto, "pedido": si se ha pedido otro que aún no ha acabado}}
APUNTADO = os.path.join(BASE, "lo-de-komf.json")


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


def leer(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            return dict(json.load(f))
    except (OSError, ValueError, TypeError):
        return {}


def guardar(ruta, datos):
    with open(ruta + ".tmp", "w", encoding="utf-8") as f:
        json.dump(datos, f)
    os.replace(ruta + ".tmp", ruta)


def komf_en_marcha():
    u = urllib.parse.urlsplit(KOMF)
    try:
        socket.create_connection((u.hostname, u.port or 80), 5).close()
        return True
    except OSError:               # sin el perfil «fichas» no existe ni ese nombre
        return False


def komf_cambia_textos(numero):
    """Si pone también la sinopsis, los autores o los géneros de esa biblioteca: lo dice su configuración."""
    if not komf_en_marcha():
        return False
    with urllib.request.urlopen(KOMF + "/api/config", timeout=30) as r:
        todos = json.load(r)["metadataProviders"]
    catalogos = todos["libraryProviders"].get(str(int(numero))) or todos["defaultProviders"]
    return any(c["enabled"] and any(c["seriesMetadata"][x] for x in ("summary", "authors", "genres")) for c in catalogos.values())


def requisitos(numero, token):
    """Lo que tiene que seguir como en el último escaneo de los mangas para que baste con uno normal, o None si no basta o no se sabe."""
    try:
        version = [int(x) for x in json.loads(pedir("/api/Server/server-info-slim", token, "GET"))["kavitaVersion"].split(".")]
        if version >= BASTA_EL_NORMAL and not komf_cambia_textos(numero):
            return [version, time.strftime("%G-%V"), b.repetidos()]
    except Exception:
        pass


def series(token, *condiciones):
    """Las de las bibliotecas de mangas y de novelas."""
    nuestras = {int(os.environ.get("KAVITA_BIBLIOTECA_MANGA") or 1), int(os.environ.get("KAVITA_BIBLIOTECA_NOVELAS") or 2)}
    cuales = {"statements": condiciones, "combination": 1, "limitTo": 0, "sortOptions": {"sortField": 1, "isAscending": True}}
    pagina, lote = 1, [None] * 100
    while len(lote) == 100:
        lote = json.loads(pedir(f"/api/Series/v2?PageNumber={pagina}&PageSize=100", token, cuerpo=cuales))
        yield from (s for s in lote if s["libraryId"] in nuestras)
        pagina += 1


def clave(s):
    return f"{s['id']} {s['created']}"      # si Kavita se instala de cero, el mismo número es de otra


def ficha(s, token):
    return json.loads(pedir(f"/api/Series/metadata?seriesId={s['id']}", token, "GET"))


def completada(f):
    """Si la ha completado Komf: deja enlaces a sus catálogos, y el escaneo no los quita."""
    return any(c in (f["webLinks"] or "") for c in CATALOGOS)


def cambiar(f, cambios, token):
    """Kavita sustituye la ficha entera por la que se le manda: lo demás va como está. Lo bloqueado es del usuario."""
    nueva = f | {c: v for c, v in cambios.items() if not f[c + "Locked"]}
    if nueva != f:
        pedir("/api/Series/metadata", token, cuerpo={"seriesMetadata": nueva})
    return nueva != f


def ultimo_escaneo(numero, token):
    """Cuándo acabó el último de esa biblioteca, o None si Kavita no lo dice."""
    try:
        return next((x["lastScanned"] for x in json.loads(pedir("/api/Library/libraries", token, "GET")) if x["id"] == int(numero)), None)
    except Exception:
        return None


def esperar(numero, token, antes, fin):
    """Cuándo ha acabado el escaneo, o None si en [fin] no ha acabado. Lo que se pida a Kavita con otro en marcha lo retrasa 3 horas."""
    while (ultimo := ultimo_escaneo(numero, token)) in (antes, None):
        if time.time() > fin:
            return None
        time.sleep(2)
    return ultimo


def de_komf(numero, token):
    """{clave: lo que ha puesto Komf} de las series de una biblioteca. De las que ya lo hayan perdido se ocupa kavita-fichas.py."""
    tienen = {}
    for s in series(token):
        if s["libraryId"] == int(numero):
            try:
                f = ficha(s, token)
            except urllib.error.HTTPError:
                continue
            if completada(f) and (f["tags"] or f["publicationStatus"]):
                tienen[clave(s)] = {"capitulo": s["lastChapterAddedUtc"]} | {c: f[c] for c in (*DE_KOMF, "genres", "webLinks")}
    return tienen


def apuntada(s, f, apuntado, komf):
    """Lo que tenía de Komf esa serie, si todavía vale. Con otros enlaces es que era otra obra; y con capítulos nuevos la completa él otra
    vez, si está en marcha: quizá ha terminado."""
    a = apuntado.get(str(s["libraryId"]), {"series": {}})["series"].get(clave(s))
    if a and a["webLinks"] == f["webLinks"] and (a["capitulo"] == s["lastChapterAddedUtc"] or not komf):
        return {c: a[c] for c in DE_KOMF} | ({} if f["genres"] else {"genres": a.get("genres", [])})


def devolver(numero, token, fin=0):
    """Si ha habido un escaneo, pone otra vez lo de Komf donde falte. Al que se acaba de pedir se le espera hasta [fin]; si no da tiempo, se
    sigue en la próxima pasada. De lo que no se pueda devolver se ocupa kavita-fichas.py."""
    devueltas = 0
    try:
        apuntado = leer(APUNTADO)
        p = apuntado[numero]
        ultimo = esperar(numero, token, p["escaneo"], fin)
        if not ultimo and not p["pedido"]:
            return
        komf = komf_en_marcha()
        for s in series(token):
            if clave(s) not in p["series"]:
                continue
            try:
                f = ficha(s, token)
                if f["tagsLocked"] or not f["tags"]:        # si no, el escaneo no ha llegado a ella o Komf la acaba de completar
                    devueltas += cambiar(f, apuntada(s, f, apuntado, komf) or {}, token)
            except urllib.error.HTTPError as e:
                print(f"Kavita no ha aceptado la ficha de {s['name']}: {e}", flush=True)
        if ultimo:
            p |= {"escaneo": ultimo, "pedido": False}
            guardar(APUNTADO, apuntado)
    except Exception as e:
        print(f"No se ha podido devolver a las fichas lo que puso Komf ({type(e).__name__}): se intentará en la próxima pasada", flush=True)
    if devueltas:
        print(f"Devueltos el estado, el año y las etiquetas de Komf a {devueltas} serie{'s' if devueltas > 1 else ''}", flush=True)


def sesion():
    """El token de Kavita, o None si no deja entrar."""
    try:
        return entrar()
    except Exception as e:   # sin la dirección, que lleva la clave
        print(f"No se puede entrar en Kavita ({type(e).__name__}): revisa KAVITA_API_KEY", flush=True)


def main():
    if not CLAVE:
        return 0
    forzar = "--forzar" in sys.argv
    candado = open(os.path.join(BASE, ".escaneo.lock"), "w")
    try:
        fcntl.flock(candado, fcntl.LOCK_EX | (0 if forzar else fcntl.LOCK_NB))
    except BlockingIOError:       # ya lo está pidiendo otro
        return 0
    if apuntado := leer(APUNTADO):
        token = sesion()
        if not token:
            return 1
        for numero in apuntado:
            devolver(numero, token)
    trabajos = []
    for carpeta, numero, minimo in (("mangas", os.environ.get("KAVITA_BIBLIOTECA_MANGA") or "1", MINIMO),
                                    ("novelas", os.environ.get("KAVITA_BIBLIOTECA_NOVELAS") or "2", 0)):
        marca = os.path.join(BASE, f".escaneo-{carpeta}")
        ruta = os.path.join(BIBLIOTECA, carpeta)
        if (forzar and os.path.isdir(ruta)) or pendiente(ruta, marca, minimo, time.time()):
            if carpeta != "mangas" or listos(forzar):
                trabajos.append((carpeta, numero, marca))
    if not trabajos:
        return 0
    ahora = time.time()           # después de unificar, que también cambia archivos
    token = sesion()
    if not token:
        return 1
    fallos, fin = 0, time.time() + ESPERA
    for i, (carpeta, numero, marca) in enumerate(trabajos):
        antes, force, estos = ultimo_escaneo(numero, token), forzar, None
        if carpeta == "mangas":   # cada novela está en una sola carpeta
            estos, ultimo = requisitos(numero, token), leer(marca)
            force |= not estos or estos != ultimo.get("requisitos") or antes == ultimo.get("antes")     # no llegó a acabar
        try:
            if antes and (suyo := (leer(APUNTADO).get(numero) or {"series": {}})["series"] | de_komf(numero, token)):
                guardar(APUNTADO, leer(APUNTADO) | {numero: {"series": suyo, "escaneo": antes, "pedido": True}})
        except Exception as e:    # los capítulos nuevos importan más
            print(f"No se ha podido apuntar lo que ha puesto Komf ({type(e).__name__})", flush=True)
        try:
            pedir(f"/api/Library/scan?libraryId={int(numero)}&force={str(force).lower()}", token)
            # La marca lleva la hora de antes de pedirlo, y solo se guarda si Kavita lo acepta
            guardar(marca, {"requisitos": estos, "antes": antes})
            os.utime(marca, (ahora, ahora))
            print(f"Escaneo {'forzado ' * force}de {carpeta} pedido a Kavita", flush=True)
        except Exception as e:
            fallos = 1
            print(f"Kavita no ha aceptado el escaneo de {carpeta} (biblioteca {numero}): {e}", flush=True)
            continue
        if antes and numero in leer(APUNTADO):
            devolver(numero, token, fin)
        elif antes and i < len(trabajos) - 1:
            esperar(numero, token, antes, fin)
    return fallos


if __name__ == "__main__":
    sys.exit(main())
