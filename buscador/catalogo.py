"""Qué obras hay, cómo se llaman y cuántos capítulos tienen, según AniList, MangaUpdates y MangaDex.

Las webs de las que se descarga no sirven para saberlo: cada una le pone un título (romaji, inglés o español) y numera a su
manera. Aquí se decide qué obra es, y manga-add.py la busca después en las fuentes por todos sus títulos. Una obra es una ficha:
  id          «al50593» (AniList) o «mu71848480938» (MangaUpdates, para las que AniList no tiene)
  titulo      en romaji; «ingles», «espanol» y «otros» son los demás que se le conocen
  tipo, año, autor, estado, adultos, imagen, popularidad
  capitulos   los que tiene o, si sigue saliendo, por el que va; None si no se sabe
  finales     en qué capítulo acaba según cada catálogo, si está terminada: no siempre dicen lo mismo (ver cuantos_son)
MyAnimeList no tiene un buscador abierto; AniList cuenta lo mismo.
"""
import difflib, html, json, os, re, time, unicodedata, urllib.error, urllib.parse, urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

CACHE = os.path.join(os.environ.get("BUSCADOR_DATOS", "/datos"), ".obras-cache.json")     # las últimas encontradas, para no volver a preguntar al elegir una
VIGENCIA = 86400
TIPOS = {"JP": "Manga", "KR": "Manhwa", "CN": "Manhua", "TW": "Manhua", "HK": "Manhua"}
ESTADOS = {"FINISHED": "terminada", "RELEASING": "en curso", "HIATUS": "en pausa", "CANCELLED": "cancelada", "NOT_YET_RELEASED": "sin publicar"}
EN_KAVITA = {"finished": 4, "complete": 4, "releasing": 0, "ongoing": 0, "not_yet_released": 0, "hiatus": 1, "cancelled": 3}     # ver como_komf


# ---------------------------------------------------------------- títulos

SIGNOS = str.maketrans({"×": " x ", "Ω": " omega ", "ω": " omega ", "α": " alpha ", "β": " beta ", "γ": " gamma ", "√": " root ", "∞": " infinity "})


def normalizar(t):
    # Los signos que distinguen un título de otro no se pueden perder: «Saint Seiya Ω» no es «Saint Seiya»
    t = re.sub("['’‘`´]", "", t.translate(SIGNOS))              # «Hell's Paradise» y «Hells Paradise» son lo mismo
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def parecido(a, b):
    a, b = normalizar(a), normalizar(b)
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


VACIAS = set("a an and the el la los las un una uno unos unas de del y e o u al en no wa ga wo ni to na da mo desu".split())


def mismo_titulo(a, b):
    """Si dos títulos son el mismo salvo erratas, partículas o espacios. El parecido de letras no basta: «La reencarnación de
    un slime» y «La reencarnación de un ángel» se parecen un 85 %, y «Tokyo Ghoul» y «Tokyo Ghoul:re», un 88 %."""
    a, b = normalizar(a), normalizar(b)
    if not a or not b:
        return False
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    a, b = ([x for x in t.split() if x not in VACIAS] for t in (a, b))
    if [x for x in a if x.isdigit()] != [x for x in b if x.isdigit()]:          # otra parte, otra temporada
        return False
    if not a or len(a) != len(b):
        return difflib.SequenceMatcher(None, "".join(a), "".join(b)).ratio() >= 0.95
    return all(x == y or len(x + y) > 4 and difflib.SequenceMatcher(None, x, y).ratio() >= 0.7 for x, y in zip(a, b))


def palabras(t):
    return set(normalizar(t).split())


def legibles(titulos):
    """Los que están en nuestro alfabeto. De «マッシュル-MASHLE- 番外編», que es un especial, solo quedaría «mashle», y es otra obra."""
    return [t for t in titulos if t and all(unicodedata.name(c, "").startswith(("LATIN", "GREEK")) for c in t if c.isalpha())]


ES_SI = set("el los las la del de y una un que por con para mi su es al como más sin soy fue tu lo en".split())
ES_NO = set("the of and to in is my i you with do da dos das um uma em os ao não com sem di il della dei che gli le les du des et une dans je moi "
            "quand mon ma mes nous vous est pas qui pour avec sur per non sono mio mia els amb nit dels der die das und von mit".split())


def en_espanol(t):
    """¿Ese título está en español? Los catálogos los dan todos juntos, sin decir de qué idioma son."""
    t = t.lower()
    if re.search("[ñ¿¡]", t):
        return True
    p = set(re.findall(r"[^\W\d_]+", t))
    return not re.search(r"[^a-záéíóúü\W\d_]", t) and bool(p & ES_SI) and not p & ES_NO


