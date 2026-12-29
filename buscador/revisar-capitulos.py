#!/usr/bin/env python3
"""Revisa los capítulos recién bajados antes de que lleguen a Kavita (lo lanza tareas.py cada 5 min).

Las fuentes publican a veces el original sin traducir, repiten capítulos, los dejan a medias o numeran distinto que
las demás. De cada capítulo nuevo se mira:
  idioma       se lee el texto de unas páginas. Si no está en español se aparta y se pide a otra fuente; si ninguna lo
               tiene, se vuelve a probar a los días, porque suelen cambiarlo por el traducido
  repetido     se comparan sus páginas con las del resto de la serie
  numeración   al pasar de una fuente a otra se comprueba que el mismo número es el mismo capítulo en las dos
  incompleto   páginas que no se abren, o muchas menos que en otra fuente; o muchas más, porque es de otra obra
  tiras        páginas de manga pegadas en imágenes larguísimas, si otra fuente las tiene sueltas
Y se le quita lo que sobra: el capítulo que viene dos veces en el mismo archivo y las imágenes que no son del cómic.
Lo que decide queda en series.json («descartados» y «numeracion», ver manga-add.py), se avisa por Telegram si está
configurado y siempre se ve con «docker compose logs tareas».

  revisar-capitulos --nuevos             los que falten por revisar
  revisar-capitulos --informe [serie]    repasa todo lo que hay, menos el idioma, sin cambiar nada
  revisar-capitulos --espana [serie]     busca en las fuentes de España las series que no las tienen (tareas.py, cada noche)
  revisar-capitulos --aceptar ID         da por bueno un capítulo apartado (su número sale en el aviso)
"""
import collections, contextlib, fcntl, importlib.util, io, os, re, subprocess, sys, time, zipfile
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")      # ver huellas.py
import numpy as np
from PIL import Image

import huellas as h

APP = os.path.dirname(os.path.realpath(__file__))
_s = importlib.util.spec_from_file_location("manga_add", os.path.join(APP, "manga-add.py"))
b = importlib.util.module_from_spec(_s)
_s.loader.exec_module(b)

BASE, BIBLIO = b.BASE, b.BIBLIO
CERCA = (0, 1, -1, 2, -2, 3, -3)        # desfases que se prueban al comparar la numeración de dos fuentes
LECTORES = max(2, (os.cpu_count() or 2) - 2)
MISMO = .3                              # parte de las páginas que coinciden en un mismo capítulo de dos escaneos (en otro, ninguna)


# ---------------------------------------------------------------- idioma

ESPANOL = set("""que los las por con una para como más mas esto esta este eso ese qué está muy del ella nos son ser fue hay todo bien aquí ahora
    solo cuando porque sin también tan vez así algo nada quien cómo soy eres era tiene tengo puede puedo hacer vamos gracias señor mucho mejor
    nunca siempre entonces sobre hasta desde les voy pero han has hemos todos todas otra otro ellos esos estos estás estoy están sido sus tus mis
    fui dónde donde quién cuál hace hacia tenemos tienes creo parece dijo usted ustedes nosotros verdad tiempo años noche día hombre mundo contra
    entre antes después aún aunque mientras quiero quieres debe debo mismo misma cosa cosas estaba había eran será""".split())
INGLES = set("""the and you that this was what for are have with not they your can all just but his him her she there out don know how who will get see
    here did from right one been would about them then when why well really want think were going has had our their where even now let come back
    more than only""".split()) - ESPANOL
BASTA, POCO = 10, 5                     # palabras corrientes leídas para darlo por español, y por dudoso


def png(datos, alto_max):
    im = Image.open(io.BytesIO(datos)).convert("L")
    w, a = im.size
    if a > 2.2 * w:                                                     # de una tira larga, un trozo del medio
        im = im.crop((0, int(a * .35), w, int(a * .35) + int(3 * w)))
        a = im.size[1]
    e = min(2.0, alto_max / a) if a <= 2.2 * w else min(2.0, 1200 / w)
    im = im.resize((round(w * e), round(a * e)), Image.LANCZOS)
    f = io.BytesIO()
    im.save(f, "PNG", compress_level=1)
    return f.getvalue()


def tesseract(datos, *opciones):
    r = subprocess.run(["tesseract", "-", "-", *opciones], input=datos, capture_output=True, env={**os.environ, "OMP_THREAD_LIMIT": "1"}, timeout=120)
    return r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")


def leer(datos):
    """Palabras de tres letras o más que se leen en una página."""
    r = tesseract(png(datos, 2000), "-l", "spa+eng", "--psm", "11", "tsv")
    palabras = (c[11] for c in (l.split("\t") for l in r.splitlines()[1:]) if len(c) > 11 and c[11].strip() and float(c[10]) >= 50)
    return [p for p in (re.sub(r"[^a-záéíóúüñ]", "", x.lower()) for x in palabras) if len(p) >= 3]


def por_pagina(paginas):
    """[(españolas, inglesas)] de cada página, entre las palabras corrientes."""
    def una(datos):
        try:
            p = leer(datos)
        except Exception:
            return 0, 0
        return sum(x in ESPANOL for x in p), sum(x in INGLES for x in p)

    with ThreadPoolExecutor(LECTORES) as ex:
        return list(ex.map(una, paginas))


def contar(paginas):
    """(españolas, inglesas) en todas esas páginas."""
    r = por_pagina(paginas)
    return sum(x for x, _ in r), sum(y for _, y in r)


def oriental(paginas):
    """¿Están en japonés o coreano? Tienen que parecerlo al menos dos de unas ocho páginas: con una no basta, que hay
    capítulos traducidos con la portada o el resumen de la revista. (Medido: sin traducir, 1,8 o más; traducidos, 1,2.)"""
    def una(datos):
        try:
            r = tesseract(png(datos, 2200), "--psm", "0", "-c", "min_characters_to_try=12")
        except Exception:
            return 0
        letra, seguro = re.search(r"Script: (\w+)", r), re.search(r"Script confidence: ([\d.]+)", r)
        return float(seguro[1]) if letra and seguro and letra[1] in ("Japanese", "Korean", "Hangul", "Han", "Hiragana", "Katakana") else 0

    with ThreadPoolExecutor(LECTORES) as ex:
        r = list(ex.map(una, paginas))
    return sum(x >= .45 for x in r) >= 2 and sum(min(x, 1.2) for x in r) >= 1.7


