#!/usr/bin/env python3
"""Gestor de manga con prioridad de español de España.

Cada serie guarda una lista de fuentes ordenada por prioridad (series.json):
  1. Las que hayas marcado como de España en FUENTES_ESPANA (manga-add --fuentes enseña sus números).
  2. Las demás fuentes en español, como relleno.
Por cada número de capítulo se descarga la versión de la fuente de mayor prioridad que lo tenga.
Si más adelante aparece en España un capítulo que se bajó en latinoamericano, se descarga
la versión de España y se borra la latinoamericana (solo cuando la de España ya está descargada).

Uso:
  manga-add "título" [--simular] [--sin-descarga] [--solo-espana] [--fuente N]
  manga-add --candidatos "título"        (lista las fichas encontradas, sin añadir nada)
  manga-add --elegir ID ["título"]       (añade la ficha que elijas; --preguntar lo hace en el terminal)
Se puede escribir el título en romaji, inglés o español: se buscan también sus otros títulos
(AniList / MangaUpdates). Si la serie ya está en la biblioteca, se amplían sus fuentes en vez de duplicarla.
Al terminar la descarga llega un aviso por Telegram, si está configurado (manga-add --comprobar-avisos, desde tareas.py).
  manga-add --sincronizar [--simular]     (lo ejecuta tareas.py cada 6 h)
  manga-add --fuentes                     (fuentes en español instaladas en Suwayomi y su número)
  manga-add --lista
  manga-add --quitar "título" [--confirmar]   (borra una serie y sus capítulos)
  manga-add --ampliar                     (vuelve a buscar fuentes para todas las series, menos las que tengan "fija" en
                                           series.json: sus fuentes se eligieron a mano, porque por el título se mezclan con otra obra)
"""
import argparse, base64, urllib.parse, difflib, fcntl, glob, json, os, re, subprocess, sys, tempfile, time, unicodedata, urllib.request, zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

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


def normalizar(t):
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def parecido(a, b):
    a, b = normalizar(a), normalizar(b)
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


# ---------------------------------------------------------------- estado

def leer_estado():
    if os.path.exists(ESTADO):
        with open(ESTADO) as f:
            return json.load(f)
    return {"series": []}


def guardar_estado(est):
    tmp = ESTADO + ".tmp"
    with open(tmp, "w") as f:
        json.dump(est, f, ensure_ascii=False, indent=1)
    os.replace(tmp, ESTADO)


def ids_de(serie):
    return [m["id"] for m in serie["espana"] + serie["latam"]]


# ---------------------------------------------------------------- Suwayomi

def fuentes():
    d = gql("{sources{nodes{id name lang}}}")["sources"]["nodes"]
    return [s for s in d if s["lang"] in ("es", "es-419")]


def buscar_en(fuente, titulo):
    try:
        d = gql("mutation($s:LongString!,$q:String){fetchSourceManga(input:{source:$s,type:SEARCH,query:$q,page:1}){mangas{id title thumbnailUrl}}}",
                {"s": fuente["id"], "q": titulo}, timeout=60)
        return [(fuente, m, parecido(titulo, m["title"])) for m in d["fetchSourceManga"]["mangas"]]
    except Exception:
        return []


CAMPOS = "id chapterNumber name scanlator isDownloaded"


SIN_RESPUESTA = set()   # mangas cuya fuente no respondió en esta pasada


def capitulos(manga_id, refrescar=True):
    if refrescar:
        try:
            d = gql("mutation($id:Int!){fetchChapters(input:{mangaId:$id}){chapters{%s}}}" % CAMPOS, {"id": manga_id}, timeout=120)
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
        with WEB.open(req, timeout=60) as r:
            return r.status == 200 and r.headers.get("Content-Type", "").startswith("image/") and len(r.read(2048)) > 1000
    except Exception:
        return False


def descargable(caps):
    """Comprueba todas las páginas del primer capítulo y del último."""
    for cid in {caps[0]["id"], caps[-1]["id"]}:
        try:
            pags = gql("mutation($id:Int!){fetchChapterPages(input:{chapterId:$id}){pages}}", {"id": cid}, timeout=120)["fetchChapterPages"]["pages"]
        except Exception:
            return False
        if not pags:
            return False
        with ThreadPoolExecutor(6) as ex:
            if not all(ex.map(pagina_ok, pags)):
                return False
    return True


