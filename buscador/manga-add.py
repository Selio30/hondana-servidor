#!/usr/bin/env python3
"""Gestor de manga con prioridad de español de España.

Cada serie guarda una lista de fuentes ordenada por prioridad (series.json):
  1. Las que hayas marcado como de España en FUENTES_ESPANA (manga-add --fuentes enseña sus números).
  2. Las demás fuentes en español, como relleno.
Por cada número de capítulo se descarga la versión de la fuente de mayor prioridad que lo tenga.
Si más adelante aparece en España un capítulo que se bajó en latinoamericano, se descarga
la versión de España y se borra la latinoamericana (solo cuando la de España ya está descargada y revisada).

Uso:
  manga-add "título" [--simular] [--sin-descarga] [--solo-espana] [--fuente N]
  manga-add --obras "título"             (lista las obras que se llaman así, sin añadir nada)
  manga-add --obra ID                    (añade la que elijas; --preguntar lo hace todo en el terminal)
  manga-add --candidatos "título"        (para lo que no esté en los catálogos: lista las fichas de las fuentes)
  manga-add --elegir ID ["título"]       (y añade la obra de esa ficha)
Se puede escribir el título en romaji, inglés o español, a medias o con erratas. Qué obra es, cómo se llama y en qué capítulo
acaba lo dicen los catálogos (catalogo.py); con el título solo, se añade la más conocida que se llame así. Las fuentes las escoge
el programa. Si la serie ya está en la biblioteca, se amplían sus fuentes en vez de duplicarla.
Al terminar la descarga llega un aviso por Telegram, si está configurado (manga-add --comprobar-avisos, desde tareas.py).
  manga-add --sincronizar [--simular]     (lo ejecuta tareas.py cada 6 h)
  manga-add --fuentes                     (fuentes en español instaladas en Suwayomi y su número)
  manga-add --lista
  manga-add --quitar "título" [--confirmar]   (borra una serie y sus capítulos)
  manga-add --ampliar                     (vuelve a buscar fuentes para todas las series, menos las que tengan "fija" en
                                           series.json: sus fuentes se eligieron a mano, porque por el título se mezclan con otra obra)

Las fuentes no siempre numeran igual ni publican siempre traducido, así que una serie puede llevar en series.json:
  "numeracion"   qué número tiene en la serie cada capítulo de cada fuente (ver numero_en)
  "descartados"  capítulos que no valen: repetidos, sin traducir, incompletos, de otra obra o pegados en tiras (los pone
                 revisar-capitulos.py; con --aceptar pasan a "aceptados" y ya no se vuelven a apartar)
  "descartar"    números que no hacen falta, los dé la fuente que los dé (extras que repiten otro capítulo)
  "fallidos"     los que no se pudieron descargar; se vuelven a intentar pasados unos días
  "obra"         cuál es en los catálogos y, si ha terminado y se sabe, en qué capítulo acaba (se pone al día al sincronizar)
"""
import argparse, base64, fcntl, functools, glob, html, importlib.util, io, json, os, re, sqlite3, subprocess, sys, tempfile, time, urllib.parse, urllib.request, zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import catalogo as cat
from catalogo import mismo_titulo, normalizar, parecido

APP = os.path.dirname(os.path.realpath(__file__))
BASE = os.environ.get("BUSCADOR_DATOS", "/datos")          # lo que guarda: series, cachés y portadas
SUWAYOMI = os.environ.get("SUWAYOMI_URL", "http://suwayomi:4567").rstrip("/")
URL = SUWAYOMI + "/api/graphql"
ESTADO = os.path.join(BASE, "series.json")
CACHE_CI = os.path.join(BASE, "comicinfo-cache.json")
BIBLIO = os.path.join(os.environ.get("BIBLIOTECA", "/biblioteca"), "mangas")
ESPANA = {x for x in re.split(r"[\s,]+", os.environ.get("FUENTES_ESPANA", "")) if x}   # números de fuente, los de --fuentes
MAX_LATAM = 5  # fuentes latinoamericanas de relleno por serie


ENV = {"SUWAYOMI_USER": os.environ.get("SUWAYOMI_USUARIO", ""), "SUWAYOMI_PASS": os.environ.get("SUWAYOMI_CLAVE", "")}
TELEGRAM = os.environ.get("TELEGRAM_TOKEN", ""), os.environ.get("TELEGRAM_CHAT", "")
AUTH = "Basic " + base64.b64encode(f"{ENV['SUWAYOMI_USER']}:{ENV['SUWAYOMI_PASS']}".encode()).decode()


# Con SIMPLE_LOGIN, Suwayomi pide entrar por un formulario: la API de datos exige
# la cookie de sesión, así que se inicia sesión por el formulario y la cookie se guarda en disco.
import http.cookiejar, threading
COOKIES = http.cookiejar.MozillaCookieJar(os.path.join(BASE, ".suwayomi-cookie"))
try:
    COOKIES.load(ignore_discard=True, ignore_expires=True)
except Exception:
    pass
WEB = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(COOKIES))
_cerrojo_login = threading.Lock()


def iniciar_sesion():
    with _cerrojo_login:
        pagina = WEB.open(SUWAYOMI + "/login.html", timeout=30).read().decode()
        m = re.search(r'name="csrf-token" value="([^"]+)"', pagina)
        datos = urllib.parse.urlencode({"user": ENV["SUWAYOMI_USER"], "pass": ENV["SUWAYOMI_PASS"],
                                        "csrf-token": m.group(1) if m else ""}).encode()
        WEB.open(SUWAYOMI + "/login.html", data=datos, timeout=30).read()
        viejo = os.umask(0o077)
        try:
            COOKIES.save(ignore_discard=True, ignore_expires=True)
        finally:
            os.umask(viejo)