def repartidas(n, cuantas, menos=()):
    """Números de página repartidos por el capítulo, sin la portada."""
    todas = [i for i in range(1 if n > 6 else 0, n) if i not in menos]
    if len(todas) <= cuantas:
        return todas
    return sorted({todas[round(i * (len(todas) - 1) / (cuantas - 1))] for i in range(cuantas)})


def idioma(n, abrir):
    """("es" | "en" | "ja" | "", españolas por página) de un capítulo de [n] páginas; [abrir] da los datos de una. Se leen
    seis y, si no basta (hay capítulos casi sin texto), algunas más. «ja» es japonés o coreano.
    Se mira en cuántas páginas hay cada idioma, y no solo cuántas palabras: a algunos capítulos traducidos se les quedó una
    página en inglés o llevan anuncios japoneses, y otros sin traducir traen una página de aviso en español."""
    vistas, r = set(), []

    def en_japones():
        return oriental([d for d in (abrir(i) for i in repartidas(n, 8)) if d])

    for cuantas in (6, 8, 10):
        ahora = repartidas(n, cuantas, vistas)
        vistas |= set(ahora)
        r += por_pagina([d for d in (abrir(i) for i in ahora) if d])
        es, en = sum(x for x, _ in r), sum(y for _, y in r)
        en_ingles, en_espanol = sum(y >= 4 and y > 3 * x for x, y in r), sum(x >= 3 and x > y for x, y in r)
        if es >= BASTA and es > en and en_espanol >= 2:
            return "es", es / len(vistas)
        if en >= 12 and en > 3 * es and en_ingles >= 3 and en_ingles > 2 * en_espanol:
            return "en", es / len(vistas)
        if cuantas == 6 and es <= POCO and not en_espanol and en_ingles < 2 and en_japones():
            return "ja", es / len(vistas)
        if not ahora:
            break
    if en >= 12 and en_ingles >= 2 and not en_espanol:
        lengua = "en"
    elif en_espanol >= 2 and es > en:
        lengua = "es"
    elif en_ingles < 2 and en_japones():
        lengua = "ja"
    else:
        lengua = "es" if es >= BASTA and es > en else ""
    return lengua, es / max(len(vistas), 1)


# ---------------------------------------------------------------- lo que hay en las fuentes

def imagen(ruta):
    for _ in range(2):
        try:
            r = b.urllib.request.Request(b.SUWAYOMI + ruta, headers={"Authorization": b.AUTH})
            with b.WEB.open(r, timeout=30) as f:
                if f.headers.get("Content-Type", "").startswith("image/"):
                    return f.read()
        except Exception:
            pass
    return None


_paginas = {}


def paginas_web(c):
    """Las páginas de un capítulo en su fuente, sin descargarlo. Vacío si no responde."""
    if c["id"] not in _paginas:
        try:
            _paginas[c["id"]] = b.gql("mutation($id:Int!){fetchChapterPages(input:{chapterId:$id}){pages}}", {"id": c["id"]}, timeout=45)["fetchChapterPages"]["pages"]
        except Exception:
            _paginas[c["id"]] = []
    return _paginas[c["id"]]


_huellas_web = {}


def huellas_web(c, cuantas=10):
    """Las huellas de unas páginas seguidas del principio de un capítulo (tras los créditos), o None."""
    if c["id"] not in _huellas_web:
        p = paginas_web(c)
        a = 3 if len(p) >= cuantas + 3 else 0
        with ThreadPoolExecutor(4) as ex:
            datos = list(ex.map(imagen, p[a:a + cuantas]))
        hs = []
        for d in datos:
            try:
                hs.append(h.huella(d) if d else None)
            except Exception:
                hs.append(None)
        _huellas_web[c["id"]] = h.Capitulo(hs=hs) if sum(x is not None for x in hs) >= 3 else None
    return _huellas_web[c["id"]]


def mismo(c, d):
    """¿Son el mismo capítulo, por unas páginas de la web? None si no se puede saber."""
    u, v = huellas_web(c), huellas_web(d)
    if not u or not v or u.tira and v.tira:
        return None

    def parte(a, z):
        n, de = h.comunes(a, z)
        return n / de if de and n >= min(3, max(2, de)) else 0
    return max(parte(u, v), parte(v, u)) >= MISMO


# ---------------------------------------------------------------- una serie