SIN_CENSURA = re.compile(r"sin\s*censura|uncensor|decensor|descensur|sin\s*censurar", re.I)
NUM_EN_NOMBRE = re.compile(r"cap[ií]tulo\s*(\d+(?:[.,]\d+)?)", re.I)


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
    clave = lambda c: (c.get("_sc", False), grupos[c.get("scanlator") or ""], c["isDownloaded"])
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
    return gql("{downloadStatus{queue{state tries chapter{id mangaId}}}}")["downloadStatus"]["queue"]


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


def plan_serie(serie, refrescar=True):
    """Devuelve (deseados, a_borrar): por número, el capítulo de la fuente de más prioridad."""
    fallidos = set(serie.get("fallidos", []))
    descartar = set(serie.get("descartar", []))   # números que cubre otra versión (p. ej. un tomo único sin censura)
    orden = serie["espana"] + serie["latam"]
    with ThreadPoolExecutor(6) as ex:
        todos = [marcar_sin_censura(c) for c in ex.map(lambda m: capitulos(m["id"], refrescar), orden)]
    erroneos = numeros_erroneos(todos)
    fallidos |= erroneos
    deseado = {}          # número -> (capítulo, manga)
    sin_numero = []
    # Primero las versiones sin censura (de cualquier fuente, por prioridad); luego el resto.
    for solo_sc in (True, False):
        for prio, (m, caps) in enumerate(zip(orden, todos)):
            for c in unicos([c for c in caps if c["id"] not in fallidos]):
                if solo_sc and not c.get("_sc"):
                    continue
                n = c["chapterNumber"]
                if n in descartar:
                    continue
                if n < 0:
                    if prio == 0 and not solo_sc:
                        sin_numero.append((c, m))
                elif n not in deseado:
                    deseado[n] = (c, m)
    ids_deseados = {c["id"] for c, _ in deseado.values()} | {c["id"] for c, _ in sin_numero}
    # Con «descartar», la fuente principal trae la obra completa: lo descartado se borra cuando ya está en disco.
    completa_en_disco = bool(todos and todos[0]) and all(c["isDownloaded"] for c in todos[0] if c["id"] not in fallidos)
    a_borrar = []
    for m, caps in zip(orden, todos):
        for c in caps:
            n = c["chapterNumber"]
            if c["isDownloaded"] and (c["id"] in erroneos or (n in descartar and completa_en_disco)):
                a_borrar.append((c, m))
                continue
            if not c["isDownloaded"] or c["id"] in ids_deseados or n < 0:
                continue
            d = deseado.get(n)
            if d and d[0]["isDownloaded"]:   # solo si la versión buena ya está en disco
                a_borrar.append((c, m))
    return list(deseado.values()) + sin_numero, a_borrar


AVISAR_NOVEDADES = False   # solo en la sincronización periódica


def sincronizar_serie(serie, encolados, simular=False, refrescar=True, descargar=True):
    deseados, a_borrar = plan_serie(serie, refrescar)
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
    if faltan and descargar and AVISAR_NOVEDADES:
        esp = sum(1 for c, m in faltan if m["fuente"].endswith(" ES"))
        avisar(f"🆕 {serie['titulo']}: {len(faltan)} capítulos en camino" + (f" ({esp} en español de España)" if esp else ""))
    if a_borrar and AVISAR_NOVEDADES:
        avisar(f"🧹 {serie['titulo']}: {len(a_borrar)} capítulos repetidos o mal numerados retirados")
    if faltan and descargar:
        gql("mutation($ids:[Int!]!){enqueueChapterDownloads(input:{ids:$ids}){clientMutationId}}", {"ids": [c["id"] for c, _ in faltan]})
    if a_borrar:
        gql("mutation($ids:[Int!]!){deleteDownloadedChapters(input:{ids:$ids}){clientMutationId}}", {"ids": [c["id"] for c, _ in a_borrar]})
    return len(faltan) if descargar else 0