def titulos(x, tecleado=""):
    """(con cuáles buscarla en las fuentes, todos los que se le conocen). Los conocidos son para reconocer sus fichas: en España,
    Kimetsu no Yaiba es «Demon Slayer: Kimetsu no Yaiba». Para buscar basta uno en romaji, otro en inglés y dos en español, y el
    más corto de cada: «Demon Slayer» encuentra las dos cosas."""
    conocidos = {}
    for t in (x["titulo"], x["ingles"], *x["espanol"], *x["otros"]):
        n = normalizar(t)
        if n and (len(n) >= 5 or t in (x["titulo"], x["ingles"])):
            conocidos.setdefault(n, t)
    conocidos, buscar = list(conocidos.values()), []

    def dentro(y, t):       # tal cual, seguido: buscando «Tensei Slime» no sale «Tensei Shitara Slime datta Ken»
        return f" {normalizar(y)} " in f" {normalizar(t)} "

    def corto(t):
        return min([y for y in conocidos if dentro(y, t) and len(palabras(y) - VACIAS) >= 2], key=len, default=t)

    espanoles = [t for t in conocidos if en_espanol(t)]
    for t in [corto(t) for t in (x["titulo"], x["ingles"]) if t] + [corto(t) for t in espanoles[:4]] + [tecleado]:
        if normalizar(t) and not any(dentro(y, t) for y in buscar) and (len(buscar) < 4 or t == tecleado):
            buscar.append(t)
    return buscar, conocidos


# ---------------------------------------------------------------- catálogos