class Serie:
    """Una serie de series.json con sus capítulos en cada fuente y las huellas de los que están en el disco."""

    def __init__(self, serie, db):
        self.s, self.db = serie, db
        self.orden = serie["espana"] + serie["latam"]
        self.espana = {m["id"] for m in serie["espana"]}
        self.caps, self.manga = [], {m["id"]: m for m in self.orden}
        for m in self.orden:
            for c in b.capitulos_y_rutas(m["id"]):
                self.caps.append(c | {"manga": m["id"], "suyo": c["chapterNumber"], "n": b.numero_en(serie, m, c)})
        self.por_ruta = {c["ruta"]: c for c in self.caps if c["isDownloaded"]}
        self.por_numero = {}                                             # {(fuente, número): capítulo}, antes los del disco
        for c in sorted(self.caps, key=lambda c: c["isDownloaded"]):
            self.por_numero[c["manga"], c["n"]] = c
        self.disco, self.en_disco = [], {}
        self._creditos = None

    def cargar(self):
        """Los capítulos del disco, con sus huellas, por orden."""
        for ruta, c in self.por_ruta.items():
            f = self.db.execute("SELECT paginas, ilegibles, alto, idioma, revisado, h FROM capitulo WHERE ruta=?", (ruta,)).fetchone()
            if f and f[5] and c["n"] is not None:
                self.disco.append(h.Capitulo(f[5], ruta=ruta, paginas=f[0], ilegibles=f[1], alto=f[2], idioma=f[3], revisado=f[4], c=c, n=c["n"]))
        self.cuantos = collections.Counter(x.c["manga"] for x in self.disco)
        self.disco.sort(key=lambda x: x.n)
        self.en_disco = {x.c["id"]: x for x in self.disco}
        return self

    @property
    def creditos(self):
        """Páginas que se repiten en cuatro capítulos o más: portadas del grupo, avisos y anuncios."""
        if self._creditos is None:
            x, q = [], []
            for k, c in enumerate(self.disco):
                u = np.where(c.util)[0]
                u = u[(c.i[u] < 5) | (c.i[u] >= c.paginas - 5)]
                x.append(c.x[u])
                q += [k] * len(u)
            x, q = np.vstack(x) if x else np.zeros((0, h.LADO ** 2), np.float32), np.array(q)
            malas = np.zeros(len(x), bool)
            for i in range(0, len(x), 2000):
                g = x[i:i + 2000] @ x.T > .95
                malas[i:i + 2000] = [len(set(q[f])) >= 4 for f in g]
            self._creditos = x[malas]
        return self._creditos

    def fuera(self, c):
        """Cuáles de las páginas de [c] son de créditos."""
        if not len(self.creditos) or not len(c.x):
            return np.zeros(len(c.x), bool)
        return (c.x @ self.creditos.T).max(1) > .95

    def parte(self, a, d):
        """Qué parte de [a] está en [d] (0 a 1), si son páginas suficientes para saberlo."""
        f = self.fuera(a)
        n, de = h.comunes(a, d, f)
        return n / de if de and n >= min(3, max(2, de)) else 0

    def es_espana(self, c):
        return c["manga"] in self.espana

    def fuente(self, c):
        return self.manga[c["manga"]]["fuente"]

    def otros(self, c):
        """Las demás versiones de ese número, por prioridad, sin las apartadas."""
        apartados = {**self.s.get("descartados", {}), **self.s.get("fallidos", {})}
        lugar = {m["id"]: i for i, m in enumerate(self.orden)}
        return sorted((x for x in self.caps if x["n"] == c["n"] and x["id"] != c["id"] and str(x["id"]) not in apartados),
                      key=lambda x: (bool(b.VARIOS.search(x["name"] or "")), lugar[x["manga"]]))

    # ---- las comprobaciones: cada una devuelve lo que habría que hacer

    def incompleto(self, x):
        if x.ilegibles:
            return [("descartar", x.c, "incompleto", "tiene páginas que no se abren")]
        # Pasado el final de la obra, cada fuente numera los especiales a su manera: el 206 de Demon Slayer es uno en cada una
        if x.n != int(x.n) or x.n > (self.s.get("obra", {}).get("capitulos") or x.n):
            return []
        cerca = sorted(y.alto for y in self.disco if y is not x and y.n == int(y.n) and abs(y.n - x.n) <= 8)
        normal = cerca[len(cerca) // 2] if len(cerca) >= 4 else None
        if x.alto >= 7 and (not normal or .75 * normal <= x.alto <= 2.2 * normal):
            return []
        # Más corto de lo normal, o el doble de largo: se cuenta en otras dos fuentes (sin tiras largas, que engañan)
        otras = [(o, len(paginas_web(o))) for o in self.otros(x.c)[:5]]
        otras = [(o, n) for o, n in otras if n >= 8][:2]
        if not otras or len(otras) == 2 and max(n for _, n in otras) > 1.4 * min(n for _, n in otras):
            return []
        n = min(n for _, n in otras)
        if n >= (1.5 if len(otras) == 2 else 1.8) * x.alto:
            return [("descartar", x.c, "incompleto", f"tiene {x.paginas} páginas y en {self.fuente(otras[0][0])} son {otras[0][1]}")]
        if len(otras) < 2 or x.alto < 2 * n or self.es_espana(x.c):
            return []
        u, v = (huellas_web(o) for o, _ in otras)                       # las otras dos, iguales entre sí y distintas de esta
        if u and v and len(u) >= 5 and len(v) >= 5 and self.parte(u, v) >= .3 and max(self.parte(u, x), self.parte(v, x)) == 0:
            return [("descartar", x.c, "otra obra", f"no es de esta serie: no se parece al {x.n:g} de {self.fuente(otras[0][0])} ni al de {self.fuente(otras[1][0])}")]
        return []

    def en_tiras(self, x):
        """Páginas pegadas de diez en diez en imágenes larguísimas, que en un lector de páginas no se pueden leer, si el resto
        de la serie va en páginas y hay una fuente que las tiene sueltas (en un webtoon todo son tiras)."""
        if not x.tira or self.es_espana(x.c) or 2 * sum(y.tira for y in self.disco) > len(self.disco):
            return []
        res = [x.c]
        for o in self.otros(x.c):
            n = len(paginas_web(o))
            if n >= max(8, 2 * x.paginas):
                return [("descartar", c, "tiras", f"son páginas pegadas en tiras largas; {self.fuente(o)} las tiene sueltas") for c in res]
            if n:                                                        # la siguiente en la lista también las pega
                res.append(o)
        return []

    def sin_traducir(self, x):
        with zipfile.ZipFile(os.path.join(BIBLIO, x.ruta)) as z:
            nombres = h.paginas(z)
            lengua, es = idioma(len(nombres), lambda i: z.read(nombres[i]))
        if lengua in ("en", "ja"):
            return lengua, [("descartar", x.c, "idioma", "está en inglés" if lengua == "en" else "está sin traducir, en japonés o coreano")]
        if lengua == "es":
            return "es", []
        # Casi sin texto en español: o es de pura acción o no está traducido. Lo dice la versión de otra fuente
        for o in self.otros(x.c)[:3]:
            p = paginas_web(o)
            if len(p) < 4:
                continue
            otra, es2 = idioma(len(p), lambda i: imagen(p[i]))
            if otra == "es" and es2 >= max(4 * es, 1):
                return "?", [("descartar", x.c, "idioma", f"no está en español ({self.fuente(o)} sí lo tiene)")]
            if otra == "es":
                break
        return "", []

    def repetido(self, x):
        res, en = [], []
        for y in self.disco:
            if y is x or y.n == x.n or (x.tira or y.tira) and abs(x.n - y.n) > 4:        # comparar tiras largas cuesta mucho
                continue
            en_y, en_x = self.parte(x, y), self.parte(y, x)
            if en_y >= .5 and en_x >= .5 or en_y >= .7 and len(x) >= 4 or en_x >= .7 and len(y) >= 4:
                en.append((y, en_y, en_x))
        if len(en) > 3:                                                  # tantos a la vez no es que se repita: es publicidad
            return []
        for y, en_y, en_x in en:
            if any(r[1] is x.c for r in res):
                break
            if en_y >= .5 and en_x >= .5:                                # el mismo capítulo con dos números
                res += self.mismo(x, y)
            else:                                                        # uno está entero dentro del otro
                dentro, otro = (x, y) if en_y >= .7 else (y, x)
                if not self.traducido_aparte(dentro, otro):
                    res.append(self.sobra(dentro, otro, "está dentro del"))
        return res

    def traducido_aparte(self, x, y):
        """¿Trae [x] en español unas páginas que en [y] están sin traducir? Hay capítulos que llevan al final los extras del
        tomo en japonés, y otros los publican aparte, traducidos."""
        def espanol(c, cuales):
            with zipfile.ZipFile(os.path.join(BIBLIO, c.ruta)) as z:
                nombres = h.paginas(z)
                return contar([z.read(nombres[i]) for i in cuales])[0]

        p = h.parejas(x, y)
        p = p[::max(1, len(p) // 5)][:6]
        return len(p) >= 2 and espanol(x, [i for i, _ in p]) >= max(4, 3 * espanol(y, [j for _, j in p]))

    def sobra(self, malo, bueno, como="repite el"):
        """[malo] se quita, salvo que sea de España y el otro no."""
        if self.es_espana(malo.c) and not self.es_espana(bueno.c):
            malo, bueno, como = bueno, malo, "repite el"
        return "descartar", malo.c, "repetido", f"{como} {bueno.n:g} ({self.fuente(bueno.c)})"

    def mismo(self, x, y):
        """Dos números, un capítulo."""
        ente_x, ente_y = x.n == int(x.n), y.n == int(y.n)
        if x.c["manga"] != y.c["manga"] and ente_x and ente_y:
            return self.desacuerdo(x.c, y.c)
        if ente_x and ente_y:                                            # la misma fuente se repite: ¿cuál es de verdad?
            for o in self.caps:
                if o["manga"] != x.c["manga"] and o["n"] in (x.n, y.n) and self.iguales(o, x.c):
                    return [self.sobra(y, x) if o["n"] == x.n else self.sobra(x, y)]
            return [self.sobra(max(x, y, key=lambda c: c.n), min(x, y, key=lambda c: c.n))]
        if ente_x or ente_y:
            return [self.sobra(x, y) if ente_y else self.sobra(y, x)]
        usan = {z.n: sum((m["id"], z.n) in self.por_numero for m in self.orden) for z in (x, y)}     # dos extras: el número más usado
        return [self.sobra(y, x) if usan[x.n] > usan[y.n] else self.sobra(x, y)]

    # ---- las fuentes que no numeran igual

    def iguales(self, c, d):
        """¿Son el mismo capítulo? Con las páginas del disco o, si no está, con unas de la web. None si no se puede saber."""
        u, v = (self.en_disco.get(x["id"]) or huellas_web(x) for x in (c, d))
        if not u or not v or u.tira and v.tira:
            return None
        return max(self.parte(u, v), self.parte(v, u)) >= MISMO

    def en_la_fuente(self, m, c):
        """El capítulo [c] en la fuente [m], que puede tenerlo con un número algo distinto."""
        return next((o for j in CERCA if (o := self.por_numero.get((m, c["n"] + j))) and self.iguales(o, c)), None)

    def otra_numeracion(self, x):
        """Si el capítulo de antes o el de después son de otra fuente, comprueba que las dos numeran igual. Cada paso de una
        fuente a otra se mira una vez."""
        if x.n != int(x.n):
            return []
        for p in (max((y for y in self.disco if y.n < x.n and y.n == int(y.n)), key=lambda y: y.n, default=None),
                  min((y for y in self.disco if y.n > x.n and y.n == int(y.n)), key=lambda y: y.n, default=None)):
            if not p or p.c["manga"] == x.c["manga"] or abs(p.n - x.n) > 3:
                continue
            clave = f"{x.c['id']}-{p.c['id']}"
            if self.db.execute("SELECT 1 FROM frontera WHERE clave=?", (clave,)).fetchone():
                continue
            # Uno de los dos, buscado en la fuente del otro; o los dos en una tercera, con esos mismos números
            c, o = next(((a.c, o) for a, z in ((p, x), (x, p)) if (o := self.en_la_fuente(z.c["manga"], a.c))), (None, None))
            igual = c and c["n"] == o["n"] or not c and any(
                all((q := self.por_numero.get((m["id"], y.n))) and self.iguales(q, y.c) for y in (p, x))
                for m in self.orden if m["id"] not in (p.c["manga"], x.c["manga"]))
            resultado = "igual" if igual else f"el {c['n']:g} de {self.fuente(c)} es el {o['n']:g} de {self.fuente(o)}" if c else "no se puede saber"
            self.db.execute("INSERT OR REPLACE INTO frontera VALUES(?,?,?)", (clave, resultado, time.time()))
            self.db.commit()
            if c and not igual:
                return self.desacuerdo(c, o)
        return self.control(x) if x.n % 50 == 0 or x.n == max(y.n for y in self.disco if y.n == int(y.n)) else []

    def control(self, x):
        """El último capítulo, y uno de cada cincuenta, se buscan además en otras dos fuentes, y si las dos le dan otro número
        es que va mal esta. La que cuenta un extra como entero parece la más completa, y se usaría sola hasta el final."""
        clave, otros = f"control-{x.c['id']}", []
        if self.db.execute("SELECT 1 FROM frontera WHERE clave=?", (clave,)).fetchone():
            return []
        for m in self.orden:
            if m["id"] != x.c["manga"] and len(otros) < 2 and (o := self.en_la_fuente(m["id"], x.c)):
                otros.append(o)
        self.db.execute("INSERT OR REPLACE INTO frontera VALUES(?,?,?)", (clave, " y ".join(f"{o['n']:g} en {self.fuente(o)}" for o in otros) or "no se puede saber", time.time()))
        self.db.commit()
        return self.desacuerdo(x.c, otros[0]) if len(otros) == 2 and otros[0]["n"] == otros[1]["n"] != x.n else []

    def desacuerdo(self, c, o):
        """[c] y [o] son el mismo capítulo, y sus fuentes le dan distinto número. Se pregunta a las demás y se corrige a la que
        se queda sola, sea la que sea: también las de España se saltan alguno y numeran los siguientes como si nada."""
        votos = {c["n"]: [c["manga"]], o["n"]: [o["manga"]]}              # {número: fuentes que se lo dan}
        for m in self.orden:
            if m["id"] not in (c["manga"], o["manga"]) and (q := self.en_la_fuente(m["id"], c)):
                votos.setdefault(q["n"], []).append(m["id"])
        # Las de España cuentan como una: suelen publicar la misma edición, con sus mismos fallos
        peso = {n: len({"es" if m in self.espana else m for m in v}) for n, v in votos.items()}
        ganan = [n for n in votos if peso[n] == max(peso.values())]
        if len(ganan) == 1:
            return [x for q in (c, o) if q["n"] != ganan[0] for x in self.corrige(q, ganan[0] - q["n"], votos[ganan[0]])]
        # Empate. Manda la de España y, entre iguales, la que tiene más; salvo que vaya por detrás porque se salta un
        # capítulo: ajustando la otra, ese se perdería sin que se notara
        ec, eo = self.es_espana(c), self.es_espana(o)
        manda, otro = (c, o) if ec and not eo or ec == eo and self.cuantos[c["manga"]] >= self.cuantos[o["manga"]] else (o, c)
        if manda["n"] < otro["n"] and self.se_salta(manda, otro):
            return self.corrige(manda, otro["n"] - manda["n"], [otro["manga"]])
        return self.corrige(otro, manda["n"] - otro["n"], [manda["manga"]])

    def tramo(self, c, k, segun):
        """(los capítulos enteros de la fuente de [c], el primero y el último de los seguidos, alrededor de él, que en las
        fuentes [segun] tienen [k] más)."""
        suyos = sorted((x for (m, n), x in self.por_numero.items() if m == c["manga"] and n is not None and n == int(n)), key=lambda x: x["n"])
        aqui = next(i for i, x in enumerate(suyos) if x["n"] == c["n"])

        def va(i):
            for m in segun:
                q = self.por_numero.get((m, suyos[i]["n"] + k))
                v = self.iguales(q, suyos[i]) if q else None
                if v is not None:
                    return v

        def limite(paso):
            fin = len(suyos) - 1 if paso > 0 else 0
            saltos = [aqui + paso * q for q in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512) if q < abs(fin - aqui)] + [fin] * (fin != aqui)
            bien, mal = aqui, None
            for i in saltos:                                             # de cerca a lejos hasta uno que no…
                v = va(i)
                if v is False:
                    mal = i
                    break
                bien = i if v else bien
            if mal is None:
                return fin
            while abs(mal - bien) > 1:                                   # …y entre ese y el último que sí, por mitades
                medio, (a, z) = (bien + mal) / 2, sorted((bien, mal))
                for i in sorted(range(a + 1, z), key=lambda i: abs(i - medio))[:5]:
                    v = va(i)
                    if v is not None:
                        break
                else:
                    break
                bien, mal = (i, mal) if v else (bien, i)
            return bien

        return suyos, limite(-1), limite(1)

    def corrige(self, c, k, segun):
        """Las órdenes para sumar [k] a los números de la fuente de [c] en el tramo en que va desplazada."""
        suyos, a, z = self.tramo(c, k, segun)
        donde = f", del {suyos[a]['n']:g} al {suyos[z]['n']:g}" if z > a else ""
        res = [("desfase", suyos[a], k, f"el {c['n']:g} de {self.fuente(c)} es el {c['n'] + k:g}{donde}", None if z == len(suyos) - 1 else suyos[z]["suyo"])]
        # Si va por delante, el de justo antes es un extra que cuenta como entero y quitaría el sitio al de verdad: medio menos
        antes = suyos[a - 1] if k == -1 and a else None
        if antes and antes["n"] == suyos[a]["n"] - 1 and all(self.iguales(q, antes) is False for m in segun if (q := self.por_numero.get((m, antes["n"])))):
            res.append(("desfase", antes, -.5, f"el {antes['n']:g} de {self.fuente(c)} es un extra, el {antes['n'] - .5:g}", antes["suyo"]))
        return res

    def se_salta(self, c, o):
        """¿Va la fuente de [c] por detrás de la de [o] porque le falta un capítulo que la otra sí tiene?"""
        d = o["n"] - c["n"]
        suyos, a, _ = self.tramo(c, d, [o["manga"]])
        antes = a and self.por_numero.get((o["manga"], suyos[a - 1]["n"]))
        if not antes or not self.iguales(antes, suyos[a - 1]):           # ya empezaban distintas
            return False
        en_medio = [q for (m, n), q in self.por_numero.items() if m == o["manga"] and n is not None and n == int(n) and suyos[a - 1]["n"] < n < suyos[a]["n"] + d]
        cerca = [y for y in self.disco if suyos[a - 1]["n"] <= y.n <= suyos[a]["n"] + d and y.c["manga"] != o["manga"]]
        # Si alguno de los de en medio sí está, con otro número, es que la otra cuenta como entero un extra
        return bool(en_medio) and not any(self.iguales(q, y.c) for q in en_medio[:4] for y in cerca)


# ---------------------------------------------------------------- aplicar lo decidido

def desfase(serie, c, suma, hasta=None):
    """Desde ese capítulo (y hasta el [hasta], si se dice), los números de esa fuente se corrigen en [suma]."""
    r = serie.setdefault("numeracion", {}).setdefault("desfases", {}).setdefault(str(c["manga"]), [])
    sin_fin = float("inf")
    tramos = [(d["desde"], round(d.get("hasta", sin_fin) + .001, 3), d["suma"]) for d in r]
    nuevo = (c["suyo"], sin_fin if hasta is None else int(hasta) + 1)    # con los extras que haya detrás del último
    cortes = sorted({x for t in [*tramos, nuevo] for x in t[:2]})
    r.clear()
    for a, z in zip(cortes, cortes[1:]):
        s = round(sum(t[2] for t in tramos if t[0] <= a < t[1]) + (suma if nuevo[0] <= a < nuevo[1] else 0), 3)
        if s and r and r[-1]["suma"] == s and round(r[-1].get("hasta", sin_fin) + .001, 3) == a:
            r.pop()
            a = ultimo
        if s:
            r.append({"desde": a} | ({"hasta": round(z - .001, 3)} if z < sin_fin else {}) | {"suma": s})
            ultimo = a


def aplicar(cambios):
    """[(título de la serie, orden)] → series.json, y pide los repuestos. Devuelve lo que se ha hecho, para el aviso."""
    hecho = []
    with open(os.path.join(BASE, ".manga.lock"), "w") as candado:
        fcntl.flock(candado, fcntl.LOCK_EX)
        est = b.leer_estado()
        tocadas = []
        for titulo, (que, c, *mas) in cambios:
            s = next((s for s in est["series"] if s["titulo"] == titulo), None)
            if not s:
                continue
            if que == "descartar":
                b.apartar(s.setdefault("descartados", {}), c["id"], motivo=mas[0], detalle=mas[1])
                if mas[0] == "repetido" and c["n"] != int(c["n"]):       # un extra repetido lo será también en las demás fuentes
                    s["descartar"] = sorted({*s.get("descartar", []), c["n"]})
                hecho.append((titulo, f"{c['n']:g}: {mas[1]} [{c['id']}]"))
            elif que == "desfase":
                desfase(s, c, mas[0], *mas[2:])
                with contextlib.closing(h.abrir()) as db, db:            # lo que se sabía de los cruces ya no vale
                    db.execute("DELETE FROM frontera")
                hecho.append((titulo, mas[1]))
            if s not in tocadas:
                tocadas.append(s)
        b.guardar_estado(est)
        encolados = {x["chapter"]["id"] for x in b.cola()}
        if sum(b.sincronizar_serie(s, encolados, refrescar=False) for s in tocadas):
            b.arrancar_descargas()
        b.unificar_series(est)
    return hecho


def sustituir(titulos):
    """Ya revisados los nuevos, se quitan los capítulos a los que sustituyen (los latinos, cuando llega el de España)."""
    with open(os.path.join(BASE, ".manga.lock"), "w") as candado:
        fcntl.flock(candado, fcntl.LOCK_EX)
        est, encolados = b.leer_estado(), {x["chapter"]["id"] for x in b.cola()}
        for s in est["series"]:
            if s["titulo"] in titulos and any(c.get("_sustituido") for c, _ in b.plan_serie(s, False)[1]):
                b.sincronizar_serie(s, encolados, refrescar=False)


# ---------------------------------------------------------------- lo que no es del cómic

CON_SOBRAS = {x for x in re.split(r"[\s,]+", os.environ.get("FUENTES_CON_SOBRAS", "")) if x}       # números de fuente


def quitar_sobras(ruta):
    """Hay fuentes de webcómics que meten en cada capítulo todas las imágenes de su web: detrás de las tiras van las portadas de
    otros cómics y las fotos de perfil de quienes comentan. Se queda lo que hay hasta la última de las tiras seguidas."""
    ruta = os.path.join(BIBLIO, ruta)
    try:
        with zipfile.ZipFile(ruta) as z:
            nombres, fin = h.paginas(z), 0
            for i, n in enumerate(nombres):
                ancho, alto = Image.open(io.BytesIO(z.read(n))).size
                if alto > 2.2 * ancho:
                    fin = i + 1
                elif i:
                    break
    except (OSError, zipfile.BadZipFile):                                # está roto: ya lo dirá la revisión
        return 0
    if 3 <= fin < len(nombres):                                          # con menos, no es un cómic en tiras
        b.reescribir_cbz(ruta, quitar=set(nombres[fin:]))
        print(time.strftime("%F %T"), ruta[len(BIBLIO) + 1:], f"quitadas {len(nombres) - fin} imágenes que no son del cómic", sep=" | ", flush=True)
        return len(nombres) - fin
    return 0


def quitar_doble(ruta):
    """Hay fuentes que meten el capítulo entero dos veces seguidas en el mismo archivo. Se queda la primera."""
    ruta = os.path.join(BIBLIO, ruta)
    try:
        with zipfile.ZipFile(ruta) as z:
            nombres = h.paginas(z)
            firma = [(z.getinfo(n).CRC, z.getinfo(n).file_size) for n in nombres]
    except (OSError, zipfile.BadZipFile):
        return 0
    una = next((p for p in range(3, len(firma) // 2 + 1) if len(firma) % p == 0 and firma == firma[:p] * (len(firma) // p)), 0)
    if len(set(firma[:una])) <= una // 2:                               # la misma imagen una y otra vez no es un capítulo doble
        return 0
    b.reescribir_cbz(ruta, quitar=set(nombres[una:]))
    print(time.strftime("%F %T"), ruta[len(BIBLIO) + 1:], f"estaba {len(firma) // una} veces seguidas: quitadas {len(firma) - una} páginas", sep=" | ", flush=True)
    return len(firma) - una
# ---------------------------------------------------------------- órdenes

def nuevos(limite=240):
    """Revisa lo que falte, por series. A los [limite] segundos aplica lo que lleve y deja el resto para la siguiente pasada."""
    with open(os.path.join(BASE, ".revision.lock"), "w") as candado:
        try:
            fcntl.flock(candado, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        t0 = time.time()
        h.actualizar(procesos=2)
        db = h.abrir()
        faltan = {r for r, in db.execute("SELECT ruta FROM capitulo WHERE revisado IS NULL")}
        if not faltan:
            db.close()
            return
        con_sobras = tuple(b.carpeta_de(f) + os.sep for f in b.fuentes() if f["id"] in CON_SOBRAS) if CON_SOBRAS else ()
        if sum(quitar_doble(r) for r in faltan) + sum(quitar_sobras(r) for r in faltan if r.startswith(con_sobras)):
            h.actualizar(procesos=2)
        cambios, vistos, series, de_series = [], [], set(), set()
        for s in b.leer_estado()["series"]:
            if time.time() - t0 > limite:
                break
            carpetas = {b.normalizar(b.nombre_valido(m["titulo"])) for m in s["espana"] + s["latam"]}
            if not any(b.normalizar(os.path.basename(os.path.dirname(r))) in carpetas for r in faltan):
                continue
            serie = Serie(s, db).cargar()
            series.add(s["titulo"])
            de_series |= {x.ruta for x in serie.disco}
            for x in [x for x in serie.disco if x.ruta in faltan]:
                if time.time() - t0 > limite:
                    break
                if not any(x is y for y in serie.disco):                 # lo acaba de descartar otro
                    continue
                ordenes, lengua = revisa(serie, x)
                cambios += [(s["titulo"], o) for o in ordenes]
                db.execute("UPDATE capitulo SET idioma=? WHERE ruta=?", (lengua, x.ruta))
                db.commit()
                faltan.discard(x.ruta)
                vistos.append(x.ruta)
                for o in ordenes:
                    print(time.strftime("%F %T"), s["titulo"], f"{o[1]['n']:g} {serie.fuente(o[1])}", *o[2:], sep=" | ", flush=True)
                if any(o[0] == "desfase" for o in ordenes):              # cambian los números de los siguientes
                    break
                serie.disco = [y for y in serie.disco if not any(o[0] == "descartar" and o[1] is y.c for o in ordenes)]
        revisados = len(vistos)
        if time.time() - t0 <= limite:                                  # lo que no es de ninguna serie no se puede juzgar
            vistos += faltan - de_series
        hecho = aplicar(cambios) if cambios else []
        # Se dan por revisados cuando ya está aplicado: si se corta antes, se repasan (el texto, no: el idioma ya se sabe)
        db.executemany("UPDATE capitulo SET revisado=? WHERE ruta=?", [(time.time(), r) for r in vistos])
        db.commit()
        db.close()
        if series:
            sustituir(series)
    por = collections.defaultdict(list)
    for t, x in hecho:
        por[t].append(x)
    for t, l in por.items():
        b.avisar(f"{t}: " + "; ".join(l[:6]) + (f"… y {len(l) - 6} más" if len(l) > 6 else ""))
    b.enviar_avisos("🔎 Capítulos con problemas, ya pedidos a otra fuente si la hay")
    if revisados:
        print(time.strftime("%F %T"), f"revisados {revisados}, con problemas {len(cambios)}, {time.time() - t0:.0f} s", flush=True)
        if not cambios and not b.sin_revisar():
            subprocess.run([sys.executable, os.path.join(APP, "kavita-escanear.py")], capture_output=True, timeout=900)


def revisa(serie, x, leer_texto=True):
    """Todas las comprobaciones de un capítulo: (órdenes, idioma)."""
    if x.c["id"] in serie.s.get("aceptados", []):
        return [], x.idioma
    lengua = x.idioma
    ordenes = serie.incompleto(x)
    if not ordenes and leer_texto and not lengua:
        lengua, ordenes = serie.sin_traducir(x)
    if not ordenes:
        ordenes = serie.en_tiras(x)
    if not ordenes:
        ordenes = serie.repetido(x)
    if not ordenes:
        ordenes = serie.otra_numeracion(x)
    return ordenes, lengua


def informe(cual=None):
    """Todo lo que hay, sin tocar nada y sin leer el texto, que es lo que más tarda."""
    h.actualizar()
    db = h.abrir()
    for s in b.leer_estado()["series"]:
        if cual and b.normalizar(cual) not in b.normalizar(s["titulo"]):
            continue
        serie = Serie(s, db).cargar()
        print(f"## {s['titulo']} ({len(serie.disco)})", flush=True)
        for x in serie.disco:
            for o in revisa(serie, x, leer_texto=False)[0]:
                print(f"   {x.n:g} [{serie.fuente(x.c)}] → {o[0]} {o[1]['n']:g} [{serie.fuente(o[1])}]:", *o[2:], flush=True)


_conocidos = {}


def conocidos(s):
    if s["titulo"] not in _conocidos:
        _conocidos[s["titulo"]] = b.titulos_de(s)
    return _conocidos[s["titulo"]]


def en_espana(s, fuentes, db):
    """Las fichas de esa serie que hay en las fuentes de España que aún no tiene: [(entrada, capítulos, coinciden, mirados)].
    Se buscan por sus títulos (los que tiene en sus fuentes y los que le conocen los catálogos: en España suelen usar el inglés) y se
    comprueba con unos capítulos que sean la misma obra y numeren igual."""
    titulos = [s["titulo"], *(m["titulo"] for m in s["espana"] + s["latam"])]
    otros = conocidos(s)
    if {b.normalizar(t) for t in otros} & {b.normalizar(t) for t in titulos}:        # si no, sería otra obra
        titulos = [s["titulo"], *otros[:2], *sorted(titulos, key=len, reverse=True), *otros[2:]]
    titulos = list({b.normalizar(t): t for t in reversed(titulos)}.values())[::-1]
    tiene, res = {m["fuente"] for m in s["espana"]}, []
    for f in fuentes:
        if f["name"] + " ES" in tiene:
            continue
        cand = {m["id"]: m for _, m, _ in b.buscar_en(f, *titulos[:4]) if max(b.parecido(m["title"], x) for x in titulos) >= .92}
        for m in cand.values():
            caps = b.capitulos(m["id"])
            if m["id"] in b.ids_de(s) or not caps:
                continue
            serie = Serie(s | {"espana": s["espana"] + [b.entrada(f, m)]}, db).cargar()
            pares = [(c, y) for y in serie.disco for c in serie.caps if c["manga"] == m["id"] and c["n"] == y.n and y.c["manga"] != m["id"]]
            pares = [pares[round(i * (len(pares) - 1) / 3)] for i in range(4)] if len(pares) > 4 else pares
            r = [serie.parte(w, y) >= MISMO for c, y in pares if (w := huellas_web(c))]
            if r or b.normalizar(m["title"]) in {b.normalizar(t) for t in titulos}:       # sin nada que comparar, solo si se llama igual
                res.append((b.entrada(f, m), len(caps), sum(r), len(r)))
    return res


def responde(f):
    """Una fuente caída no encuentra nada, y no es lo mismo que no tenerlo."""
    try:
        b.gql("mutation($s:LongString!){fetchSourceManga(input:{source:$s,type:POPULAR,page:1}){hasNextPage}}", {"s": f["id"]}, timeout=60)
        return True
    except Exception as e:
        print(f"{time.strftime('%F %T')} {f['name']} no responde ({str(e)[-60:]}); se buscará en ella otro día", flush=True)
        return False


def espana(cual=None, cuantas=None):
    """Las series pueden salir más tarde en una fuente de España. Si es la misma obra y numera igual que lo que ya hay, se
    añade delante y manga-add.py va sustituyendo los capítulos; si no, solo se avisa, una vez. Cada fuente lleva su
    cuenta: se buscan primero las series que más tiempo hace que no se buscan en ella."""
    if not b.ESPANA:
        print("No hay fuentes de España: pon sus números en FUENTES_ESPANA (los enseña «manga-add --fuentes»)", flush=True)
        return
    est = b.leer_estado()
    hechas = est.get("buscadas_espana", {})
    db, encontradas = h.abrir(), []
    for f in b.fuentes():
        if f["id"] not in b.ESPANA or not responde(f):
            continue
        cuando = hechas.setdefault(f["id"], {})
        series = [s for s in est["series"] if (not cual or b.normalizar(cual) in b.normalizar(s["titulo"])) and not s.get("fija")
                  and f["name"] + " ES" not in {m["fuente"] for m in s["espana"]}]
        for s in sorted(series, key=lambda s: cuando.get(s["titulo"], 0))[:cuantas]:
            cuando[s["titulo"]] = int(time.time())
            for m, n, coinciden, mirados in en_espana(s, [f], db):
                print(f"{time.strftime('%F %T')} {s['titulo']}: {m['fuente']} «{m['titulo']}», {n} capítulos; coinciden {coinciden} de {mirados}", flush=True)
                encontradas.append((s["titulo"], m, n, mirados and coinciden >= .75 * mirados, mirados))
    with open(os.path.join(BASE, ".manga.lock"), "w") as candado:
        fcntl.flock(candado, fcntl.LOCK_EX)
        est = b.leer_estado()
        hay = {s["titulo"] for s in est["series"]}
        est["buscadas_espana"] = {f: {t: x for t, x in d.items() if t in hay} for f, d in hechas.items()}
        avisadas = est.setdefault("avisadas_espana", [])
        for titulo, m, n, bien, mirados in encontradas:
            s = next((s for s in est["series"] if s["titulo"] == titulo), None)
            if s and bien and m["id"] not in b.ids_de(s):
                s["espana"].append(m)
                b.avisar(f"🇪🇸 {titulo}: ya está en español de España en {m['fuente']} ({n} capítulos); se irán sustituyendo")
            elif s and not bien and m["id"] not in avisadas:
                avisadas.append(m["id"])
                b.avisar(f"🇪🇸 {titulo}: hay {n} capítulos en español de España en {m['fuente']}, pero "
                         + ("no numera igual y no se ha añadido" if mirados else "no se ha podido comprobar que numere igual"))
        b.guardar_estado(est)
    b.enviar_avisos()


def aceptar(ident):
    with open(os.path.join(BASE, ".manga.lock"), "w") as candado:
        fcntl.flock(candado, fcntl.LOCK_EX)
        est = b.leer_estado()
        for s in est["series"]:
            if s.get("descartados", {}).pop(ident, None):
                s.setdefault("aceptados", []).append(int(ident))
                # Si era un extra repetido, su número se descartó en todas las fuentes
                suyo = [c["n"] for c in Serie(s, None).caps if str(c["id"]) == ident]
                s["descartar"] = [n for n in s.get("descartar", []) if n not in suyo]
                b.guardar_estado(est)
                print("Aceptado; se bajará en la próxima sincronización de", s["titulo"])
                return
    print("No está apartado")


def main():
    a = sys.argv[1:]
    if "--nuevos" in a:
        nuevos()
    elif "--informe" in a:
        informe(" ".join(a[a.index("--informe") + 1:]) or None)
    elif "--espana" in a:
        resto = a[a.index("--espana") + 1:]
        cuantas = int(resto[0]) if len(resto) == 1 and resto[0].isdigit() else None
        espana(" ".join(resto) if resto and cuantas is None else None, cuantas)
    elif "--aceptar" in a and a[-1].isdigit():
        aceptar(a[-1])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