def revisar_fallos(est):
    """Capítulos en ERROR: se marcan como fallidos y se sacan de la cola; en la siguiente pasada
    se pide ese número a la siguiente fuente de la lista."""
    q = cola()
    malos = [x for x in q if x["state"] == "ERROR"]
    for x in malos:
        for s in est["series"]:
            if x["chapter"]["mangaId"] in ids_de(s):
                s.setdefault("fallidos", [])
                if x["chapter"]["id"] not in s["fallidos"]:
                    s["fallidos"].append(x["chapter"]["id"])
    if malos:
        gql("mutation($ids:[Int!]!){dequeueChapterDownloads(input:{ids:$ids}){clientMutationId}}", {"ids": [x["chapter"]["id"] for x in malos]})
        avisar(f"⚠️ {len(malos)} capítulos no se pudieron descargar: se pedirán a la siguiente fuente")
    return {x["chapter"]["id"] for x in q if x["state"] != "ERROR"}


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
    hechas, malas = [], []
    for e in [x for x in ex if x["hasUpdate"]]:
        try:
            gql("mutation($p:String!){updateExtension(input:{id:$p,patch:{update:true}}){clientMutationId}}", {"p": e["pkgName"]}, timeout=180)
            hechas.append(e["name"])
        except Exception:
            malas.append(e["name"])
    if hechas:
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


def reescribir_comicinfo(ruta, xml):
    st = os.stat(ruta)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(ruta), suffix=".tmp")
    os.close(fd)
    with zipfile.ZipFile(ruta) as zin, zipfile.ZipFile(tmp, "w") as zout:
        for it in zin.infolist():
            datos = xml.encode("utf-8") if it.filename == "ComicInfo.xml" else zin.read(it.filename)
            zout.writestr(it, datos)
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, st.st_mode)
    os.replace(tmp, ruta)


def unificar_series(est):
    """Pone en el ComicInfo de cada CBZ el título común de la serie para que Kavita
    junte en una sola serie los capítulos de distintas fuentes."""
    mapa = {}
    for s in est["series"]:
        for m in s["espana"] + s["latam"]:
            mapa[normalizar(m["titulo"])] = s["titulo"]
    cache = {}
    if os.path.exists(CACHE_CI):
        with open(CACHE_CI) as f:
            cache = json.load(f)
    cambiados = 0
    for ruta in glob.glob(os.path.join(BIBLIO, "*", "*", "*.cbz")):
        mt = os.path.getmtime(ruta)
        if cache.get(ruta) == mt and not SIN_CENSURA.search(os.path.basename(ruta)):
            continue
        try:
            with zipfile.ZipFile(ruta) as z:
                xml = z.read("ComicInfo.xml").decode("utf-8")
            nuevo = xml
            m = re.search(r"<Series>(.*?)</Series>", nuevo, re.S)
            if m:
                bueno = mapa.get(normalizar(m.group(1)))
                if bueno and escapar(bueno) != m.group(1):
                    nuevo = nuevo.replace(m.group(0), f"<Series>{escapar(bueno)}</Series>")
            t, num = re.search(r"<Title>(.*?)</Title>", nuevo, re.S), re.search(r"<Number>(.*?)</Number>", nuevo, re.S)
            if t and num:
                c = marcar_sin_censura([{"name": t.group(1), "chapterNumber": float(num.group(1) or -1)}])[0]
                if c.get("_sc") and c["chapterNumber"] != float(num.group(1) or -1):
                    real = c["chapterNumber"]
                    nuevo = nuevo.replace(num.group(0), f"<Number>{int(real) if real == int(real) else real}</Number>")
            if nuevo != xml:
                reescribir_comicinfo(ruta, nuevo)
                cambiados += 1
                mt = os.path.getmtime(ruta)
        except Exception:
            pass
        cache[ruta] = mt
    cache = {k: v for k, v in cache.items() if os.path.exists(k)}
    with open(CACHE_CI, "w") as f:
        json.dump(cache, f)
    if cambiados:
        print(f"ComicInfo corregido en {cambiados} capítulos")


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