def pedir(url, datos=None, timeout=12):
    req = urllib.request.Request(url, json.dumps(datos).encode() if datos is not None else None,
                                 {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "manga-add"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def si_puede(nombre, funcion, *args):
    """Lo que dé un catálogo, o None si no responde: con los demás basta."""
    try:
        return funcion(*args)
    except Exception as e:
        print(f"({nombre} no responde: {str(e)[:80]})", flush=True)


def si_existe(funcion, *args, **mas):
    """Lo que dé un catálogo, o None si ya no tiene esa obra."""
    try:
        return funcion(*args, **mas)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise


CAMPOS = ("id title{romaji english} synonyms format status chapters startDate{year} popularity isAdult countryOfOrigin coverImage{large}"
          " staff(perPage:4,sort:RELEVANCE){edges{role node{name{full}}}}")


def anilist(consulta, **variables):
    """AniList deja hacer pocas preguntas por minuto; si se pasan, dice cuánto hay que esperar."""
    for quedan in (2, 1, 0):
        try:
            return pedir("https://graphql.anilist.co", {"query": consulta, "variables": variables})["data"]
        except urllib.error.HTTPError as e:
            espera = str(e.headers.get("Retry-After") or "")
            if e.code != 429 or not quedan or not espera.isdigit() or int(espera) > 60:
                raise
            print(f"AniList pide esperar {espera} segundos…", flush=True)
            time.sleep(int(espera) + 1)


def ficha_anilist(m):
    autores = [e["node"]["name"]["full"] for e in (m.get("staff") or {}).get("edges", []) if re.match("story|art|original", e["role"], re.I)]
    romaji, ingles, otros = m["title"]["romaji"], m["title"]["english"], legibles(m["synonyms"])
    if ingles and romaji and m["countryOfOrigin"] != "JP":              # nadie conoce «Na Honjaman Level Up»: es «Solo Leveling»
        romaji, otros = ingles, [romaji, *otros]
    return {"id": f"al{m['id']}", "titulo": romaji or ingles, "ingles": ingles or "", "espanol": [], "otros": otros, "tipo": "One-shot" if m["format"] == "ONE_SHOT" else TIPOS.get(m["countryOfOrigin"], "Cómic"),
            "año": (m["startDate"] or {}).get("year"), "autor": " y ".join(list(dict.fromkeys(autores))[:2]), "estado": ESTADOS.get(m["status"], ""),
            "capitulos": m["chapters"], "adultos": bool(m["isAdult"]), "imagen": m["coverImage"]["large"] or "", "popularidad": m["popularity"] or 1}


def en_anilist(*textos, conocidas=False):
    """Lo que encuentra con cada texto, en una sola pregunta. [conocidas]: también las más leídas que lo llevan en el título, que
    con una palabra suelta se quedan fuera («kaguya» daba veinte obras y ninguna era Kaguya-sama)."""
    if not textos:
        return []
    ordenes = [("p", "")] + [("q", ",sort:POPULARITY_DESC")] * conocidas
    paginas = " ".join("%s%d:Page(perPage:12){media(search:$t%d,type:MANGA,format_not:NOVEL%s){%s}}" % (k, i, i, orden, CAMPOS)
                       for i in range(len(textos)) for k, orden in ordenes)
    d = anilist("query(%s){%s}" % (",".join(f"$t{i}:String" for i in range(len(textos))), paginas), **{f"t{i}": t for i, t in enumerate(textos)})
    return [[ficha_anilist(m) for k, _ in ordenes for m in d[f"{k}{i}"]["media"]] for i in range(len(textos))]


def de_anilist(ident):
    q = "query($i:Int){Media(id:$i,type:MANGA){%s}}" % CAMPOS
    return ficha_anilist(anilist(q, i=ident)["Media"])


def de_varias(idents):
    """{id: ficha} de las que estén en AniList, de cincuenta en cincuenta."""
    q = "query($i:[Int]){Page(perPage:50){media(id_in:$i,type:MANGA){%s}}}" % CAMPOS
    n = [int(i[2:]) for i in idents if i.startswith("al")]
    return {x["id"]: x for k in range(0, len(n), 50) for x in map(ficha_anilist, anilist(q, i=n[k:k + 50])["Page"]["media"])}


def ficha_mangaupdates(r, *titulos):
    generos = {g["genre"].lower() for g in r.get("genres") or []}
    autores = [a["name"].title() for a in r.get("authors") or []]
    return {"id": f"mu{r['series_id']}", "mu": r["series_id"], "titulo": re.sub(r"\s*\([^)]*\)$", "", r["title"]), "ingles": "", "espanol": [],
            "otros": legibles([*titulos, *(t["title"] for t in r.get("associated") or [])]), "tipo": r.get("type") or "Cómic",
            "año": int(str(r["year"])[:4]) if re.match(r"\d{4}", str(r.get("year") or "")) else None, "autor": " y ".join(list(dict.fromkeys(autores))[:2]),
            "estado": ("terminada" if r["completed"] else "en curso") if "completed" in r else "", "capitulos": r.get("latest_chapter") or None,
            "adultos": bool(generos & {"hentai", "adult"}), "imagen": ((r.get("image") or {}).get("url") or {}).get("original") or "",
            "popularidad": 20 * (r.get("rating_votes") or 0) + 1}


def encaja(texto, t):
    """El parecido con el título o con un trozo de él: «frieran» es «Frieren» dentro de «Sousou no Frieren»."""
    n, t = normalizar(texto).split(), normalizar(t).split()
    trozos = [" ".join(t[i:i + len(n)]) for i in range(len(t) - len(n) + 1)] if len(" ".join(n)) >= 6 else []
    return max([parecido(texto, " ".join(t))] + [0.98 * parecido(texto, x) for x in trozos])


def en_mangaupdates(texto):
    """[(cuánto encaja, ficha)], la que más encaja primero. Conoce muchos títulos en español y admite erratas."""
    r = pedir("https://api.mangaupdates.com/v1/series/search", {"search": texto, "perpage": 15})["results"]
    r = [(encaja(texto, x["hit_title"]), x) for x in r if x["record"].get("type") not in ("Novel", "Doujinshi", "Artbook")]
    return [(n, ficha_mangaupdates(x["record"], x["hit_title"])) for n, x in sorted(r, key=lambda x: -x[0]) if n >= 0.84]


def de_mangaupdates(ident):
    return ficha_mangaupdates(pedir(f"https://api.mangaupdates.com/v1/series/{ident}"))


def en_mangadex(x):
    """Lo que sabe MangaDex de esa obra: dice de qué idioma es cada título y enlaza con las fichas de los demás catálogos."""
    p = [("title", x["titulo"]), ("limit", 20), ("order[relevance]", "desc")] + [("contentRating[]", c) for c in ("safe", "suggestive", "erotica", "pornographic")]
    for m in pedir("https://api.mangadex.org/manga?" + urllib.parse.urlencode(p))["data"]:
        a = m["attributes"]
        enlaces = a.get("links") or {}
        mu = int(enlaces["mu"], 36) if re.fullmatch("[0-9a-z]{7}", str(enlaces.get("mu"))) else None      # sus números de antes no sirven
        if x["id"] in (f"al{enlaces.get('al')}", f"mu{mu}"):
            t = [(k, v) for d in [a["title"], *a["altTitles"]] for k, v in d.items()]
            ultimo = a.get("lastChapter") or ""
            return {"espanol": [v for k, v in t if k in ("es", "es-la")], "otros": legibles(v for k, v in t if k.endswith("-ro") or k == "en"), "mu": mu,
                    "ultimo": int(float(ultimo)) if re.fullmatch(r"\d+(\.\d+)?", ultimo) else None}


# ---------------------------------------------------------------- qué obra es

def misma_obra(x, y):
    """Dos fichas de la misma obra en dos catálogos: algún título igual y, más o menos, el mismo año."""
    if x["año"] and y["año"] and abs(x["año"] - y["año"]) > 2:
        return False
    a, c = ({normalizar(t) for t in (z["titulo"], z["ingles"], *z["otros"]) if len(normalizar(t)) >= 3} for z in (x, y))
    return bool(a & c) or mismo_titulo(x["titulo"], y["titulo"])


def puntos(texto, x):
    """Lo probable que es que se busque esa: la que se llama así y, entre varias, la más conocida. La primera que da AniList no
    sirve: «demon slayer» era un manga para adultos en vez de Kimetsu no Yaiba."""
    p, conocidos = palabras(texto), [t for t in (x["titulo"], x["ingles"], *x["espanol"], *x["otros"]) if t]
    igual = max([x.get("encaja", 0)] + [parecido(texto, t) for t in conocidos])
    if igual < 0.75 and not (p and any(p <= palabras(t) for t in conocidos)):
        return 0
    return x["popularidad"] * (20 if igual >= 0.97 else 3 if igual >= 0.75 else 1) * (0.3 if x["adultos"] else 1)


def obras(texto, maximo=12):
    """Las que pueden ser la que se busca, la más probable primero. Vale en romaji, en inglés o en español, a medias o con erratas."""
    with ThreadPoolExecutor(8) as ex:
        al, mu = ex.submit(si_puede, "AniList", lambda: en_anilist(texto, conocidas=True)), ex.submit(si_puede, "MangaUpdates", en_mangaupdates, texto)
        todas = {x["id"]: x for lote in al.result() or [] for x in lote}
        suyas = (mu.result() or [])[:4]
        sueltas = [y for _, y in suyas if not any(misma_obra(x, y) for x in todas.values())]
        mas = si_puede("AniList", lambda: en_anilist(*(y["titulo"] for y in sueltas))) or [[] for _ in sueltas]
        for y, lote in zip(sueltas, mas):
            x = next((x for x in lote if misma_obra(x, y)), y)
            todas.setdefault(x["id"], x)
        for nota, y in suyas:
            x = next(x for x in todas.values() if x["id"] == y["id"] or misma_obra(x, y))
            x["mu"], x["encaja"], x["otros"] = y["mu"], max(x.get("encaja", 0), min(nota, 0.96)), [*x["otros"], *y["otros"]]
        nota = {i: puntos(texto, x) for i, x in todas.items()}
        lista = sorted((x for x in todas.values() if nota[x["id"]] > 0), key=lambda x: -nota[x["id"]])[:maximo]
        # Por qué capítulo van las que no han acabado: AniList no lo dice
        faltan = [x for x in lista if not x["capitulos"] and x.get("mu")][:4]
        for x, d in zip(faltan, ex.map(lambda x: si_puede("MangaUpdates", de_mangaupdates, x["mu"]), faltan)):
            if d:
                x["capitulos"], x["estado"], x["otros"] = d["capitulos"], x["estado"] or d["estado"], [*x["otros"], *d["otros"]]
    for x in lista:         # el nombre de una no vale como apodo de otra
        x["ajenos"] = sorted({normalizar(t) for y in lista if y is not x for t in (y["titulo"], y["ingles"])} - {"", normalizar(x["titulo"]), normalizar(x["ingles"])})
    guardar(lista)
    return lista


def _guardadas():
    try:
        with open(CACHE) as f:
            return {i: x for i, x in json.load(f).items() if x["hora"] > time.time() - VIGENCIA}
    except Exception:
        return {}


def guardar(lista):
    hay = _guardadas() | {x["id"]: x | {"hora": time.time()} for x in lista}
    tmp = f"{CACHE}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(dict(list(hay.items())[-200:]), f, ensure_ascii=False)
    os.replace(tmp, CACHE)


def completa(x):
    """La ficha con lo que saben los demás catálogos: cómo se llama en español y en qué capítulo acaba."""
    x = x | {"espanol": list(x["espanol"]), "otros": list(x["otros"])}
    md = si_puede("MangaDex", en_mangadex, x) or {"espanol": [], "otros": [], "mu": None, "ultimo": None}
    x["espanol"] += md["espanol"]
    x["otros"] += md["otros"]
    mu = x.get("mu") or md["mu"] or next((y["mu"] for _, y in si_puede("MangaUpdates", en_mangaupdates, x["titulo"]) or [] if misma_obra(x, y)), None)
    mu = (si_puede("MangaUpdates", de_mangaupdates, mu) if mu else None) or {"mu": mu, "otros": [], "capitulos": None, "estado": ""}
    x["otros"] += mu["otros"]
    x["finales"] = []
    if x["estado"] == "terminada":
        suyo = x["capitulos"] if x["id"].startswith("al") else None
        x["finales"] = [n for n in (suyo, md["ultimo"], mu["capitulos"] if mu["estado"] == "terminada" else None) if n]
    x["mu"], x["capitulos"] = mu["mu"], x["capitulos"] or mu["capitulos"]
    for k in ("espanol", "otros"):
        x[k] = [t for t in x[k] if normalizar(t) not in x.get("ajenos", ())]
    return x


def obra(ident):
    """La ficha completa de una obra por su id."""
    if not re.fullmatch(r"(al|mu)\d+", ident):
        raise ValueError(f"«{ident}» no es el id de una obra")
    x = _guardadas().get(ident) or (de_anilist if ident.startswith("al") else de_mangaupdates)(int(ident[2:]))
    return completa(x)


def como_komf(enlaces):
    """Lo que pone Komf en la ficha de Kavita a la obra de esos enlaces, que son los que deja él: el estado, el año y las quince etiquetas con
    más votos de cada catálogo. Manda el primero, y lo que no diga ninguno no va."""
    res = {"tags": []}
    for enlace in enlaces.split(","):
        if (m := re.search(r"mangaupdates\.com/series/([0-9a-z]+)", enlace)) and (x := si_existe(pedir, f"https://api.mangaupdates.com/v1/series/{int(m[1], 36)}")):
            estados = {e.lower() for e in re.findall(r"\((.*?)\)", x.get("status") or "")}        # «12 Volumes (Complete)», y otra línea por cada edición
            estado, año = estados.pop() if len(estados) == 1 else "", str(x.get("year") or "")[:4]
            votadas = [(c["votes"], html.unescape(c["category"])) for c in x.get("categories") or []]
        elif (m := re.search(r"anilist\.co/manga/(\d+)", enlace)) and (
                x := si_existe(anilist, "query($i:Int){Media(id:$i,type:MANGA){status startDate{year} tags{name rank}}}", i=int(m[1]))):
            x = x["Media"]
            estado, año = (x["status"] or "").lower(), str((x["startDate"] or {}).get("year") or "")
            votadas = [(t["rank"], t["name"]) for t in x["tags"] or [] if (t["rank"] or 0) >= 60]
        else:
            continue
        if estado in EN_KAVITA:
            res.setdefault("publicationStatus", EN_KAVITA[estado])
        if año.isdigit():
            res.setdefault("releaseYear", int(año))
        res["tags"] += [{"id": 0, "title": t} for _, t in sorted(votadas, key=lambda v: -v[0])[:15]]
    return {c: v for c, v in res.items() if v != []}


def cuantos_son(x, topes=()):
    """En qué capítulo acaba una obra terminada, o None si no está claro. [topes]: en cuál acaba cada fuente. Los catálogos no
    siempre aciertan: AniList cuenta los extras (207 en Kimetsu no Yaiba, que acaba en el 205) y MangaUpdates se queda atrás (104
    en BTOOOM!, que acaba en el 125). Tienen que decirlo dos, o uno y que alguna fuente acabe ahí."""
    dicen, hay = Counter(x.get("finales", ())), Counter(topes)

    def margen(n):                                  # los extras y prólogos que unos cuentan y otros no
        return max(3, n * 0.03)

    creibles = [n for n in dicen if sum(t > n + margen(n) for t in topes) <= len(topes) / 3]
    alto = max([n for n in creibles if dicen[n] >= 2] or creibles, default=0)       # las fuentes pueden haberse quedado a medias
    votos = {n: (hay[n], dicen[n], n) for n in creibles if abs(alto - n) <= margen(alto) and (hay[n] or dicen[n] >= 2)}
    return max(votos, key=votos.get, default=None)


def resumen(x):
    """«Manga de Junya Inoue, 2009 · terminada, 125 capítulos»"""
    n = x["capitulos"]
    van = "" if not n else f"{n} capítulo{'s' if n != 1 else ''}" if x["estado"] == "terminada" else f"va por el {n}"
    return " · ".join(t for t in (f"{x['tipo']}{' de ' + x['autor'] if x['autor'] else ''}{', ' + str(x['año']) if x['año'] else ''}",
                                  ", ".join(t for t in (x["estado"], van) if t)) if t)