def gql(query, variables=None, timeout=90, _reintento=True):
    req = urllib.request.Request(URL, data=json.dumps({"query": query, "variables": variables or {}}).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": AUTH})
    with WEB.open(req, timeout=timeout) as r:
        cuerpo = r.read()
    try:
        d = json.loads(cuerpo)
    except ValueError:          # sin sesión puede devolver la página de login
        d = {"errors": [{"message": "Unauthorized"}]}
    if d.get("errors"):
        msg = d["errors"][0]["message"]
        if _reintento and "Unauthorized" in msg:
            iniciar_sesion()
            return gql(query, variables, timeout, False)
        raise RuntimeError(msg.splitlines()[0][:160])
    return d["data"]


# ---------------------------------------------------------------- estado

def leer_estado():
    if os.path.exists(ESTADO):
        with open(ESTADO) as f:
            est = json.load(f)
        for s in est["series"]:
            if isinstance(s.get("fallidos"), list):     # antes era una lista, y para siempre
                s["fallidos"] = {str(i): {"desde": 0, "veces": 1} for i in s["fallidos"]}
        return est
    return {"series": []}


def guardar_estado(est):
    tmp = ESTADO + ".tmp"
    with open(tmp, "w") as f:
        json.dump(est, f, ensure_ascii=False, indent=1)
    os.replace(tmp, ESTADO)


def ids_de(serie):
    return [m["id"] for m in serie["espana"] + serie["latam"]]


# Lo que se conserva de una serie al volver a buscar sus fuentes
PROPIO = ("fija", "numeracion", "descartados", "descartar", "fallidos", "aceptados", "obra")
ESPERAS = (1, 3, 7, 14, 30)     # días hasta volver a intentar un capítulo que falló, vino sin traducir o a medias


def en_espera(x):
    """Si a un capítulo apartado aún no le toca otro intento. Los repetidos, los de otra obra y las tiras no se vuelven a
    intentar."""
    return x.get("motivo") in ("repetido", "otra obra", "tiras") or time.time() < x["desde"] + ESPERAS[min(x.get("veces", 1), len(ESPERAS)) - 1] * 86400


def apartar(lista, ident, **datos):
    """Apunta un capítulo en «fallidos» o «descartados»; si ya estaba, la próxima espera es más larga."""
    antes = lista.get(str(ident), {})
    lista[str(ident)] = datos | {"desde": int(time.time()), "veces": antes.get("veces", 0) + 1}


def numero_en(serie, m, c):
    """El número que tiene en la serie el capítulo [c] de la fuente [m], o None si esa fuente no vale para él.
    Lo normal es el suyo, salvo lo que diga «numeracion» en series.json:
      a_mano       {"id de capítulo": n}   ese capítulo es el n (para una fuente latina, además, es el que se usa)
      desfases     {"id de fuente": [{"desde": n, "hasta": n, "suma": k}]}   esa fuente va k números por detrás en ese tramo
      latam_desde  {"id de fuente": n}     las latinas solo valen desde ese número suyo; las que no estén, para nada
      titulos      {"id de capítulo": t}   el título que lleva en Kavita, si no debe ser «Capítulo n»
    (Hay obras en las que el 103 de una fuente es el 146,5 de las demás, y fuentes que cuentan como entero un extra y van uno
    por delante desde ahí.)"""
    r, n = serie.get("numeracion", {}), c["chapterNumber"]
    if str(c["id"]) in r.get("a_mano", {}):
        return r["a_mano"][str(c["id"])]
    if "latam_desde" in r and m["id"] not in {x["id"] for x in serie["espana"]} and n < r["latam_desde"].get(str(m["id"]), float("inf")):
        return None
    for d in r.get("desfases", {}).get(str(m["id"]), []):
        if d["desde"] <= n <= d.get("hasta", float("inf")):
            return round(n + d["suma"], 3)
    return n


# ---------------------------------------------------------------- Suwayomi

def fuentes():
    d = gql("{sources{nodes{id name lang}}}")["sources"]["nodes"]
    return [s for s in d if s["lang"] in ("es", "es-419")]


CAIDAS = os.path.join(BASE, ".fuentes-caidas.json")      # {id de fuente: {"desde", "veces"}}, ver apartar()
NO_RESPONDEN = set()


def leer_caidas():
    try:
        with open(CAIDAS) as f:
            return json.load(f)
    except Exception:
        return {}


def en_pie(fs):
    """Las fuentes en las que merece la pena buscar. Las que fallan siempre, dos veces o más en días distintos, descansan unos
    días: cada una agota su plazo y retrasa a las buenas. Las de España se prueban siempre."""
    c = leer_caidas()
    return [f for f in fs if f["id"] in ESPANA or c.get(f["id"], {}).get("veces", 0) < 2 or not en_espera(c[f["id"]])]


def anotar_caidas(probadas):
    """Apunta cuáles han fallado. Si son muchas a la vez no es cosa suya: no hay red, o el servidor va cargado."""
    malas = {f["id"] for f in probadas} & NO_RESPONDEN
    if len(malas) > .3 * len(probadas):
        return
    c = leer_caidas()
    for f in probadas:
        if f["id"] in malas:
            if time.time() - c.get(f["id"], {}).get("desde", 0) > 43200:        # varios fallos en un rato cuentan como uno:
                apartar(c, f["id"])                                             # irá cargada, o nos frena por buscar mucho
        else:
            c.pop(f["id"], None)
    with open(CAIDAS + ".tmp", "w") as f:
        json.dump(c, f, indent=1)
    os.replace(CAIDAS + ".tmp", CAIDAS)


def despertar(extensiones):
    """Las caídas de esas extensiones, recién actualizadas, vuelven a probarse: puede que ya funcionen. Las demás siguen
    descansando (se actualiza alguna casi a diario)."""
    c = leer_caidas()
    if not c:
        return
    suyas = {s["id"] for s in gql("{sources{nodes{id extension{pkgName}}}}")["sources"]["nodes"] if (s["extension"] or {}).get("pkgName") in extensiones}
    with open(CAIDAS + ".tmp", "w") as f:
        json.dump({i: x for i, x in c.items() if i not in suyas}, f, indent=1)
    os.replace(CAIDAS + ".tmp", CAIDAS)


def buscar_en(fuente, *titulos):
    """Lo que encuentra una fuente con cada título. Si falla con uno, no se insiste con los demás."""
    res = []
    for t in titulos:
        try:
            d = gql("mutation($s:LongString!,$q:String){fetchSourceManga(input:{source:$s,type:SEARCH,query:$q,page:1}){mangas{id title thumbnailUrl}}}",
                    {"s": fuente["id"], "q": t}, timeout=25)            # las que funcionan tardan menos de 10
        except Exception:
            NO_RESPONDEN.add(fuente["id"])
            break
        res += [(fuente, m, parecido(t, m["title"])) for m in d["fetchSourceManga"]["mangas"]]
    return res


CAMPOS = "id chapterNumber name scanlator isDownloaded"


SIN_RESPUESTA = set()   # mangas cuya fuente no respondió en esta pasada


def capitulos(manga_id, refrescar=True, timeout=120):
    if refrescar:
        try:
            d = gql("mutation($id:Int!){fetchChapters(input:{mangaId:$id}){chapters{%s}}}" % CAMPOS, {"id": manga_id}, timeout=timeout)
            return d["fetchChapters"]["chapters"]
        except Exception:
            SIN_RESPUESTA.add(manga_id)
    try:
        return gql("query($id:Int!){chapters(condition:{mangaId:$id}){nodes{%s}}}" % CAMPOS, {"id": manga_id})["chapters"]["nodes"]
    except Exception:
        return []


def info_manga(manga_id):
    return gql("query($id:Int!){manga(id:$id){id title inLibrary source{id name lang}}}", {"id": manga_id})["manga"]


def pagina_ok(ruta):
    req = urllib.request.Request(SUWAYOMI + ruta, headers={"Authorization": AUTH})
    try:
        with WEB.open(req, timeout=20) as r:
            return r.status == 200 and r.headers.get("Content-Type", "").startswith("image/") and len(r.read(2048)) > 1000
    except Exception:
        return False


def descargable(caps, limite=45):
    """Comprueba todas las páginas del primer capítulo y del último, en [limite] segundos como mucho: lo normal son cinco, y
    una fuente que tarda minutos en dar unas páginas atascaría el añadido y después la descarga."""
    fin, ex = time.time() + limite, ThreadPoolExecutor(6)
    try:
        for cid in {caps[0]["id"], caps[-1]["id"]}:
            pags = gql("mutation($id:Int!){fetchChapterPages(input:{chapterId:$id}){pages}}", {"id": cid},
                       timeout=max(1, fin - time.time()))["fetchChapterPages"]["pages"]
            if not pags or not all(ex.map(pagina_ok, pags, timeout=max(1, fin - time.time()))):
                return False
        return True
    except Exception:           # no responde, o no le ha dado tiempo
        return False
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def que_es(caps):
    """"novela", "tiras" o "" (páginas de manga), mirando unas páginas del último capítulo.
    novela  hay fuentes que la publican, en páginas de solo texto, con el mismo título que el manga, y como suele tener más
            capítulos se elegiría antes. Una de esas páginas tiene unas 200 palabras; una de manga, menos de 75
    tiras   otras pegan las páginas de diez en diez en una imagen larguísima, que en un lector de páginas no se puede leer"""
    try:
        from PIL import Image
        pags = gql("mutation($id:Int!){fetchChapterPages(input:{chapterId:$id}){pages}}", {"id": caps[-1]["id"]}, timeout=30)["fetchChapterPages"]["pages"]
        palabras, largas = [], 0
        for ruta in [pags[round((len(pags) - 1) * x)] for x in (.35, .5, .65)]:
            with WEB.open(urllib.request.Request(SUWAYOMI + ruta, headers={"Authorization": AUTH}), timeout=20) as r:
                datos = r.read()
            ancho, alto = Image.open(io.BytesIO(datos)).size
            if alto > 2.2 * ancho:
                largas += 1
                continue
            texto = subprocess.run(["tesseract", "-", "-", "-l", "spa", "--psm", "6"], input=datos, capture_output=True, timeout=60,
                                   env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout.decode("utf-8", "replace")
            palabras.append(len(re.findall(r"[a-záéíóúüñ]{4,}", texto.lower())))
        return "tiras" if largas >= 2 else "novela" if len(palabras) >= 2 and sorted(palabras)[-2] > 110 else ""
    except Exception:
        return ""


SIN_CENSURA = re.compile(r"sin\s*censura|uncensor|decensor|descensur|sin\s*censurar", re.I)
NUM_EN_NOMBRE = re.compile(r"cap[ií]tulo\s*(\d+(?:[.,]\d+)?)", re.I)
VARIOS = re.compile(r"cap[ií]tulos\s+(?:del?\s+)?\d+\s*(?:al?|-|–|hasta)\s*\d+", re.I)   # «Capítulos del 43 al 47»: repite los siguientes


def marcar_sin_censura(caps):
    """Los capítulos «(Sin Censura)» se suben a veces con otro número (p. ej. «Capítulo 7.2: Capítulo 7
    (Sin Censura)»). Se les da el número real que dice su nombre y se marcan para que ganen
    a cualquier otra versión de ese número."""
    for c in caps:
        if SIN_CENSURA.search(c.get("name") or ""):
            c["_sc"] = True
            nums = NUM_EN_NOMBRE.findall(c["name"])
            if nums:
                real = float(nums[-1].replace(",", "."))
                if 0 <= real < c["chapterNumber"] or c["chapterNumber"] < 0:
                    c["chapterNumber"] = real
    return caps


def unicos(caps):
    """Un capítulo por número; si hay varias versiones, la sin censura, luego la del grupo
    con más capítulos (a igualdad, la ya descargada)."""
    grupos = Counter(ch.get("scanlator") or "" for ch in caps)
    clave = lambda c: (c.get("_sc", False), not VARIOS.search(c.get("name") or ""), grupos[c.get("scanlator") or ""], c["isDownloaded"])
    elegido = {}
    for ch in caps:
        n = ch["chapterNumber"]
        if n < 0:
            elegido[("x", ch["id"])] = ch
            continue
        actual = elegido.get(n)
        if actual is None or clave(ch) > clave(actual):
            elegido[n] = ch
    return sorted(elegido.values(), key=lambda ch: ch["chapterNumber"])


def cola():
    return gql("{downloadStatus{queue{state tries chapter{id mangaId chapterNumber}}}}")["downloadStatus"]["queue"]


# ---------------------------------------------------------------- sincronización

SALTO_MAX = 10   # un capítulo que salta más de esto sobre el anterior de su fuente y sobre todas las demás es un error


def numeros_erroneos(todos):
    """IDs de capítulos con numeración absurda: dan un salto de más de SALTO_MAX respecto al capítulo
    anterior de su propia fuente y además superan lo que tiene cualquier otra fuente
    (p. ej. «Capítulo 100001» o un «401» cuando todas las demás van por el 386)."""
    malos = set()
    maximos = [max([c["chapterNumber"] for c in caps] or [-1]) for caps in todos]
    for i, caps in enumerate(todos):
        otras = max([mx for j, mx in enumerate(maximos) if j != i] or [-1])
        if otras < 0:
            continue
        previo = None
        for c in sorted((c for c in caps if c["chapterNumber"] >= 0), key=lambda c: c["chapterNumber"]):
            n = c["chapterNumber"]
            if previo is not None and n > otras + 1 and n - previo > SALTO_MAX:
                malos.update(x["id"] for x in caps if x["chapterNumber"] >= n)
                break
            previo = n
    return malos


RACHA = 4


def otras_versiones(todos):
    """IDs de los sueltos que no son extras: hay fuentes que suben otra versión de cada capítulo (en color, casi siempre)
    como 140.5, 141.5, 142.5… Van en rachas, tienen al lado su capítulo entero y la mayoría de las fuentes no los tiene."""
    hay = [{round(c["chapterNumber"], 3) for c in caps} for caps in todos]
    malos = set()
    for caps, nums in zip(todos, hay):
        rachas = {}                                                     # {decimales: [[enteros seguidos que los tienen], …]}
        for n in sorted(x for x in nums if x >= 0 and x != int(x) and int(x) in nums):
            r = rachas.setdefault(round(n - int(n), 3), [])
            if r and r[-1][-1] == int(n) - 1:
                r[-1].append(int(n))
            else:
                r.append([int(n)])
        de_mas = {round(e + resto, 3) for resto, r in rachas.items() if max(map(len, r)) >= RACHA for x in r if len(x) > 1 for e in x}
        for c in caps:
            n = round(c["chapterNumber"], 3)
            if n in de_mas and 2 * sum(n in x for x in hay) < sum(int(n) in x for x in hay):
                malos.add(c["id"])
    return malos


def enteros(caps, malos=()):
    """{número: capítulo}, sin los sueltos (12.5) ni los de [malos]."""
    return {int(c["chapterNumber"]): c for c in caps if c["chapterNumber"] >= 1 and c["chapterNumber"] == int(c["chapterNumber"]) and c["id"] not in malos}


@functools.lru_cache(None)
def revisor():
    """revisar-capitulos.py, que es quien compara páginas. Solo se carga cuando hace falta: él también carga este programa."""
    s = importlib.util.spec_from_file_location("revisor", os.path.join(APP, "revisar-capitulos.py"))
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


def mismo_capitulo(c, d):
    """¿Son el mismo, por el dibujo? None si no se puede saber."""
    return revisor().mismo(c, d)


def leer_paginas(por_fuente, segundos):
    """Lee unas páginas de esos capítulos, de varias fuentes a la vez y de uno en uno en cada una: después, compararlos es
    inmediato. Devuelve los ids de los que ha dado tiempo a leer."""
    fin, leidos, huellas = time.time() + segundos, set(), revisor().huellas_web

    def una(caps):
        for c in caps:
            if time.time() < fin:
                huellas(c)
                leidos.add(c["id"])
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(una, por_fuente))
    return leidos


def numeran_distinto(fuentes, fin=None, segundos=75):
    """Las claves de las fuentes [(clave, capítulos)] que no numeran como las demás. Hay webs que cuentan como un capítulo más
    cada extra y cada parte (132 donde las demás van por el 122): parecen las más completas, y cada número suyo es otro
    capítulo. Lo dicen las páginas de cuatro números repartidos, dos de ellos los últimos, porque a veces solo se descuadra el
    final (los dos desenlaces de BTOOOM!, que cada una pone en un orden). Manda la mayoría o, si se sabe que la obra acaba en
    [fin], las que acaban ahí. Tienen que ser otros al menos dos: uno puede estar mal subido."""
    malos = numeros_erroneos([caps for _, caps in fuentes])
    tiene = {k: enteros(caps, malos) for k, caps in fuentes}
    veces = Counter(n for t in tiene.values() for n in t)
    hasta, numeros = fin or max((n for n, v in veces.items() if v >= max(2, (len(tiene) + 1) // 2)), default=0), []
    for desde in (hasta, hasta - 1, round(hasta * .8), round(hasta * .5)):
        numeros += [n for n in range(desde, max(0, desde - 5), -1) if n not in numeros and veces[n] >= 2][:1]
    if len(numeros) < 2:
        return set()
    leidos = leer_paginas([[tiene[k][n] for n in numeros if n in tiene[k]] for k in tiene], segundos)
    bien, mal = Counter(), Counter()

    def peso(g):
        return sum(max(tiene[k]) == fin for k in g), len(g)

    for n in numeros:
        ks = [k for k in tiene if n in tiene[k] and tiene[k][n]["id"] in leidos]
        r = {(j, k): mismo_capitulo(tiene[j][n], tiene[k][n]) for i, k in enumerate(ks) for j in ks[:i]}
        grupos = []                                                     # las que tienen el mismo capítulo con ese número
        for k in ks:
            if any(v is not None for par, v in r.items() if k in par):          # si no, no se han podido ver sus páginas
                juntos = [g for g in grupos if any(r.get((j, k)) for j in g)]
                grupos = [g for g in grupos if g not in juntos] + [{k}.union(*juntos)]
        grupos.sort(key=peso, reverse=True)
        if not grupos or len(grupos) > 1 and peso(grupos[0]) == peso(grupos[1]) or not peso(grupos[0])[0] and len(grupos[0]) < 2:
            continue                                                            # no hay mayoría
        for g in grupos:
            for k in g:
                (bien if g is grupos[0] else mal)[k] += 1
    return {k for k in tiene if mal[k] >= 2 and mal[k] >= bien[k]}


def primeras_partes(todos, espana=0):
    """IDs de los que sobran cuando la primera parte de un capítulo tiene dos números: unas fuentes lo dan como 10 y 10.2, y otras
    como 10.1 y 10.2. Manda la fuente de España, si no la que ya está en el disco y si no la de más prioridad. Un entero junto a
    sus partes no se toca: pueden ser extras, y eso lo dice la revisión, que mira las páginas."""
    hay = [{round(c["chapterNumber"], 3) for c in caps} for caps in todos]
    grupos = {}
    for i, caps in enumerate(todos):                                    # hay fuentes que juntan lo de varios grupos
        for c in caps:
            grupos.setdefault((i, c.get("scanlator")), set()).add(round(c["chapterNumber"], 3))
    malos = set()
    for e in {int(n) for nums in hay for n in nums if n >= 1}:
        una, dos = round(e + .1, 3), round(e + .2, 3)
        con_dos = [nums for nums in grupos.values() if dos in nums]
        if not any(e in n and una not in n for n in con_dos) or not any(una in n and e not in n for n in con_dos):
            continue
        en_disco = [any(c["isDownloaded"] and round(c["chapterNumber"], 3) in (e, una) for c in caps) for caps in todos]
        manda = min((i for i, nums in enumerate(hay) if nums & {e, una}), key=lambda i: (i >= espana, not en_disco[i], i))
        if not {e, una} <= hay[manda]:
            sobra = una if e in hay[manda] else e
            malos.update(c["id"] for caps in todos for c in caps if round(c["chapterNumber"], 3) == sobra)
    return malos


def plan_serie(serie, refrescar=True):
    """Devuelve (deseados, a_borrar): por número, el capítulo de la fuente de más prioridad. Entre las
    latinoamericanas gana el que ya está en disco: solo lo sustituye el de España."""
    malos = {int(i): x for i, x in serie.get("descartados", {}).items() if en_espera(x)}
    fallidos = {int(i) for i, x in serie.get("fallidos", {}).items() if en_espera(x)} | set(malos)
    descartar = set(serie.get("descartar", []))   # números que cubre otra versión (p. ej. un tomo único sin censura)
    orden = serie["espana"] + serie["latam"]
    with ThreadPoolExecutor(6) as ex:
        todos = [marcar_sin_censura(c) for c in ex.map(lambda m: capitulos(m["id"], refrescar), orden)]
    fuera = []            # los que no tienen sitio en la numeración de la serie
    contexto = []
    for i, m in enumerate(orden):
        for c in todos[i]:
            c["_n"] = numero_en(serie, m, c)
        contexto.append([c if c["_n"] is None else c | {"chapterNumber": c["_n"]} for c in todos[i]])
        fuera += [(c, m) for c in todos[i] if c["_n"] is None]
        todos[i] = [c for c in contexto[i] if c["_n"] is not None]
    erroneos = numeros_erroneos(contexto)
    fallidos |= erroneos | {i for i in otras_versiones(todos) if i not in serie.get("aceptados", [])}
    valen = [[c for c in caps if c["id"] not in fallidos and c["chapterNumber"] not in descartar] for caps in todos]
    fallidos |= {i for i in primeras_partes(valen, len(serie["espana"])) if i not in serie.get("aceptados", [])}
    deseado = {}          # número -> (capítulo, manga)
    sin_numero = []
    # Primero las versiones sin censura (de cualquier fuente, por prioridad); luego el resto y, si un número
    # solo está en un archivo con varios capítulos seguidos, ese.
    for solo_sc, varios in ((True, False), (False, False), (False, True)):
        antes = set(deseado)
        for prio, (m, caps) in enumerate(zip(orden, todos)):
            latina = prio >= len(serie["espana"])
            for c in unicos([c for c in caps if c["id"] not in fallidos]):
                if solo_sc and not c.get("_sc") or varios != bool(VARIOS.search(c.get("name") or "")):
                    continue
                n = c["chapterNumber"]
                if n in descartar:
                    continue
                if n < 0:
                    if prio == 0 and not solo_sc:
                        sin_numero.append((c, m))
                elif n not in deseado:
                    deseado[n] = (c, m)
                elif latina and n not in antes and c["isDownloaded"] and not deseado[n][0]["isDownloaded"] and deseado[n][1] in serie["latam"]:
                    deseado[n] = (c, m)
    ids_deseados = {c["id"] for c, _ in deseado.values()} | {c["id"] for c, _ in sin_numero}
    # Con «descartar», la fuente principal trae la obra completa: lo descartado se borra cuando ya está en disco.
    completa_en_disco = bool(todos and todos[0]) and all(c["isDownloaded"] for c in unicos([c for c in todos[0] if c["id"] not in fallidos]))
    a_borrar = []
    for m, caps in zip(orden, todos):
        for c in caps:
            n = c["chapterNumber"]
            if c["isDownloaded"] and (c["id"] in erroneos or (n in descartar and completa_en_disco)
                                      or malos.get(c["id"], {}).get("motivo") in ("repetido", "idioma", "otra obra")):
                a_borrar.append((c, m))
                continue
            if not c["isDownloaded"] or c["id"] in ids_deseados or n < 0:
                continue
            d = deseado.get(n)
            if d and d[0]["isDownloaded"]:   # solo si la versión buena ya está en disco
                a_borrar.append((c | {"_sustituido": True}, m))
    if all(c["isDownloaded"] for c, _ in deseado.values()):     # y estos, cuando no falte nada por bajar
        a_borrar += [(c, m) for c, m in fuera if c["isDownloaded"]]
    return list(deseado.values()) + sin_numero, a_borrar


AVISAR_NOVEDADES = False   # solo en la sincronización periódica


def sincronizar_serie(serie, encolados, simular=False, refrescar=True, descargar=True):
    deseados, a_borrar = plan_serie(serie, refrescar)
    # Lo que se cambia por otra versión no se borra hasta que la nueva está revisada: si saliera mala, haría falta la que había.
    # Al terminar, revisar-capitulos.py vuelve a pasar por aquí
    if any(c.get("_sustituido") for c, _ in a_borrar) and sin_revisar(set(ids_de(serie))):
        a_borrar = [(c, m) for c, m in a_borrar if not c.get("_sustituido")]
    faltan = [(c, m) for c, m in deseados if not c["isDownloaded"] and c["id"] not in encolados]
    por_fuente = Counter(m["fuente"] for c, m in faltan)
    borrar_fuente = Counter(m["fuente"] for c, m in a_borrar)
    resumen = f"{serie['titulo']}: {len(deseados)} capítulos"
    if por_fuente:
        resumen += " · a descargar " + ", ".join(f"{v} de {k}" for k, v in por_fuente.items())
    if borrar_fuente:
        resumen += " · a sustituir " + ", ".join(f"{v} de {k}" for k, v in borrar_fuente.items())
    print(resumen, flush=True)
    if simular:
        return 0
    nuevos = [(c, m) for c, m in faltan if str(c["id"]) not in {**serie.get("fallidos", {}), **serie.get("descartados", {})}]
    if nuevos and descargar and AVISAR_NOVEDADES:
        esp = sum(1 for c, m in nuevos if m["fuente"].endswith(" ES"))
        avisar(f"🆕 {serie['titulo']}: {len(nuevos)} capítulos en camino" + (f" ({esp} en español de España)" if esp else ""))
    if a_borrar and AVISAR_NOVEDADES:
        avisar(f"🧹 {serie['titulo']}: {len(a_borrar)} capítulos repetidos o mal numerados retirados")
    if faltan and descargar:
        gql("mutation($ids:[Int!]!){enqueueChapterDownloads(input:{ids:$ids}){clientMutationId}}", {"ids": [c["id"] for c, _ in faltan]})
    for i in range(0, len(a_borrar), 25):       # por tandas: Suwayomi tarda, y con muchos a la vez se agotaba el tiempo
        gql("mutation($ids:[Int!]!){deleteDownloadedChapters(input:{ids:$ids}){clientMutationId}}",
            {"ids": [c["id"] for c, _ in a_borrar[i:i + 25]]}, timeout=300)
    return len(faltan) if descargar else 0


def revisar_fallos(est):
    """Capítulos en ERROR: se apartan unos días y se sacan de la cola; mientras tanto se pide ese
    número a la siguiente fuente de la lista. Antes era para siempre: una fuente caída un rato (o la
    de España) no se volvía a usar para esos capítulos."""
    q = cola()
    malos = [x for x in q if x["state"] == "ERROR"]
    for x in malos:
        for s in est["series"]:
            if x["chapter"]["mangaId"] in ids_de(s):
                apartar(s.setdefault("fallidos", {}), x["chapter"]["id"])
    if malos:
        gql("mutation($ids:[Int!]!){dequeueChapterDownloads(input:{ids:$ids}){clientMutationId}}", {"ids": [x["chapter"]["id"] for x in malos]})
        avisar(f"⚠️ {len(malos)} capítulos no se pudieron descargar: se pedirán a la siguiente fuente y se volverán a intentar")
    return {x["chapter"]["id"] for x in q if x["state"] != "ERROR"}


REINTENTOS = os.path.join(BASE, ".reintentos.json")


def reintentar_errores(tanda=12, maximo=4):
    """(tareas.py, cada 5 min) Vuelve a pedir lo que ha fallado, unos pocos de cada fuente cada vez: casi siempre es que
    nos frena por pedir muy seguido. Antes se quedaba en error hasta la sincronización, que puede tardar seis horas. Lo que
    falle [maximo] veces se aparta y se pide a la siguiente fuente."""
    q = cola()
    malos = [x["chapter"] for x in q if x["state"] == "ERROR"]
    if not malos:
        return
    try:
        with open(REINTENTOS) as f:
            veces = json.load(f)
    except Exception:
        veces = {}
    en_cola = {str(x["chapter"]["id"]) for x in q}
    veces = {i: n for i, n in veces.items() if i in en_cola}
    otra, por = [], Counter()
    for c in sorted(malos, key=lambda c: c["chapterNumber"]):
        if veces.get(str(c["id"]), 0) < maximo and por[c["mangaId"]] < tanda:
            por[c["mangaId"]] += 1
            veces[str(c["id"])] = veces.get(str(c["id"]), 0) + 1
            otra.append(c["id"])
    with open(REINTENTOS + ".tmp", "w") as f:
        json.dump(veces, f)
    os.replace(REINTENTOS + ".tmp", REINTENTOS)
    if otra:
        gql("mutation($ids:[Int!]!){dequeueChapterDownloads(input:{ids:$ids}){clientMutationId}}", {"ids": otra})
        gql("mutation($ids:[Int!]!){enqueueChapterDownloads(input:{ids:$ids}){clientMutationId}}", {"ids": otra})
        arrancar_descargas()
        print(time.strftime("%F %T"), f"{len(otra)} capítulos que habían fallado, pedidos otra vez", flush=True)
    elif malos:
        with open(os.path.join(BASE, ".manga.lock"), "w") as candado:
            try:
                fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:             # ya se hará a la próxima
                return
            est = leer_estado()
            encolados = revisar_fallos(est)
            de = {c["mangaId"] for c in malos}
            if sum(sincronizar_serie(s, encolados, refrescar=False) for s in est["series"] if de & set(ids_de(s))):
                arrancar_descargas()
            guardar_estado(est)
        enviar_avisos()


# ---------------------------------------------------------------- avisos y mantenimiento

AVISOS = []


def avisar(texto):
    AVISOS.append(texto)
    print("AVISO:", texto, flush=True)


def enviar_avisos(titulo="📚 Manga"):
    """Envía los avisos acumulados por Telegram (TELEGRAM_TOKEN y TELEGRAM_CHAT). Sin ellos, solo quedan en el registro."""
    token, chat = TELEGRAM
    if not AVISOS or not token or not chat:
        return
    texto = (titulo + "\n" + "\n".join(AVISOS))[:4000]
    datos = urllib.parse.urlencode({"chat_id": chat, "text": texto}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=datos, timeout=30)
        AVISOS.clear()
    except Exception as e:
        print("No se pudo enviar el aviso por Telegram:", type(e).__name__)   # sin la dirección, que lleva el token


def actualizar_extensiones():
    """Refresca el índice de extensiones de Suwayomi e instala las versiones nuevas de las extensiones."""
    try:
        gql("mutation{fetchExtensions(input:{}){clientMutationId}}", timeout=180)
        ex = gql("{extensions(condition:{isInstalled:true}){nodes{pkgName name hasUpdate}}}")["extensions"]["nodes"]
    except Exception as e:
        print("No se pudo revisar las extensiones:", e)
        return
    hechas, malas, puestas = [], [], set()
    for e in [x for x in ex if x["hasUpdate"]]:
        try:
            gql("mutation($p:String!){updateExtension(input:{id:$p,patch:{update:true}}){clientMutationId}}", {"p": e["pkgName"]}, timeout=180)
            hechas.append(e["name"])
            puestas.add(e["pkgName"])
        except Exception:
            malas.append(e["name"])
    if hechas:
        despertar(puestas)
        avisar("🔄 Extensiones actualizadas: " + ", ".join(sorted(set(hechas))))
    if malas:
        avisar("⚠️ No se pudieron actualizar: " + ", ".join(sorted(set(malas))))


def revisar_disco():
    st = os.statvfs(BIBLIO)
    uso = 100 - st.f_bavail * 100 // st.f_blocks
    if uso >= 85:
        avisar(f"💾 El disco de datos está al {uso} %")


def escapar(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def reescribir_cbz(ruta, xml=None, quitar=()):
    """Cambia la ficha de un capítulo, o le quita páginas."""
    st = os.stat(ruta)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(ruta), suffix=".tmp")
    os.close(fd)
    try:
        with zipfile.ZipFile(ruta) as zin, zipfile.ZipFile(tmp, "w") as zout:
            for it in zin.infolist():
                if it.filename in quitar:
                    continue
                datos = zin.read(it.filename)
                if it.filename == "ComicInfo.xml":
                    datos = xml.encode("utf-8") if xml else re.sub(rb"<PageCount>(\d+)</PageCount>", lambda m: b"<PageCount>%d</PageCount>" % (int(m[1]) - len(quitar)), datos)
                zout.writestr(it, datos)
        os.chown(tmp, st.st_uid, st.st_gid)
        os.chmod(tmp, st.st_mode)
        os.replace(tmp, ruta)
    except BaseException:           # una página dañada, el disco lleno…: que no se quede a medias en la biblioteca
        os.unlink(tmp)
        raise


def nombre_valido(t):
    """Como nombra Suwayomi las carpetas y los archivos: sin los signos que no admite FAT."""
    return re.sub(r'[\x00-\x1f"*/:<>?\\|\x7f]', "_", t.strip(". "))[:240] or "(invalid)"


def carpeta_de(fuente):
    """La carpeta de los mangas en la que Suwayomi guarda lo de esa fuente."""
    return nombre_valido(f"{fuente['name']} ({fuente['lang'].upper()})")


def capitulos_y_rutas(manga_id, solo_bajados=False):
    """Los capítulos de una ficha con el archivo que tiene (o tendría) cada uno, en «ruta», desde la carpeta de los mangas.
    El enlace no sirve para reconocerlos: cambia cuando la fuente cambia de dominio."""
    d = gql("query($i:Int!){manga(id:$i){title source{name lang}} chapters(condition:{mangaId:$i%s}){nodes{id chapterNumber name scanlator isDownloaded}}}"
            % (",isDownloaded:true" if solo_bajados else ""), {"i": manga_id})
    f, caps = d["manga"], marcar_sin_censura(d["chapters"]["nodes"])
    carpeta = os.path.join(carpeta_de(f["source"]), nombre_valido(f["title"])) if f and f["source"] else "?"
    for c in caps:
        c["ruta"] = os.path.join(carpeta, nombre_valido((c["scanlator"] + "_" if c["scanlator"] else "") + c["name"]) + ".cbz")
    return caps


def numerados(est):
    """{ruta: (número, título o None)} de los capítulos en disco de las series con «numeracion» en series.json."""
    res = {}
    for s in est["series"]:
        titulos = s.get("numeracion", {}).get("titulos", {})
        for m in s["espana"] + s["latam"] if s.get("numeracion") else ():
            for c in capitulos_y_rutas(m["id"], solo_bajados=True):
                n = numero_en(s, m, c)
                if n is not None:
                    res[c["ruta"]] = (n, titulos.get(str(c["id"])) or (f"Capítulo {n:g}" if n != c["chapterNumber"] else None))
    return res


def unificar_series(est):
    """Pone en el ComicInfo de cada CBZ el título común de la serie para que Kavita
    junte en una sola serie los capítulos de distintas fuentes, y el número que tiene en ella.
    De qué serie es cada uno lo dice su carpeta, que lleva el nombre de la fuente y el título de la ficha. El que trae dentro no basta: puede ser
    el común de una serie que después se ha juntado con otra, y hay obras distintas que se llaman igual en dos fuentes."""
    puestos = numerados(est)
    con_numeros = {normalizar(m["titulo"]) for s in est["series"] if s.get("numeracion") for m in s["espana"] + s["latam"]}
    firma = json.dumps(sorted(puestos.items()))
    mapa, de_carpeta = {}, {}
    for s in est["series"]:
        for m in s["espana"] + s["latam"]:
            mapa[normalizar(m["titulo"])] = s["titulo"]
            clave = normalizar(m["fuente"].removesuffix(" ES")), nombre_valido(m["titulo"])             # la de «Uno ES» es «Uno (ES)»
            de_carpeta[clave] = s["titulo"] if de_carpeta.get(clave) in (None, s["titulo"]) else ""     # si la tienen dos, no se sabe
    cache = {}
    if os.path.exists(CACHE_CI):
        with open(CACHE_CI) as f:
            cache = json.load(f)
    if cache.get("version") != 3:       # antes no se apuntaba la serie ni el número, ni se reconocían los títulos con «&»: se repasa todo una vez
        cache = {}
    releer = con_numeros if cache.get("numeracion") != firma else set()
    cambiados = 0
    for ruta in glob.glob(os.path.join(BIBLIO, "*", "*", "*.cbz")):
        mt, (fuente, carpeta) = os.path.getmtime(ruta), ruta.split(os.sep)[-3:-1]
        suyo, visto = de_carpeta.get((normalizar(fuente.rpartition(" (")[0].removesuffix(" ES")), carpeta)), cache.get(ruta, [0, ""])
        al_dia = visto[0] == mt and (not suyo or visto[1] in ("", escapar(suyo)))           # sin título dentro no hay nada que cambiar
        if al_dia and not SIN_CENSURA.search(os.path.basename(ruta)) and normalizar(carpeta) not in releer:
            continue
        nuevo = ""
        try:
            with zipfile.ZipFile(ruta) as z:
                xml = z.read("ComicInfo.xml").decode("utf-8")
            nuevo = xml
            m = re.search(r"<Series>(.*?)</Series>", nuevo, re.S)
            if m:
                bueno = suyo or mapa.get(normalizar(html.unescape(m.group(1))))
                if bueno and escapar(bueno) != m.group(1):
                    nuevo = nuevo.replace(m.group(0), f"<Series>{escapar(bueno)}</Series>")
            t, num = re.search(r"<Title>(.*?)</Title>", nuevo, re.S), re.search(r"<Number>(.*?)</Number>", nuevo, re.S)
            puesto = puestos.get(os.path.relpath(ruta, BIBLIO))
            if puesto and t and num:
                nuevo = nuevo.replace(num.group(0), f"<Number>{puesto[0]:g}</Number>")
                if puesto[1]:
                    nuevo = nuevo.replace(t.group(0), f"<Title>{escapar(puesto[1])}</Title>")
            elif t and num:
                c = marcar_sin_censura([{"name": t.group(1), "chapterNumber": float(num.group(1) or -1)}])[0]
                if c.get("_sc") and c["chapterNumber"] != float(num.group(1) or -1):
                    real = c["chapterNumber"]
                    nuevo = nuevo.replace(num.group(0), f"<Number>{int(real) if real == int(real) else real}</Number>")
            if nuevo != xml:
                reescribir_cbz(ruta, nuevo)
                cambiados += 1
                mt = os.path.getmtime(ruta)
        except Exception:
            pass
        cache[ruta] = [mt] + [x[1] if (x := re.search(f"<{campo}>(.*?)</{campo}>", nuevo, re.S)) else "" for campo in ("Series", "Number")]
    cache = {k: v for k, v in cache.items() if os.path.exists(k)} | {"numeracion": firma, "version": 3}
    with open(CACHE_CI, "w") as f:
        json.dump(cache, f)
    if cambiados:
        print(f"ComicInfo corregido en {cambiados} capítulos")


def repetidos():
    """Los archivos que tienen el mismo número que otro de su serie, tal como los dejó unificar_series."""
    grupos = {}
    if os.path.exists(CACHE_CI):
        with open(CACHE_CI) as f:
            for ruta, x in json.load(f).items():
                if isinstance(x, list):
                    carpeta, nombre = os.path.split(ruta)
                    serie = html.unescape(x[1]) or os.path.basename(carpeta)
                    grupos.setdefault((normalizar(serie) or serie, x[2] or nombre), []).append(ruta)
    return sorted(r for g in grupos.values() if len(g) > 1 for r in g)


def unificar_antes_de_escanear(espera=60):
    """(kavita-escanear.py) Lo recién bajado lleva el título que le da cada fuente: si Kavita lo ve así, «Kimetsu no Yaiba» y
    «Demon Slayer: Kimetsu no Yaiba» son dos series hasta la próxima sincronización."""
    with open(os.path.join(BASE, ".manga.lock"), "w") as candado:
        for _ in range(espera):
            try:
                fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
                unificar_series(leer_estado())
                return True
            except BlockingIOError:
                time.sleep(1)
    return False


def adoptar_sueltas(est):
    """Series añadidas a la biblioteca desde la web de Suwayomi: se incorporan con búsqueda completa."""
    conocidas = {i for s in est["series"] for i in ids_de(s)}
    lib = gql("{mangas(condition:{inLibrary:true}){nodes{id title}}}")["mangas"]["nodes"]
    for m in lib:
        if m["id"] in conocidas:
            continue
        print(f"Serie nueva en la biblioteca: {m['title']} → buscando fuentes", flush=True)
        try:
            anadir(m["title"], est, incluir=m["id"])
        except SystemExit:
            pass
        conocidas = {i for s in est["series"] for i in ids_de(s)}


def ordenar_biblioteca(series):
    """En la biblioteca de Suwayomi solo queda la fuente principal de cada serie; las demás
    siguen funcionando como relleno, pero no aparecen repetidas."""
    for s in series:
        for n, i in enumerate(ids_de(s)):
            gql("mutation($id:Int!,$v:Boolean!){updateManga(input:{id:$id,patch:{inLibrary:$v}}){clientMutationId}}",
                {"id": i, "v": n == 0})


def avisar_fuentes_caidas(est, caidas):
    """Avisa solo cuando cambia la lista de fuentes caídas (nuevas caídas o recuperadas)."""
    antes = set(est.get("fuentes_caidas", []))
    ahora = set(caidas)
    if ahora - antes:
        avisar("📡 Fuentes principales que han dejado de responder: " + ", ".join(sorted(ahora - antes)))
    if antes - ahora:
        avisar("✅ Fuentes que vuelven a responder: " + ", ".join(sorted(antes - ahora)))
    est["fuentes_caidas"] = sorted(ahora)


def paso_seguro(nombre, funcion, *args):
    """Ejecuta un paso del mantenimiento sin que un fallo corte la sincronización."""
    try:
        return funcion(*args)
    except Exception as e:
        avisar(f"❌ Error en {nombre}: {str(e)[:200]}")
        print(f"error en {nombre}: {e}", flush=True)


def estado_descargas():
    """(estado del descargador, capítulos pendientes en cola sin contar los que dan ERROR)."""
    d = gql("{downloadStatus{state queue{state}}}", timeout=60)["downloadStatus"]
    return d["state"], sum(1 for x in d["queue"] if x["state"] != "ERROR")


def arrancar_descargas():
    """Arranca el descargador de Suwayomi solo si hace falta. En la v2.4, startDownloader espera
    30 s y da «Timed out» aunque haya arrancado, así que primero se mira downloadStatus (instantáneo):
    si ya está STARTED o la cola está vacía, no se llama. Si no, se pide y se vuelve a mirar el estado."""
    for intento in range(1, 4):
        try:
            estado, pendientes = estado_descargas()
            if estado == "STARTED" or not pendientes:
                if intento > 1:
                    print("El descargador ya está en marcha", flush=True)
                return True
        except Exception as e:
            print(f"No se pudo leer el estado de las descargas: {e}", flush=True)
        if intento == 1:
            time.sleep(3)   # al encolar, Suwayomi suele arrancar solo
            try:
                estado, pendientes = estado_descargas()
                if estado == "STARTED" or not pendientes:
                    return True
            except Exception:
                pass
        try:
            gql("mutation{startDownloader(input:{}){clientMutationId}}", timeout=45)
        except Exception as e:
            print(f"startDownloader (intento {intento}/3): {str(e)[:100]}", flush=True)
        time.sleep(5)
    try:
        if estado_descargas()[0] == "STARTED":
            return True
    except Exception:
        pass
    avisar("⚠️ Suwayomi no arranca las descargas; se reintentará en la próxima sincronización")
    return False


def poner_al_dia_las_obras(est):
    """Las que seguían saliendo pueden haber terminado. Se apunta en qué capítulo: los que vengan detrás son especiales, y la revisión
    ya no los toma por incompletos. Si AniList no responde, será la próxima vez."""
    abiertas = {s["obra"]["id"]: s for s in est["series"] if s.get("obra") and s["obra"]["estado"] not in ("terminada", "cancelada")}
    for i, x in (cat.si_puede("AniList", cat.de_varias, abiertas) or {}).items():
        serie = abiertas[i]
        if x["estado"] and x["estado"] != serie["obra"]["estado"]:
            topes = [max(enteros([c | {"chapterNumber": n} for c in capitulos(m["id"], False) if (n := numero_en(serie, m, c)) is not None]), default=0)
                     for m in serie["espana"] + serie["latam"]]
            serie["obra"] = {"id": i, "estado": x["estado"], "capitulos": cat.cuantos_son(cat.completa(x), topes)}
            print(f"{serie['titulo']}: ahora está {x['estado']}", flush=True)


def sincronizar(est, simular=False):
    global AVISAR_NOVEDADES
    try:
        if not simular:
            paso_seguro("la actualización de extensiones", actualizar_extensiones)
            paso_seguro("la adopción de series sueltas", adoptar_sueltas, est)
            AVISAR_NOVEDADES = True
            encolados = paso_seguro("la revisión de fallos", revisar_fallos, est) or set()
        else:
            encolados = {x["chapter"]["id"] for x in cola()}
        total = 0
        for s in est["series"]:
            try:
                total += sincronizar_serie(s, encolados, simular)
            except Exception as e:
                avisar(f"❌ {s['titulo']}: error al sincronizar ({e})")
        if simular:
            caidas = sorted({m["fuente"] for s in est["series"] for m in s["espana"] + s["latam"][:1] if m["id"] in SIN_RESPUESTA})
            print("fuentes caídas ahora:", caidas, "| guardadas:", est.get("fuentes_caidas", []), flush=True)
            return
        caidas = sorted({m["fuente"] for s in est["series"] for m in s["espana"] + s["latam"][:1] if m["id"] in SIN_RESPUESTA})
        avisar_fuentes_caidas(est, caidas)
        paso_seguro("el estado de las obras", poner_al_dia_las_obras, est)
        guardar_estado(est)
        paso_seguro("la revisión del disco", revisar_disco)
        paso_seguro("la ordenación de la biblioteca", ordenar_biblioteca, est["series"])
        if total:
            paso_seguro("el arranque de las descargas en Suwayomi", arrancar_descargas)
        paso_seguro("la unificación de series", unificar_series, est)
    except Exception as e:
        avisar(f"❌ La sincronización se ha interrumpido: {str(e)[:200]}")
        raise
    finally:
        if not simular:
            enviar_avisos()


# ---------------------------------------------------------------- añadir

def entrada(f, m):
    return {"id": m["id"], "titulo": m["title"], "fuente": f["name"] + (" ES" if f["id"] in ESPANA else "")}


NOTAS = re.compile(r"\s*[(\[].*?[)\]]\s*|\s+(?:manga|manhwa|manhua)$", re.I)     # lo que le añade la web: «… (Español)», «… Manga»


def se_llama(titulo, obra):
    """¿Tiene esa obra ese título? Basta con lo que va antes de los dos puntos si ninguna otra empieza igual: «Frieren» es «Frieren:
    Beyond Journey's End», pero «Sword Art Online» puede ser cualquiera de sus arcos."""
    titulos = cat.titulos(obra)[1]
    for t in list(titulos):
        corto = normalizar(t.split(":")[0])
        if ":" in t and not any(a == corto or a.startswith(corto + " ") for a in obra.get("ajenos", ())):
            titulos.append(corto)
    return any(mismo_titulo(titulo, t) for t in titulos)


def cual_es(titulo, obras):
    """De unas obras que se llaman así, cuál es, o None si no está claro. Antes la que lo lleva de título principal, luego la que lo
    tiene de apodo y al final la que solo se llama casi igual; entre varias, la más conocida. Un apodo puede ser de muchas, y entonces
    tiene que serlo con diferencia: «ReZero» lo es de tres partes de la misma historia."""
    def junto(t):
        return normalizar(t).replace(" ", "")

    def lugar(x):
        return 0 if junto(titulo) in map(junto, (x["titulo"], x["ingles"])) else 1 if junto(titulo) in map(junto, cat.titulos(x)[1]) else 2

    mejor = min(map(lugar, obras))
    a, *resto = sorted((x for x in obras if lugar(x) == mejor), key=lambda x: -x["popularidad"])
    return a if not resto or mejor == 0 or a["popularidad"] > 5 * resto[0]["popularidad"] else None


def identificar(titulo, ident=None, exacto=False):
    """La ficha completa (ver catalogo.py) de la obra que se busca, o None si ningún catálogo la conoce. [exacto]: el título es el
    de una ficha o una serie, sin erratas ni a medias, así que una obra que solo se le parece es otra («La princesa y el dragón»
    acababa siendo «El hogar de la brisa y el dragón»)."""
    if ident:
        try:
            return cat.obra(ident)
        except Exception as e:
            print(f"No se puede leer la ficha de la obra: {str(e)[:100]}", flush=True)
            fallar("no responde el catálogo de obras; prueba dentro de un rato")
    lista = cat.obras(titulo, 5)
    asi = [x for x in lista if se_llama(titulo, x)] if exacto else []
    x = cual_es(titulo, asi) if asi else next(iter(lista), None)        # si no, la más probable: puede que otro catálogo sí la llame así
    x = cat.completa(x) if x else None
    if not exacto or x and se_llama(titulo, x):
        return x
    sin_notas = NOTAS.sub(" ", titulo).strip()                          # con ellas, los catálogos no encuentran nada
    return identificar(sin_notas, exacto=True) if sin_notas not in ("", titulo) else None


def titulos_de(serie):
    """Los títulos que se le conocen a una serie de la biblioteca."""
    ident = serie.get("obra", {}).get("id")
    x = cat.si_puede("El catálogo", cat.obra, ident) if ident else identificar(serie["titulo"], exacto=True)
    return cat.titulos(x)[1] if x else []


def buscar_todo(titulo, obra=None):
    """Busca en todas las fuentes una obra (la ficha de identificar) por sus títulos o, si nadie la conoce, por el que se ha
    escrito. Cada resultado se puntúa con el título (de los conocidos) al que más se parece. Devuelve (resultados, títulos
    buscados, títulos conocidos)."""
    buscar, conocidos = cat.titulos(obra, titulo) if obra else ([titulo], [titulo])
    todas = fuentes()
    fs = en_pie(todas)
    print("Buscando " + " · ".join(f"«{t}»" for t in buscar) + f" en {len(fs)} fuentes en español…"
          + (f" (sin contar {len(todas) - len(fs)} que no responden)" if len(fs) < len(todas) else ""), flush=True)

    def en_todas(titulos):
        with ThreadPoolExecutor(24) as ex:
            return [r for lote in ex.map(lambda f: buscar_en(f, *titulos), fs) for r in lote]

    res = en_todas(buscar)
    anotar_caidas(fs)
    for f in todas:
        if f["id"] in ESPANA and (f["id"] in NO_RESPONDEN or f not in fs):
            print(f"  ⚠️ {f['name']} (España) no responde ahora: si la tiene, se cambiará sola a esa versión cuando vuelva", flush=True)
    if not obra:
        # Nadie conoce ese título. ¿Es una errata de algo que sí han encontrado las fuentes? («one peace» → One Piece)
        t = max((m["title"] for _, m, _ in res if mismo_titulo(titulo, m["title"])), key=lambda t: parecido(titulo, t), default=None)
        if t and normalizar(t) != normalizar(titulo):
            x = identificar(t, exacto=True)
            mas, otros = cat.titulos(x) if x else ([t], [t])
            print("¿Querías decir " + " · ".join(f"«{x}»" for x in mas) + "?", flush=True)
            res += en_todas(mas)
            buscar, conocidos = buscar + mas, conocidos + otros
    mejor = {}
    for f, m, _ in res:
        p = max(parecido(t, m["title"]) for t in conocidos)
        if m["id"] not in mejor or p > mejor[m["id"]][2]:
            mejor[m["id"]] = (f, m, p)
    return list(mejor.values()), buscar, conocidos


MARCA_JSON = "@@CANDIDATOS@@ "
CACHE_CAND = os.path.join(BASE, ".candidatos-cache.json")
PORTADAS = os.path.join(BASE, "portadas")
VIGENCIA_CACHE = 3600   # la búsqueda de --candidatos se reutiliza al elegir durante 1 hora


def guardar_cache_candidatos(titulo, titulos, res):
    try:
        with open(CACHE_CAND) as f:
            cache = [c for c in json.load(f) if c["hora"] > time.time() - VIGENCIA_CACHE]
    except Exception:
        cache = []
    cache = [c for c in cache if c["titulo"] != titulo][-4:]
    cache.append({"titulo": titulo, "titulos": titulos, "hora": time.time(), "res": res})
    tmp = CACHE_CAND + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(tmp, CACHE_CAND)


def cache_con(manga_id):
    """Resultados de una búsqueda reciente de --candidatos que incluya esa ficha (o None)."""
    try:
        with open(CACHE_CAND) as f:
            cache = json.load(f)
    except Exception:
        return None
    for c in reversed(cache):
        if c["hora"] > time.time() - VIGENCIA_CACHE and any(r[1]["id"] == manga_id for r in c["res"]):
            return c
    return None


def bajar_portada(m):
    """Guarda la portada de la ficha en portadas/<id> para que la web la enseñe."""
    ruta = os.path.join(PORTADAS, str(m["id"]))
    if os.path.exists(ruta) or not m.get("thumbnailUrl"):
        return
    for intento in range(2):
        try:
            req = urllib.request.Request(SUWAYOMI + m["thumbnailUrl"], headers={"Authorization": AUTH})
            with WEB.open(req, timeout=20) as r:
                tipo, datos = r.headers.get("Content-Type", ""), r.read(3_000_000)
            if tipo.startswith("image/") and len(datos) > 500:
                with open(ruta + ".tmp", "wb") as f:
                    f.write(datos)
                os.replace(ruta + ".tmp", ruta)
                return
            if "html" in tipo and intento == 0:
                iniciar_sesion()   # la cookie de sesión ha caducado
                continue
            return
        except Exception:
            return


def bajar_portada_obra(x):
    """Lo mismo con la de una obra del catálogo: así el móvil no le pide nada a nadie de fuera."""
    ruta = os.path.join(PORTADAS, x["id"])
    if os.path.exists(ruta) or not re.match(r"https://(s4\.anilist\.co|cdn\.mangaupdates\.com)/", x["imagen"]):
        return
    try:
        with urllib.request.urlopen(urllib.request.Request(x["imagen"], headers={"User-Agent": "manga-add"}), timeout=8) as r:
            tipo, datos = r.headers.get("Content-Type", ""), r.read(3_000_000)
        if tipo.startswith("image/") and len(datos) > 500:
            with open(ruta + ".tmp", "wb") as f:
                f.write(datos)
            os.replace(ruta + ".tmp", ruta)
    except Exception:
        pass


def limpiar_portadas():
    os.makedirs(PORTADAS, exist_ok=True)
    for ruta in glob.glob(os.path.join(PORTADAS, "*")):
        try:
            if os.path.getmtime(ruta) < time.time() - 7 * 86400:
                os.remove(ruta)
        except OSError:
            pass


def serie_existente(est, titulos, obra=None):
    """La serie de la biblioteca que es esa obra: la que lleva su id o, entre las que no se sabe cuál son, la que se llama como
    alguno de los títulos."""
    if obra and (s := next((s for s in est["series"] if s.get("obra", {}).get("id") == obra), None)):
        return s
    for t in titulos:
        n = normalizar(t)
        for s in est["series"]:
            if n and not (obra and s.get("obra")) and (normalizar(s["titulo"]) == n or any(normalizar(m["titulo"]) == n for m in s["espana"] + s["latam"])):
                return s
    return None


def elegir_obra(texto, como_json=False):
    """Las obras que hay con ese nombre, para que el usuario diga cuál es (manga-add --obras): lo demás lo hace el programa. Se
    pregunta a los catálogos y no a las fuentes, así que tarda un par de segundos. Solo lee."""
    lista, est, suyas = cat.obras(texto), leer_estado(), []
    limpiar_portadas()
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(bajar_portada_obra, lista))
    res = []
    for x in lista:
        titulos = cat.titulos(x)[1]
        mia = serie_existente(est, titulos, x["id"])
        if any(mia is s for s in suyas):            # se llaman igual, pero la tuya es la primera, que es la más conocida
            mia = None
        suyas += [mia] * bool(mia)
        # Debajo, el título por el que se ha buscado; si es el principal, el inglés
        otro = max([t for t in titulos if not mismo_titulo(t, x["titulo"])], key=lambda t: (parecido(texto, t), t == x["ingles"]), default="")
        if parecido(texto, otro) < 0.75:
            otro = "" if mismo_titulo(x["ingles"], x["titulo"]) else x["ingles"]
        res.append({k: x[k] for k in ("id", "titulo", "tipo", "año", "autor", "estado", "capitulos", "adultos")}
                   | {"otro": otro, "portada": os.path.exists(os.path.join(PORTADAS, x["id"])), "tienes": mia["titulo"] if mia else ""})
    for i, (x, y) in enumerate(zip(lista, res), 1):
        print(f"  {i:2}. {x['titulo']}" + (f" ({y['otro']})" if y["otro"] else "") + f" · {cat.resumen(x)}{' · +18' if x['adultos'] else ''} · id {x['id']}"
              + (f" · 📚 ya la tienes («{y['tienes']}»)" if y["tienes"] else ""))
    print("\nPara añadir una: manga-add --obra ID" if res else "Ningún catálogo conoce una obra que se llame así. Prueba con otro título, o búscalo en las fuentes con --candidatos.")
    if como_json:
        print(MARCA_JSON + json.dumps(res, ensure_ascii=False), flush=True)
    return res


DE_FANS = re.compile(r"doujin|\bdj\b|fan[- ]?colou?red", re.I)


def candidatos(titulo, umbral=0.5, como_json=False, maximo=36):
    """Las fichas de las fuentes, para lo que no esté en los catálogos (manga-add --candidatos). Solo lee: no toca series.json
    ni la biblioteca."""
    obra = identificar(titulo)
    res, titulos, conocidos = buscar_todo(titulo, obra)
    palabras = [set(normalizar(t).split()) for t in titulos]

    def nota(r):
        # Un título incompleto («Bisque Doll») debe encontrar el completo: cuenta también
        # qué parte de las palabras buscadas aparece en el título de la ficha.
        tit = set(normalizar(r[1]["title"]).split())
        cubiertas = max(len(p & tit) / max(len(p), 1) for p in palabras)
        de_fans = DE_FANS.search(r[1]["title"]) and not DE_FANS.search(titulo)      # hay fuentes con cientos, casi todos sin capítulos
        return max(r[2], 0.5 + 0.45 * cubiertas) - (0.3 if de_fans else 0)

    guardar_cache_candidatos(titulo, titulos, res)
    # A igual parecido, antes las de España: la lista se corta y con títulos muy comunes se quedaban fuera
    cand = sorted([(f, m, nota((f, m, p))) for f, m, p in res], key=lambda r: (-r[2], r[0]["id"] not in ESPANA))
    cand = [r for r in cand if r[2] >= umbral][:maximo]
    print(f"Contando los capítulos de {len(cand)} fichas…", flush=True)
    limpiar_portadas()
    with ThreadPoolExecutor(8) as ex:
        caps = list(ex.map(lambda r: unicos(capitulos(r[1]["id"], timeout=40)), cand))
        list(ex.map(lambda r: bajar_portada(r[1]), cand))
    est = leer_estado()
    mias = {i: s["titulo"] for s in est["series"] for i in ids_de(s)}
    fin = cat.cuantos_son(obra, [max(enteros(c), default=0) for c in caps]) if obra else None
    lista = [{"id": m["id"], "titulo": m["title"], "fuente": f["name"], "espana": f["id"] in ESPANA,
              "capitulos": len(c), "enteros": -cuantos(c)[0], "lugar": cuantos(c, fin), "parecido": round(p, 2),
              "portada": os.path.exists(os.path.join(PORTADAS, str(m["id"]))),
              "tienes": mias.get(m["id"]) or (s["titulo"] if (s := serie_existente(est, [m["title"]])) else "")}
             for (f, m, p), c in zip(cand, caps) if c]
    # Mismo título juntos (la obra con más capítulos antes); dentro, España y luego las más completas
    propios = {normalizar(t) for t in conocidos}    # la que se busca, se llame en cada fuente en japonés, en inglés o en español
    cual = lambda x: "" if normalizar(x["titulo"]) in propios else normalizar(x["titulo"])
    nota_obra, caps_obra = {}, {}
    for x in lista:
        nota_obra[cual(x)] = max(nota_obra.get(cual(x), 0), x["parecido"])
        caps_obra[cual(x)] = max(caps_obra.get(cual(x), 0), x["enteros"])
    lista.sort(key=lambda x: (-nota_obra[cual(x)], -caps_obra[cual(x)], cual(x), not x["espana"], x["lugar"]))
    for x in lista:
        x["obra"] = next(y["titulo"] for y in lista if cual(y) == cual(x))      # para que la web no la separe por sus títulos
    if not lista:
        print("No se ha encontrado nada con capítulos disponibles.")
    else:
        print(f"\nCandidatos para «{titulo}»:")
        for i, x in enumerate(lista, 1):
            print(f"  {i:2}. {x['titulo']} [{x['fuente']}{' ES' if x['espana'] else ''}] · {en_texto(x['enteros'], x['capitulos'])}"
                  f" · {'España' if x['espana'] else 'Latinoamérica'} · parecido {x['parecido']:.2f} · id {x['id']}"
                  + (f" · 📚 ya la tienes («{x['tienes']}»)" if x["tienes"] else ""))
        print(f"\nPara añadir uno: manga-add --elegir ID \"{titulo}\"")
    if como_json:
        print(MARCA_JSON + json.dumps(lista, ensure_ascii=False), flush=True)
    return lista


def en_texto(enteros, total):
    """«205 capítulos + 104 sueltos»: hay fuentes que suben cada extra tres veces, y el total engaña al comparar."""
    return f"{enteros} capítulos" + (f" + {total - enteros} sueltos" if total > enteros else "")


def cuantos(caps, fin=None):
    """Para ordenar fuentes: más capítulos enteros primero y, después, menos sueltos. Si la obra acaba en [fin], de los que pasan
    de ahí no se fía: o son extras o esa fuente cuenta de más."""
    ns = {c["chapterNumber"] for c in caps if c["chapterNumber"] >= 0 and c["chapterNumber"] == int(c["chapterNumber"])}
    de_mas = sum(n > fin for n in ns) if fin else 0
    return de_mas - len(ns), de_mas, len(caps) - len(ns)


def sin_las_raras(espana, latinas, raras, tope):
    """Las latinas sin las que numeran de otra forma (ver numeran_distinto). Si alguna tiene muchos capítulos que las demás no,
    puede que solo sea otro escaneo: se queda la última. [tope]: hasta dónde puede llegar la obra."""
    def tienen(xs):
        return {n for x in xs for n in enteros(x[3]) if n <= tope}

    buenas, al_final = [x for x in latinas if x[1]["id"] not in raras or x[4]], []
    for x in latinas:
        if not any(x is y for y in buenas):
            solo_ella = tienen([x]) - tienen(espana + buenas)
            if len(solo_ella) > len(tienen(espana + buenas)) / 5:
                print(f"  ↓ {x[0]['name']}: sus páginas no son las de las demás; va la última, para {len(solo_ella)} capítulos que solo tiene ella", flush=True)
                al_final.append(x)
            else:
                print(f"  ✗ {x[0]['name']}: sus números no son los de las demás (cuenta los extras o cambia el orden), se descarta", flush=True)
    return buenas + al_final


def anadir(titulo, est, incluir=None, simular=False, solo_espana=False, fuente=None, umbral=0.8, descargar=True,
           elegido=None, avisos=True, obra=None):
    """obra: el id de la obra en los catálogos (ver catalogo.py), que es lo que se elige en la web y en la app. Las fuentes las
    escoge el programa: España primero y, de las latinoamericanas, las más completas que numeren igual y se dejen descargar.
    elegido: id de la ficha de una fuente, si se ha elegido así. Se busca por su título para encontrar la misma obra en las
    demás, y ella pasa a ser la primera de su grupo si numera como el resto."""
    refrescar, cache = True, None
    if elegido:
        im = info_manga(elegido)
        print(f"Elegido por ti: «{im['title']}» [{im['source']['name']}]", flush=True)
        titulo, incluir, cache = im["title"], elegido, cache_con(elegido)
    obra = identificar(titulo, obra, exacto=bool(incluir))
    if obra:
        print(f"{obra['titulo']}: {cat.resumen(obra)}", flush=True)
    if cache:
        # Se reutiliza la búsqueda que acaba de hacer --candidatos (ahorra 20-60 s), puntuada ahora
        # contra el título de la ficha elegida (y sus otros títulos) para quedarse solo con esa obra.
        print("Usando la búsqueda de hace un momento (sin volver a preguntar a las fuentes)…", flush=True)
        titulos = [titulo] + (cat.titulos(obra)[1] if obra else [])
        res = [(f, m, max(parecido(t, m["title"]) for t in titulos)) for f, m, _ in cache["res"]]
        refrescar = False   # los capítulos se acaban de pedir a las fuentes
    else:
        res, _, titulos = buscar_todo(titulo, obra)
    duplicada = serie_existente(est, titulos, obra and obra["id"])
    if duplicada and duplicada.get("fija") and not incluir and not simular:
        fallar(f"ya tienes «{duplicada['titulo']}», con sus fuentes elegidas a mano: no se cambia nada")
    if duplicada and incluir not in ids_de(duplicada):
        print(f"📚 Ya tienes «{duplicada['titulo']}» en la biblioteca: en vez de duplicarla, se amplía "
              "con las fuentes nuevas (se conservan las que ya tenía).", flush=True)
        if not incluir:
            incluir = ids_de(duplicada)[0]
    cand = [r for r in res if r[2] >= umbral and any(mismo_titulo(t, r[1]["title"]) for t in titulos)]
    if cand:
        tope = max(r[2] for r in cand)
        cand = [r for r in cand if r[2] >= tope - 0.05]
    por_fuente = {}
    for r in sorted(cand, key=lambda r: -r[2]):
        por_fuente.setdefault(r[0]["id"], [])
        if len(por_fuente[r[0]["id"]]) < 3:
            por_fuente[r[0]["id"]].append(r)
    cand = sorted([r for v in por_fuente.values() for r in v], key=lambda r: (r[0]["id"] not in ESPANA, -r[2]))[:25]
    if incluir and incluir not in {r[1]["id"] for r in cand}:
        im = info_manga(incluir)
        cand.append((im["source"], {"id": im["id"], "title": im["title"]}, 1.0))
    if not cand:
        cercanos = sorted(res, key=lambda r: -r[2])[:5]
        print("No hay coincidencias claras. Lo más parecido:")
        for f, m, p in cercanos:
            print(f"  {p:.2f}  {m['title']}  [{f['name']}]")
        fallar("ninguna fuente en español la tiene" if obra else "no hay coincidencias claras; prueba con otro título")
    with ThreadPoolExecutor(8) as ex:
        caps = list(ex.map(lambda r: capitulos(r[1]["id"], refrescar=refrescar, timeout=60), cand))
    filas = {}
    for (f, m, p), c in zip(cand, caps):
        bajados = sum(ch["isDownloaded"] for ch in c)
        c = unicos(c)
        previa = filas.get(f["id"])
        if not c or (previa and previa[1]["id"] == elegido):
            continue
        if m["id"] == elegido or previa is None or (bajados, len(c)) > (previa[4], len(previa[3])):
            filas[f["id"]] = (f, m, p, c, bajados)
    filas = list(filas.values())
    if elegido and elegido not in {x[1]["id"] for x in filas}:
        fallar("la ficha elegida no tiene capítulos disponibles ahora mismo; elige otra o prueba más tarde")
    if not filas:
        fallar("alguna fuente en español la tiene, pero sin capítulos")
    malos = numeros_erroneos([x[3] for x in filas])
    topes = [max(enteros(x[3], malos), default=0) for x in filas]
    if obra and 0 < max(obra["finales"], default=0) <= 3 and min(topes) > 10:       # el piloto de una serie larga, que se llama igual
        fallar("en español solo está otra obra más larga que se llama igual")
    fin = cat.cuantos_son(obra, topes) if obra else None
    if fin:
        print(f"La obra acaba en el capítulo {fin}.", flush=True)
    espana = sorted([x for x in filas if x[0]["id"] in ESPANA], key=lambda x: -len(x[3]))
    # Latinoamericanas: primero las que ya tienen capítulos descargados (para no bajarlos dos veces) y luego las que tienen
    # más capítulos enteros; a igualdad, con menos sueltos (12.05, 12.1, 12.5…), que suelen ser el mismo extra repetido
    resto = sorted([x for x in filas if x[0]["id"] not in ESPANA], key=lambda x: (x[4] == 0, *cuantos(x[3], fin), -x[2]))
    orden = espana + resto
    print("\nCandidatos:")
    for i, (f, m, p, c, b) in enumerate(orden, 1):
        etiqueta = "España" if f["id"] in ESPANA else "Latinoamérica"
        extra = f" · {b} ya descargados" if b else ""
        print(f"  {i:2}. {m['title']} [{f['name']}] · {en_texto(-cuantos(c)[0], len(c))} · {etiqueta}{extra}")
    primera = extra = None
    if elegido and duplicada:
        extra = next(x for x in orden if x[1]["id"] == elegido)
        # Ya la tenías: tu ficha entra como fuente extra, sin adelantar a las que ya tienen capítulos
        # descargados (si no, se volverían a bajar).
        print("Como ya tenías la serie, la ficha elegida se añade como fuente más sin cambiar el orden.", flush=True)
    elif elegido:
        primera = next(x for x in orden if x[1]["id"] == elegido)
    elif fuente:
        primera = orden[fuente - 1]
    if primera:
        grupo = espana if primera[0]["id"] in ESPANA else resto
        grupo.remove(primera)
        grupo.insert(0, primera)

    print("\nProbando que las imágenes se descargan de verdad…", flush=True)
    formato = {}

    def que_descargan(filas, cuantas, limite=45):
        """Las [cuantas] primeras que dejan descargar, y la ficha elegida aunque se pase. Se prueban varias a la vez."""
        def prueba(x):
            if x[4]:
                return ""
            if not descargable(x[3], limite):
                return "no deja descargar"
            formato[x[1]["id"]] = que_es(x[3])
            return "es la novela, no el manga" if formato[x[1]["id"]] == "novela" else ""

        bien = []
        while filas and (len(bien) < cuantas or any(x is extra for x in filas)):
            tanda = filas[:cuantas - len(bien) + 3] if len(bien) < cuantas else [extra]     # tres más, por si alguna falla
            filas = [x for x in filas if not any(x is y for y in tanda)]
            with ThreadPoolExecutor(8) as ex:
                for x, pega in zip(tanda, ex.map(prueba, tanda)):
                    if pega.startswith("es la novela") and elegido == x[1]["id"]:       # se respeta, pero que se sepa
                        print(f"  ⚠️ {x[0]['name']}: {pega}", flush=True)
                        pega = ""
                    if pega:
                        print(f"  ✗ {x[0]['name']}{' (España)' if x[0]['id'] in ESPANA else ''}: {pega}, se descarta", flush=True)
                    elif len(bien) < cuantas or x is extra:
                        bien.append(x)
        return bien

    raras, esp_ok = set(), que_descargan(espana, len(espana), 120)
    if solo_espana and esp_ok:      # «solo España», pero se respeta la ficha latinoamericana que has elegido
        resto = [primera] if primera and primera in resto else []
    lat_ok = que_descargan(resto, MAX_LATAM + 2)        # dos más, por si alguna numera de otra forma
    if len(esp_ok + lat_ok) > 1:
        print("Comparando las páginas, para que todas numeren igual…", flush=True)
        raras = numeran_distinto([(x[1]["id"], x[3]) for x in esp_ok + lat_ok], fin)
        for x in esp_ok:
            if x[1]["id"] in raras:
                print(f"  ⚠️ {x[0]['name']} (España) numera distinto que las latinoamericanas; manda ella", flush=True)
        va_por = obra["capitulos"] if obra and obra["estado"] != "terminada" else None
        lat_ok = sin_las_raras(esp_ok, lat_ok, raras, fin or (va_por + 1 if va_por else float("inf")))
    # Si alguna lo tiene en páginas normales, las que las pegan en tiras van al final (en un webtoon todas son tiras)
    tiras = [x for x in lat_ok if formato.get(x[1]["id"]) == "tiras" and x is not primera]
    if tiras and len(tiras) < len(esp_ok + lat_ok) and not any(formato.get(x[1]["id"]) == "tiras" for x in esp_ok):
        print("  ↓ Al final, porque pegan las páginas en tiras largas: " + ", ".join(x[0]["name"] for x in tiras), flush=True)
        lat_ok = [x for x in lat_ok if not any(x is t for t in tiras)] + tiras
    if not esp_ok and not lat_ok:
        fallar("ninguna fuente tiene el manga y deja descargarlo ahora mismo; prueba más tarde")
    # Las que ya tienen capítulos en el disco, la que se ha elegido y las cinco mejores
    lat_ok = [x for i, x in enumerate(lat_ok) if i < MAX_LATAM or x[4] or x is primera or x is extra]
    elegida = primera or extra
    if elegida and not any(elegida is x for x in esp_ok + lat_ok):
        print(f"⚠️ La ficha elegida ({elegida[0]['name']}) no sirve; se usan las demás fuentes.")

    serie = {"titulo": obra["titulo"] if obra else (esp_ok or lat_ok)[0][1]["title"],
             "espana": [entrada(x[0], x[1]) for x in esp_ok],
             "latam": [entrada(x[0], x[1]) for x in lat_ok],
             "fallidos": {}}
    if obra:
        serie["obra"] = {"id": obra["id"], "estado": obra["estado"], "capitulos": fin}
    descartadas = {x[1]["id"] for x in resto if x[1]["id"] in raras and not x[4]} - set(ids_de(serie))
    # Si alguna ficha ya pertenecía a otra serie, se funden (se conserva su título)
    nuevos = set(ids_de(serie))
    previas = [s for s in est["series"] if nuevos & set(ids_de(s))]
    if duplicada and duplicada not in previas:
        previas.insert(0, duplicada)   # misma obra con otro título: se funde con la que ya tenías
    otra = next((s for s in previas if obra and s.get("obra", obra)["id"] != obra["id"]), None)
    if otra:
        fallar(f"las fuentes en español no la distinguen de «{otra['titulo']}», que ya tienes")
    if previas:
        suya = serie.get("obra")
        serie["titulo"] = previas[0]["titulo"]
        for s in reversed(previas):
            for k in PROPIO:
                if k in s:
                    serie[k] = serie.get(k, {}) | s[k] if isinstance(s[k], dict) else s[k]
        if suya:                       # lo de ahora está más al día
            serie["obra"] = suya
        # Y el orden de las que ya tenía (salvo si se ha elegido una): si cambiara, media serie pasaría a otra fuente
        for grupo in ("espana", "latam") if not primera else ():
            lugar = {m["id"]: i for i, m in enumerate(previas[0][grupo])}
            serie[grupo].sort(key=lambda m: lugar.get(m["id"], len(lugar)))
        # Las fuentes que ya tenía y que esta búsqueda no ha encontrado se conservan
        for s in previas:
            for grupo in ("espana", "latam"):
                for m in s[grupo]:
                    if m["id"] not in nuevos and m["id"] not in descartadas:
                        serie[grupo].append(m)
                        nuevos.add(m["id"])
    print(f"\nSerie «{serie['titulo']}». Orden de fuentes:")
    for i, m in enumerate(serie["espana"] + serie["latam"], 1):
        print(f"  {i}. {m['fuente']} ({m['titulo']})")
    if simular:
        sincronizar_serie(serie, set(), simular=True, refrescar=False)
        print("(simulación: no se ha cambiado nada)")
        return serie
    est["series"] = [s for s in est["series"] if s not in previas] + [serie]
    ordenar_biblioteca([serie])
    encolados = {x["chapter"]["id"] for x in cola()}
    n = sincronizar_serie(serie, encolados, refrescar=False, descargar=descargar)
    guardar_estado(est)
    if n:
        arrancar_descargas()
        if avisos:
            apuntar_aviso(serie, n)
        print(f"En cola: {n} capítulos. Aparecerán en Kavita al terminar" + ("; te llegará un aviso por Telegram." if all(TELEGRAM) else "."))
    elif avisos:
        avisar(f"✅ «{serie['titulo']}»: " + ("añadida, sin descargar nada" if not descargar else
                                             "se le han buscado más fuentes, y no había ningún capítulo nuevo que bajar" if previas else
                                             "añadida; ya tenías todos sus capítulos descargados"))
    print("Las novedades se descargarán solas (prioridad España, relleno latinoamericano).")
    return serie


class Fallo(SystemExit):
    pass


def fallar(motivo):
    """Corta el añadido explicando el motivo (main lo manda también por Telegram)."""
    print(motivo[0].upper() + motivo[1:] + ".", flush=True)
    e = Fallo(1)
    e.motivo = motivo
    raise e


# ---------------------------------------------------------------- aviso al terminar la descarga

AVISOS_PEND = os.path.join(BASE, "avisos-pendientes.json")


def _pendientes(cambiar=None):
    """Lee (y, si se pasa una función, modifica) la lista de avisos pendientes con su propio candado."""
    with open(AVISOS_PEND + ".lock", "w") as cerrojo:
        fcntl.flock(cerrojo, fcntl.LOCK_EX)
        try:
            with open(AVISOS_PEND) as f:
                pend = json.load(f)
        except Exception:
            pend = []
        if cambiar:
            pend = cambiar(pend)
            tmp = AVISOS_PEND + ".tmp"
            with open(tmp, "w") as f:
                json.dump(pend, f, ensure_ascii=False, indent=1)
            os.replace(tmp, AVISOS_PEND)
        return pend


def apuntar_aviso(serie, n):
    item = {"titulo": serie["titulo"], "ids": ids_de(serie), "n": n, "desde": time.time()}
    _pendientes(lambda p: [x for x in p if x["titulo"] != serie["titulo"]] + [item])


def sin_revisar(ids=None):
    """Capítulos recién bajados (de esas fichas, o de todas) que revisar-capitulos.py aún no ha mirado. A las
    dos horas se dan por buenos: si la revisión fallara, no debe retener la biblioteca."""
    dirs = None
    if ids is not None:
        dirs = {normalizar(m["titulo"]) for s in leer_estado()["series"] for m in s["espana"] + s["latam"] if m["id"] in ids}
    nuevos = {}
    for ruta in glob.glob(os.path.join(BIBLIO, "*", "*", "*.cbz")):
        try:
            st = os.stat(ruta)
        except FileNotFoundError:
            continue
        if time.time() - st.st_ctime < 7200 and (dirs is None or normalizar(os.path.basename(os.path.dirname(ruta))) in dirs):
            nuevos[os.path.relpath(ruta, BIBLIO)] = st.st_size
    bd = os.path.join(BASE, "revision.db")
    if nuevos and os.path.exists(bd):
        db = sqlite3.connect(f"file:{bd}?mode=ro", uri=True, timeout=30)
        try:
            vistos = {r for r, in db.execute("SELECT ruta FROM capitulo WHERE revisado IS NOT NULL")}
        finally:
            db.close()
        return [r for r in nuevos if r not in vistos]
    return []


def comprobar_avisos():
    """(tareas.py, cada 5 min) Avisa por Telegram de las series recién añadidas cuya descarga ha
    terminado, tras lanzar el escaneo de Kavita para que ya aparezcan. Si hay capítulos en cola y el
    descargador está parado, lo arranca."""
    pend = _pendientes()
    if not pend:
        return
    d = gql("{downloadStatus{state queue{state chapter{mangaId}}}}", timeout=60)["downloadStatus"]
    hechos, seguir = [], []
    for p in pend:
        ids = set(p["ids"])
        mios = [x for x in d["queue"] if x["chapter"]["mangaId"] in ids]
        activos = [x for x in mios if x["state"] != "ERROR"]
        if (activos or sin_revisar(ids)) and time.time() - p["desde"] < 86400:
            seguir.append(p)
        else:
            hechos.append((p, len(activos), sum(1 for x in mios if x["state"] == "ERROR")))
    if any(x["state"] != "ERROR" for x in d["queue"]) and d["state"] != "STARTED":
        arrancar_descargas()
    if not hechos:
        return
    try:
        subprocess.run([sys.executable, os.path.join(APP, "kavita-escanear.py")], capture_output=True, timeout=900)      # antes unifica los títulos
    except Exception:
        pass
    for p, activos, errores in hechos:
        if activos:
            avisar(f"⏳ «{p['titulo']}»: tras 24 h aún quedan {activos} capítulos en cola")
        else:
            texto = f"✅ «{p['titulo']}» ya está en Kavita ({p['n'] - errores} de {p['n']} capítulos nuevos)"
            if errores:
                texto += f"; {errores} fallaron y se pedirán a otra fuente en la próxima sincronización"
            avisar(texto)
    terminados = {p["titulo"] for p, _, _ in hechos}
    _pendientes(lambda pend: [x for x in pend if x["titulo"] not in terminados])
    enviar_avisos()


def buscar_serie(est, texto):
    """Serie del estado que corresponde al texto: exacta (sin tildes ni signos) o, si no, la única muy parecida."""
    n = normalizar(texto)
    exactas = [s for s in est["series"] if normalizar(s["titulo"]) == n
               or any(normalizar(m["titulo"]) == n for m in s["espana"] + s["latam"])]
    if exactas:
        return exactas
    contienen = [s for s in est["series"] if n and n in normalizar(s["titulo"])]
    if contienen:
        return contienen
    return sorted([s for s in est["series"] if parecido(texto, s["titulo"]) >= 0.75],
                  key=lambda s: -parecido(texto, s["titulo"]))


def quitar(est, texto, confirmar=False):
    cand = buscar_serie(est, texto)
    if not cand:
        print(f"No hay ninguna serie parecida a «{texto}». Usa manga-add --lista para ver los títulos.")
        sys.exit(1)
    if len(cand) > 1:
        print("Hay varias series parecidas; escribe el título exacto:")
        for s in cand:
            print("  ", s["titulo"])
        sys.exit(1)
    serie = cand[0]
    if confirmar and normalizar(serie["titulo"]) != normalizar(texto):      # si ya se ha quitado, la que más se le parece es otra
        print(f"Para borrarla hay que escribir su título exacto: «{serie['titulo']}».")
        sys.exit(1)
    caps = {m["id"]: capitulos(m["id"], refrescar=False) for m in serie["espana"] + serie["latam"]}
    bajados = [c["id"] for cs in caps.values() for c in cs if c["isDownloaded"]]
    en_cola = [x["chapter"]["id"] for x in cola() if x["chapter"]["mangaId"] in caps]
    print(f"Serie: {serie['titulo']}")
    print(f"Fuentes: " + " → ".join(m["fuente"] for m in serie["espana"] + serie["latam"]))
    print(f"Capítulos descargados que se borrarán: {len(bajados)} · en cola que se cancelarán: {len(en_cola)}")
    if not confirmar:
        print(f"\n(No se ha borrado nada. Para borrarla de verdad: manga-add --quitar \"{serie['titulo']}\" --confirmar)")
        return
    if en_cola:
        gql("mutation($ids:[Int!]!){dequeueChapterDownloads(input:{ids:$ids}){clientMutationId}}", {"ids": en_cola})
    for i in range(0, len(bajados), 200):
        gql("mutation($ids:[Int!]!){deleteDownloadedChapters(input:{ids:$ids}){clientMutationId}}", {"ids": bajados[i:i + 200]}, timeout=300)
    for i in caps:
        gql("mutation($id:Int!){updateManga(input:{id:$id,patch:{inLibrary:false}}){clientMutationId}}", {"id": i})
    est["series"] = [s for s in est["series"] if s is not serie]
    guardar_estado(est)
    # carpetas de esta serie que hayan quedado vacías
    titulos = {normalizar(m["titulo"]) for m in serie["espana"] + serie["latam"]}
    for carpeta in glob.glob(os.path.join(BIBLIO, "*", "*")):
        try:
            if normalizar(os.path.basename(carpeta)) in titulos and os.path.isdir(carpeta) and not os.listdir(carpeta):
                os.rmdir(carpeta)
        except OSError:
            pass
    print(f"Quitada «{serie['titulo']}»: {len(bajados)} capítulos borrados. Desaparecerá de Kavita en unos 10 minutos.")


def main():
    ap = argparse.ArgumentParser(description="Añade y mantiene mangas priorizando español de España")
    ap.add_argument("titulo", nargs="*", help="título (con o sin comillas)")
    ap.add_argument("--simular", action="store_true", help="solo muestra qué haría")
    ap.add_argument("--sin-descarga", action="store_true", help="añade la serie sin descargar capítulos")
    ap.add_argument("--solo-espana", action="store_true", help="no usar fuentes latinoamericanas de relleno")
    ap.add_argument("--fuente", type=int, help="poner primero el candidato número N de la lista")
    ap.add_argument("--umbral", type=float, default=0.8, help="parecido mínimo del título (0-1)")
    ap.add_argument("--sincronizar", action="store_true", help="revisa todas las series (novedades y mejoras a España)")
    ap.add_argument("--incluir", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--ampliar", action="store_true", help="vuelve a buscar fuentes para todas las series")
    ap.add_argument("--avisar", metavar="TEXTO", help=argparse.SUPPRESS)
    ap.add_argument("--probar-aviso", action="store_true", help="envía un mensaje de prueba por Telegram")
    ap.add_argument("--quitar", metavar="TÍTULO", help="borra una serie y sus capítulos (pide --confirmar)")
    ap.add_argument("--confirmar", action="store_true", help="confirma el borrado de --quitar")
    ap.add_argument("--lista", action="store_true", help="muestra las series y sus fuentes")
    ap.add_argument("--obras", action="store_true", help="solo lista las obras que se llaman así, para elegir una")
    ap.add_argument("--obra", metavar="ID", help="añade la obra con ese id (sale en --obras); las fuentes las escoge el programa")
    ap.add_argument("--candidatos", action="store_true", help="solo lista las fichas de las fuentes, para lo que no salga en --obras")
    ap.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--elegir", type=int, metavar="ID", help="añade la obra de la ficha con ese id (sale en --candidatos)")
    ap.add_argument("--preguntar", action="store_true", help="enseña las obras y pregunta cuál añadir")
    ap.add_argument("--fuentes", action="store_true", help="fuentes en español instaladas en Suwayomi y su número")
    ap.add_argument("--comprobar-avisos", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()

    if a.fuentes:
        for s in sorted(fuentes(), key=lambda s: (s["id"] not in ESPANA, s["name"].lower())):
            print(f"{s['id']:>20}  {s['name']} ({s['lang']})" + ("  · España" if s["id"] in ESPANA else ""))
        return
    if a.comprobar_avisos:   # tareas.py; no usa el candado general
        try:
            reintentar_errores()
        except Exception as e:
            print("No se han podido repetir las descargas que fallaron:", str(e)[:150], flush=True)
        comprobar_avisos()
        return

    if a.avisar:
        avisar(a.avisar)
        enviar_avisos("🛠️ Sistema de manga")
        return
    titulo = " ".join(a.titulo).strip()
    if a.candidatos or a.obras or a.preguntar:
        # Solo lectura: no espera al candado
        if not titulo:
            ap.error("falta el título")
        lista = (candidatos if a.candidatos else elegir_obra)(titulo, como_json=a.json)
        if not a.preguntar or not lista:
            return
        n = input("\nNúmero (vacío para cancelar): ").strip()
        if not n.isdigit() or not 1 <= int(n) <= len(lista):
            print("Cancelado.")
            return
        setattr(a, "elegir" if a.candidatos else "obra", lista[int(n) - 1]["id"])
    if a.lista:
        # Solo lectura: no espera al candado (guardar_estado es atómico), así la web no se cuelga
        # mientras otra operación de manga-add está en marcha.
        lista = [(s["titulo"], " → ".join(m["fuente"] for m in s["espana"] + s["latam"])) for s in leer_estado()["series"]]
        print(json.dumps(lista, ensure_ascii=False) if a.json else "\n".join(f"{t}: {f}" for t, f in lista))
        return
    lock = open(os.path.join(BASE, ".manga.lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    est = leer_estado()
    if a.probar_aviso:
        if not all(TELEGRAM):
            sys.exit("Sin TELEGRAM_TOKEN y TELEGRAM_CHAT en .env no se envía nada: los avisos solo quedan en el registro del contenedor.")
        avisar("✅ Prueba: los avisos del sistema de manga funcionan")
        enviar_avisos()
        sys.exit("No ha llegado: revisa TELEGRAM_TOKEN y TELEGRAM_CHAT." if AVISOS else 0)
    if a.quitar:
        quitar(est, a.quitar, a.confirmar)
        return
    if a.lista:
        for s in est["series"]:
            print(f"{s['titulo']}: " + " → ".join(m["fuente"] for m in s["espana"] + s["latam"]))
        return
    if a.ampliar:
        for s in list(est["series"]):
            print(f"\n=== {s['titulo']}", flush=True)
            if s.get("fija"):
                print("Fuentes elegidas a mano: no se buscan más")
                continue
            try:
                anadir(s["titulo"], est, incluir=ids_de(s)[0], umbral=a.umbral, avisos=False, obra=s.get("obra", {}).get("id"))
            except SystemExit:
                pass
            except Exception as e:
                print(f"error: {e}")
        return
    if a.sincronizar:
        print(time.strftime("%F %T"), "sincronizando", len(est["series"]), "series", flush=True)
        sincronizar(est, a.simular)
        return
    if not titulo and not a.elegir and not a.obra:
        ap.error("falta el título")
    try:
        anadir(titulo, est, incluir=a.incluir, simular=a.simular, solo_espana=a.solo_espana,
               fuente=a.fuente, umbral=a.umbral, descargar=not a.sin_descarga, elegido=a.elegir, obra=a.obra)
    except Fallo as e:
        if not a.simular:
            avisar(f"❌ No se pudo añadir «{titulo or a.obra or a.elegir}»: {e.motivo}")
        raise
    finally:
        if not a.simular:
            enviar_avisos()


if __name__ == "__main__":
    main()