def _post_json(url, datos, timeout=15):
    req = urllib.request.Request(url, json.dumps(datos).encode(),
                                 {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "manga-add"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def titulos_alternativos(texto):
    """Otros títulos de la obra (sobre todo el romaji, que es como la nombran las fuentes), para poder
    escribirla en inglés o en español. Primero AniList; si no reconoce el texto, MangaUpdates
    (que conoce muchos títulos en español). Sin red o sin coincidencia clara devuelve []."""
    n = normalizar(texto)
    palabras = set(n.split())
    alternativas = []
    try:
        q = "query($s:String){Page(perPage:1){media(search:$s,type:MANGA){title{romaji english} synonyms}}}"
        media = _post_json("https://graphql.anilist.co", {"query": q, "variables": {"s": texto}})["data"]["Page"]["media"]
        if media:
            m = media[0]
            conocidos = [m["title"]["romaji"], m["title"]["english"]] + m["synonyms"]
            if any(t and parecido(texto, t) >= 0.75 for t in conocidos):
                alternativas += [m["title"]["romaji"], m["title"]["english"]]
    except Exception as e:
        print(f"(AniList no responde: {str(e)[:80]})", flush=True)
    if not alternativas:
        try:
            for r in _post_json("https://api.mangaupdates.com/v1/series/search", {"search": texto, "perpage": 3})["results"]:
                if parecido(texto, r["hit_title"]) >= 0.85:
                    alternativas.append(r["record"]["title"])
                    break
        except Exception as e:
            print(f"(MangaUpdates no responde: {str(e)[:80]})", flush=True)
    # Solo merecen otra búsqueda los títulos que no contienen ya todas las palabras buscadas
    res = []
    for t in alternativas:
        if t and not palabras <= set(normalizar(t).split()) and normalizar(t) not in {normalizar(x) for x in res}:
            res.append(t)
    return res[:2]


def buscar_todo(titulo, alternativos=True):
    """Busca en todas las fuentes por el título y por sus títulos alternativos. Cada resultado se
    puntúa con el título (de los buscados) al que más se parece. Devuelve (resultados, títulos)."""
    titulos = [titulo] + (titulos_alternativos(titulo) if alternativos else [])
    if len(titulos) > 1:
        print("También se conoce como: " + " · ".join(f"«{t}»" for t in titulos[1:]), flush=True)
    fs = fuentes()
    print(f"Buscando «{titulo}» en {len(fs)} fuentes en español…", flush=True)
    trabajos = [(f, t) for t in titulos for f in fs]
    with ThreadPoolExecutor(min(12 * len(titulos), 24)) as ex:
        lotes = list(ex.map(lambda ft: buscar_en(*ft), trabajos))
    mejor = {}
    for f, m, _ in (r for lote in lotes for r in lote):
        p = max(parecido(t, m["title"]) for t in titulos)
        if m["id"] not in mejor or p > mejor[m["id"]][2]:
            mejor[m["id"]] = (f, m, p)
    return list(mejor.values()), titulos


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


def limpiar_portadas():
    os.makedirs(PORTADAS, exist_ok=True)
    for ruta in glob.glob(os.path.join(PORTADAS, "*")):
        try:
            if os.path.getmtime(ruta) < time.time() - 7 * 86400:
                os.remove(ruta)
        except OSError:
            pass


def serie_existente(est, titulos):
    """Serie de la biblioteca que es la misma obra que alguno de los títulos (coincidencia exacta)."""
    for t in titulos:
        n = normalizar(t)
        for s in est["series"]:
            if n and (normalizar(s["titulo"]) == n or any(normalizar(m["titulo"]) == n for m in s["espana"] + s["latam"])):
                return s
    return None


def candidatos(titulo, umbral=0.5, como_json=False, maximo=30):
    """Fichas encontradas para que el usuario elija la buena (manga-add --candidatos).
    Solo lee: no toca series.json ni la biblioteca."""
    res, titulos = buscar_todo(titulo)
    palabras = [set(normalizar(t).split()) for t in titulos]

    def nota(r):
        # Un título incompleto («Bisque Doll») debe encontrar el completo: cuenta también
        # qué parte de las palabras buscadas aparece en el título de la ficha.
        tit = set(normalizar(r[1]["title"]).split())
        cubiertas = max(len(p & tit) / max(len(p), 1) for p in palabras)
        return max(r[2], 0.5 + 0.45 * cubiertas)

    guardar_cache_candidatos(titulo, titulos, res)
    cand = sorted([(f, m, nota((f, m, p))) for f, m, p in res], key=lambda r: -r[2])
    cand = [r for r in cand if r[2] >= umbral][:maximo]
    print(f"Contando los capítulos de {len(cand)} fichas…", flush=True)
    limpiar_portadas()
    with ThreadPoolExecutor(8) as ex:
        caps = list(ex.map(lambda r: unicos(capitulos(r[1]["id"])), cand))
        list(ex.map(lambda r: bajar_portada(r[1]), cand))
    est = leer_estado()
    mias = {i: s["titulo"] for s in est["series"] for i in ids_de(s)}
    lista = [{"id": m["id"], "titulo": m["title"], "fuente": f["name"], "espana": f["id"] in ESPANA,
              "capitulos": len(c), "parecido": round(p, 2),
              "portada": os.path.exists(os.path.join(PORTADAS, str(m["id"]))),
              "tienes": mias.get(m["id"]) or (s["titulo"] if (s := serie_existente(est, [m["title"]])) else "")}
             for (f, m, p), c in zip(cand, caps) if c]
    # Mismo título juntos (la obra con más capítulos antes); dentro, España y luego más capítulos
    obra = lambda x: normalizar(x["titulo"])
    nota_obra, caps_obra = {}, {}
    for x in lista:
        nota_obra[obra(x)] = max(nota_obra.get(obra(x), 0), x["parecido"])
        caps_obra[obra(x)] = max(caps_obra.get(obra(x), 0), x["capitulos"])
    lista.sort(key=lambda x: (-nota_obra[obra(x)], -caps_obra[obra(x)], obra(x), not x["espana"], -x["capitulos"]))
    if not lista:
        print("No se ha encontrado nada con capítulos disponibles.")
    else:
        print(f"\nCandidatos para «{titulo}»:")
        for i, x in enumerate(lista, 1):
            print(f"  {i:2}. {x['titulo']} [{x['fuente']}{' ES' if x['espana'] else ''}] · {x['capitulos']} capítulos"
                  f" · {'España' if x['espana'] else 'Latinoamérica'} · parecido {x['parecido']:.2f} · id {x['id']}"
                  + (f" · 📚 ya la tienes («{x['tienes']}»)" if x["tienes"] else ""))
        print(f"\nPara añadir uno: manga-add --elegir ID \"{titulo}\"")
    if como_json:
        print(MARCA_JSON + json.dumps(lista, ensure_ascii=False), flush=True)
    return lista


def anadir(titulo, est, incluir=None, simular=False, solo_espana=False, fuente=None, umbral=0.8, descargar=True,
           elegido=None, avisos=True):
    """elegido: id de la ficha que el usuario ha escogido. Se busca por su título exacto para
    encontrar la misma obra en otras fuentes, y ella pasa a ser la primera de su grupo."""
    refrescar = True
    if elegido:
        im = info_manga(elegido)
        print(f"Elegido por ti: «{im['title']}» [{im['source']['name']}]", flush=True)
        titulo, incluir = im["title"], elegido
        cache = cache_con(elegido)
    else:
        cache = None
    if cache:
        # Se reutiliza la búsqueda que acaba de hacer --candidatos (ahorra 20-60 s), puntuada ahora
        # contra el título de la ficha elegida (y sus otros títulos) para quedarse solo con esa obra.
        print("Usando la búsqueda de hace un momento (sin volver a preguntar a las fuentes)…", flush=True)
        titulos = [titulo] + titulos_alternativos(titulo)
        res = [(f, m, max(parecido(t, m["title"]) for t in titulos)) for f, m, _ in cache["res"]]
        refrescar = False   # los capítulos se acaban de pedir a las fuentes
    else:
        res, titulos = buscar_todo(titulo)
    duplicada = serie_existente(est, titulos)
    if duplicada and incluir not in ids_de(duplicada):
        print(f"📚 Ya tienes «{duplicada['titulo']}» en la biblioteca: en vez de duplicarla, se amplía "
              "con las fuentes nuevas (se conservan las que ya tenía).", flush=True)
        if not incluir:
            incluir = ids_de(duplicada)[0]
    cand = [r for r in res if r[2] >= umbral]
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
        fallar("no hay coincidencias claras; prueba «Elijo yo el candidato» o el título en romaji")
    with ThreadPoolExecutor(8) as ex:
        caps = list(ex.map(lambda r: capitulos(r[1]["id"], refrescar=refrescar), cand))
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
        fallar("se encontró el título, pero ninguna fuente tiene capítulos disponibles")
    espana = sorted([x for x in filas if x[0]["id"] in ESPANA], key=lambda x: -len(x[3]))
    # Latinoamericanas: primero las que ya tienen capítulos descargados (para no bajarlos dos veces)
    resto = sorted([x for x in filas if x[0]["id"] not in ESPANA], key=lambda x: (x[4] == 0, -len(x[3]), -x[2]))
    orden = espana + resto
    print("\nCandidatos:")
    for i, (f, m, p, c, b) in enumerate(orden, 1):
        etiqueta = "España" if f["id"] in ESPANA else "Latinoamérica"
        extra = f" · {b} ya descargados" if b else ""
        print(f"  {i:2}. {m['title']} [{f['name']}] · {len(c)} capítulos · {etiqueta}{extra}")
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
    esp_ok = []
    for x in espana:
        if x[4] or descargable(x[3]):
            esp_ok.append(x)
        else:
            print(f"  ✗ {x[0]['name']} (España): no deja descargar, se descarta")
    lat_ok = []
    if solo_espana and esp_ok and primera and primera in resto:
        resto = [primera]   # «solo España», pero se respeta la ficha latinoamericana que has elegido
    if not (solo_espana and esp_ok) or resto == [primera]:
        for x in resto:
            if len(lat_ok) >= MAX_LATAM and x is not extra:
                continue   # la ficha elegida entra aunque se pase del límite
            if x[4] or descargable(x[3]):
                lat_ok.append(x)
            else:
                print(f"  ✗ {x[0]['name']}: no deja descargar, se descarta")
    if not esp_ok and not lat_ok:
        fallar("ninguna fuente deja descargar las imágenes ahora mismo; prueba más tarde")
    elegida = primera or extra
    if elegida and elegida not in esp_ok + lat_ok:
        print(f"⚠️ La ficha elegida ({elegida[0]['name']}) no deja descargar ahora; se usan las demás fuentes.")

    principal = (esp_ok or lat_ok)[0]
    serie = {"titulo": principal[1]["title"],
             "espana": [entrada(x[0], x[1]) for x in esp_ok],
             "latam": [entrada(x[0], x[1]) for x in lat_ok],
             "fallidos": []}
    # Si alguna ficha ya pertenecía a otra serie, se funden (se conserva su título)
    nuevos = set(ids_de(serie))
    previas = [s for s in est["series"] if nuevos & set(ids_de(s))]
    if duplicada and duplicada not in previas:
        previas.insert(0, duplicada)   # misma obra con otro título: se funde con la que ya tenías
    if previas:
        serie["titulo"] = previas[0]["titulo"]
        serie["fallidos"] = sorted({i for s in previas for i in s.get("fallidos", [])})
        if any(s.get("fija") for s in previas):
            serie["fija"] = True
        # Las fuentes que ya tenía y que esta búsqueda no ha encontrado se conservan
        for s in previas:
            for grupo in ("espana", "latam"):
                for m in s[grupo]:
                    if m["id"] not in nuevos:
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
        avisar(f"✅ «{serie['titulo']}» añadida: ya tenías todos sus capítulos descargados")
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
        if activos and time.time() - p["desde"] < 86400:
            seguir.append(p)
        else:
            hechos.append((p, len(activos), sum(1 for x in mios if x["state"] == "ERROR")))
    if any(x["state"] != "ERROR" for x in d["queue"]) and d["state"] != "STARTED":
        arrancar_descargas()
    if not hechos:
        return
    try:
        subprocess.run([sys.executable, os.path.join(APP, "kavita-escanear.py")], capture_output=True, timeout=120)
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
    caps = {m["id"]: capitulos(m["id"], refrescar=False) for m in serie["espana"] + serie["latam"]}
    bajados = [c["id"] for cs in caps.values() for c in cs if c["isDownloaded"]]
    en_cola = [x["chapter"]["id"] for x in cola() if x["chapter"]["mangaId"] in caps]
    print(f"Serie: {serie['titulo']}")
    print(f"Fuentes: " + " → ".join(m["fuente"] for m in serie["espana"] + serie["latam"]))
    print(f"Capítulos descargados que se borrarán: {len(bajados)} · en cola que se cancelarán: {len(en_cola)}")
    if not confirmar:
        print("\n(No se ha borrado nada. Para borrarla de verdad añade --confirmar)")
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
    ap.add_argument("--candidatos", action="store_true", help="solo lista las fichas encontradas, para elegir una")
    ap.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--elegir", type=int, metavar="ID", help="añade la ficha con ese id (sale en --candidatos)")
    ap.add_argument("--preguntar", action="store_true", help="enseña los candidatos y pregunta cuál añadir")
    ap.add_argument("--fuentes", action="store_true", help="fuentes en español instaladas en Suwayomi y su número")
    ap.add_argument("--comprobar-avisos", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()

    if a.fuentes:
        for s in sorted(fuentes(), key=lambda s: (s["id"] not in ESPANA, s["name"].lower())):
            print(f"{s['id']:>20}  {s['name']} ({s['lang']})" + ("  · España" if s["id"] in ESPANA else ""))
        return
    if a.comprobar_avisos:   # tareas.py; no usa el candado general
        comprobar_avisos()
        return

    if a.avisar:
        avisar(a.avisar)
        enviar_avisos("🛠️ Sistema de manga")
        return
    titulo = " ".join(a.titulo).strip()
    if a.candidatos or a.preguntar:
        # Solo lectura: no espera al candado
        if not titulo:
            ap.error("falta el título")
        lista = candidatos(titulo, como_json=a.json)
        if a.candidatos or not lista:
            return
        n = input("\nNúmero del candidato (vacío para cancelar): ").strip()
        if not n.isdigit() or not 1 <= int(n) <= len(lista):
            print("Cancelado.")
            return
        a.elegir = lista[int(n) - 1]["id"]
    if a.lista:
        # Solo lectura: no espera al candado (guardar_estado es atómico), así la web no se cuelga
        # mientras otra operación de manga-add está en marcha.
        for s in leer_estado()["series"]:
            print(f"{s['titulo']}: " + " → ".join(m["fuente"] for m in s["espana"] + s["latam"]))
        return
    lock = open(os.path.join(BASE, ".manga.lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    est = leer_estado()
    if a.probar_aviso:
        avisar("✅ Prueba: los avisos del sistema de manga funcionan")
        enviar_avisos()
        return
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
                anadir(s["titulo"], est, incluir=ids_de(s)[0], umbral=a.umbral, avisos=False)
            except SystemExit:
                pass
            except Exception as e:
                print(f"error: {e}")
        return
    if a.sincronizar:
        print(time.strftime("%F %T"), "sincronizando", len(est["series"]), "series", flush=True)
        sincronizar(est, a.simular)
        return
    if not titulo and not a.elegir:
        ap.error("falta el título")
    try:
        anadir(titulo, est, incluir=a.incluir, simular=a.simular, solo_espana=a.solo_espana,
               fuente=a.fuente, umbral=a.umbral, descargar=not a.sin_descarga, elegido=a.elegir)
    except Fallo as e:
        if not a.simular:
            avisar(f"❌ No se pudo añadir «{titulo or a.elegir}»: {e.motivo}")
        raise
    finally:
        if not a.simular:
            enviar_avisos()


if __name__ == "__main__":
    main()
