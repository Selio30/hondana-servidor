#!/usr/bin/env python3
"""Novelas ligeras con prioridad de español de España.

Busca la novela en las fuentes en español de lightnovel-crawler, detecta si cada traducción es de
España o de Latinoamérica leyendo el texto (vosotros/habéis/os… frente a ustedes) y monta, para cada
número de capítulo, la versión de España si existe y si no la latinoamericana. El resultado son EPUB de
50 capítulos en biblioteca/novelas/<título>/, que Kavita muestra como una sola serie.

Uso:
  manga-novela "título"            busca, elige fuentes y descarga
  manga-novela https://…           añade una novela por su URL (fuentes sin buscador)
  manga-novela "título" --simular  solo enseña qué haría
  manga-novela --sincronizar       capítulos nuevos y mejoras a España (tareas.py)
  manga-novela --lista
  manga-novela --quitar "título" [--confirmar]
"""
import argparse, fcntl, glob, hashlib, html, html.parser, importlib.util, json, os, re, shutil, subprocess, sys, time, uuid, zipfile

APP = os.path.dirname(os.path.realpath(__file__))
BASE = os.environ.get("BUSCADOR_DATOS", "/datos")
CASA = os.path.join(BASE, "novelas")                            # lightnovel-crawler guarda su caché en su carpeta personal
DATOS = os.path.join(CASA, ".lncrawl")
SALIDA = os.path.join(os.environ.get("BIBLIOTECA", "/biblioteca"), "novelas")
ESTADO = os.path.join(BASE, "novelas.json")
FUENTES_BUSQUEDA = [x for x in re.split(r"[\s,]+", os.environ.get("NOVELAS_FUENTES", "")) if x]   # nombres de lightnovel-crawler
POR_EPUB = 50

_s = importlib.util.spec_from_file_location("b", os.path.join(APP, "manga-add.py"))
b = importlib.util.module_from_spec(_s)
_s.loader.exec_module(b)          # normalizar, parecido, avisar, enviar_avisos


# ---------------------------------------------------------------- lightnovel-crawler

def lncrawl(*args, timeout=3600):
    if not shutil.which("lncrawl"):
        print("Esta imagen no lleva lightnovel-crawler: pon NOVELAS=si en .env y ejecuta «docker compose build».")
        sys.exit(1)
    os.makedirs(DATOS, exist_ok=True)
    r = subprocess.run(["lncrawl", *args], capture_output=True, text=True, timeout=timeout, env={**os.environ, "HOME": CASA})
    return r.stdout + r.stderr


def buscar(titulo):
    """[(título, url)] encontrados en las fuentes con buscador."""
    res = []
    for fuente in FUENTES_BUSQUEDA:
        try:
            out = lncrawl("search", titulo, "-s", fuente, "-t", "90", "-l", "10", timeout=300)
        except subprocess.TimeoutExpired:
            continue
        actual = None
        for linea in out.splitlines():
            m = re.match(r"\s*📖\s+(.*?)\s+\(\d+ results?\)", linea)
            if m:
                actual = m.group(1).strip()
                continue
            m = re.match(r"\s*➡\s+(https?://\S+)", linea)
            if m and actual:
                res.append((actual, m.group(1)))
    return res


def descargar(url, todo=True):
    """Descarga (o actualiza) la novela en la caché y devuelve (meta, {serial: capítulo})."""
    args = ["crawl", url, "--noin", "-f", "json"] + (["--all", "--resume"] if todo else ["--first", "8"])
    lncrawl(*args)
    return leer_cache(url)


def leer_cache(url):
    mejor = None
    for zp in glob.glob(os.path.join(DATOS, "novels", "*", "artifacts", "*.json.zip")):
        try:
            with zipfile.ZipFile(zp) as z:
                meta = json.loads(z.read("meta.json"))
                if meta.get("url", "").rstrip("/") != url.rstrip("/"):
                    continue
                caps = {}
                for n in z.namelist():
                    if re.match(r"\d+/\d+\.json$", n):
                        c = json.loads(z.read(n))
                        if c.get("is_available") and c.get("content"):
                            caps[c["serial"]] = c
                if mejor is None or len(caps) > len(mejor[1]):
                    mejor = (meta, caps, zp)
        except Exception:
            continue
    if not mejor:
        return None, {}
    return mejor[0], mejor[1]


def lista_capitulos(meta):
    return [c for v in meta.get("volumes", []) for c in v.get("chapters", [])]


# ---------------------------------------------------------------- texto y variante

class _Texto(html.parser.HTMLParser):
    BLOQUES = {"p", "br", "div", "h1", "h2", "h3", "h4", "li", "blockquote", "hr", "tr"}

    def __init__(self):
        super().__init__()
        self.partes, self.actual = [], []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOQUES:
            self.cortar()

    def handle_endtag(self, tag):
        if tag in self.BLOQUES:
            self.cortar()

    def handle_data(self, data):
        self.actual.append(data)

    def cortar(self):
        t = re.sub(r"\s+", " ", "".join(self.actual)).strip()
        if t:
            self.partes.append(t)
        self.actual = []


def parrafos(contenido):
    p = _Texto()
    p.feed(contenido or "")
    p.cortar()
    return p.partes


ESPANA_RE = re.compile(r"\b(vosotros|vosotras|vuestro|vuestra|vuestros|vuestras|os|habéis|sois|estáis|tenéis|podéis|queréis|sabéis|"
                       r"vais|hacéis|decís|venís|\w+áis|\w+éis|\w+ríais)\b", re.I)
LATAM_RE = re.compile(r"\b(ustedes)\b", re.I)


def variante(caps):
    """'España', 'Latinoamérica' o '?' según los rasgos de los primeros capítulos."""
    texto = " ".join(" ".join(parrafos(c["content"])) for _, c in sorted(caps.items())[:8])
    es, la = len(ESPANA_RE.findall(texto)), len(LATAM_RE.findall(texto))
    if es >= 3 and es > la * 2:
        return "España", es, la
    if la >= 2 and la > es:
        return "Latinoamérica", es, la
    return "?", es, la


def numeros(caps):
    """({posición en la web: número}, las que no tienen uno propio) de los capítulos de una fuente. Si cada tomo vuelve a empezar por el
    1, se sigue contando: tras el 12 del primero, el 1 del segundo es el 13. Los que no llevan número, como un prólogo, o repiten el
    de antes, como la segunda parte de un capítulo, van justo detrás del anterior."""
    dice = {k: re.search(r"(?:cap[ií]tulo|cap\.?|chapter|ch\.?)\s*(\d+(?:[.,]\d+)?)", c.get("title", ""), re.I) for k, c in caps.items()}
    if 2 * sum(m is not None for m in dice.values()) < len(caps):       # casi ninguno lo dice: vale el orden de la web
        return {k: float(c["serial"]) for k, c in caps.items()}, set()
    res, sueltos, base, ultimo, antes = {}, set(), 0, 0, None
    for k, m in sorted(dice.items()):
        n = float(m[1].replace(",", ".")) if m else None
        if m and n <= 2 and n != antes and base + n <= ultimo:
            base = int(ultimo)                                          # empieza otro tomo
        antes = n if m else antes
        if m and base + n not in res.values():
            res[k] = base + n
        else:
            res[k] = round(ultimo + .01, 2)
            sueltos.add(k)
        ultimo = max(ultimo, res[k])
    return res, sueltos


# ---------------------------------------------------------------- EPUB

def nombre_seguro(t):
    return re.sub(r'[\\/:*?"<>|]+', " ", t).strip()[:120] or "Novela"


def escribir_epub(ruta, titulo, autor, sinopsis, portada, indice, capitulos, desde, hasta):
    uid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{titulo}-{desde}"))
    tmp = ruta + ".tmp"
    with zipfile.ZipFile(tmp, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        items, spine, nav, tapa = [], [], [], ""
        if portada and os.path.exists(portada):
            z.write(portada, "OEBPS/cover.jpg")
            items.append('<item id="cover" href="cover.jpg" media-type="image/jpeg" properties="cover-image"/>')
            tapa = '<meta name="cover" content="cover"/>\n'
        for i, (num, cap, fuente) in enumerate(capitulos, 1):
            cuerpo = "".join(f"<p>{html.escape(p)}</p>" for p in parrafos(cap["content"]))
            tit = html.escape(cap.get("title") or f"Capítulo {num:g}")
            z.writestr(f"OEBPS/c{i:04}.xhtml", '<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" '
                       f'xml:lang="es"><head><title>{tit}</title></head><body><h2>{tit}</h2>{cuerpo}</body></html>')
            items.append(f'<item id="c{i:04}" href="c{i:04}.xhtml" media-type="application/xhtml+xml"/>')
            spine.append(f'<itemref idref="c{i:04}"/>')
            nav.append(f'<li><a href="c{i:04}.xhtml">{tit}</a></li>')
        z.writestr("OEBPS/nav.xhtml", '<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" '
                   'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Índice</title></head><body><nav epub:type="toc"><ol>'
                   + "".join(nav) + "</ol></nav></body></html>")
        items.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
        t = html.escape(titulo)
        z.writestr("OEBPS/content.opf", f'''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid" xml:lang="es">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
<dc:identifier id="uid">urn:uuid:{uid}</dc:identifier>
<dc:title>{t} · Capítulos {desde:g}–{hasta:g}</dc:title>
<dc:creator>{html.escape(autor or "")}</dc:creator>
<dc:language>es</dc:language>
<dc:description>{html.escape(" ".join(parrafos(sinopsis))[:2000])}</dc:description>
<meta property="dcterms:modified">{time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}</meta>
<meta name="calibre:series" content="{t}"/>
<meta name="calibre:series_index" content="{indice}"/>
<meta property="belongs-to-collection" id="serie">{t}</meta>
<meta refines="#serie" property="collection-type">series</meta>
<meta refines="#serie" property="group-position">{indice}</meta>
{tapa}</metadata>
<manifest>{"".join(items)}</manifest>
<spine>{"".join(spine)}</spine>
</package>''')
    os.replace(tmp, ruta)


# ---------------------------------------------------------------- estado

def leer_estado():
    if os.path.exists(ESTADO):
        with open(ESTADO) as f:
            return json.load(f)
    return {"novelas": []}


def guardar_estado(est):
    tmp = ESTADO + ".tmp"
    with open(tmp, "w") as f:
        json.dump(est, f, ensure_ascii=False, indent=1)
    os.replace(tmp, ESTADO)


ORDEN_VARIANTE = {"España": 0, "?": 1, "Latinoamérica": 2}


def construir(novela, avisos=False):
    """Descarga lo nuevo de cada fuente y regenera los EPUB cuyo contenido haya cambiado."""
    fuentes = sorted(novela["fuentes"], key=lambda f: ORDEN_VARIANTE[f["variante"]])
    datos = []
    for f in fuentes:
        meta, caps = descargar(f["url"])
        if meta:
            datos.append((f, meta, caps))
    if not datos:
        print(f"{novela['titulo']}: ninguna fuente responde")
        return 0
    elegido = {}            # número -> (capítulo, fuente)
    for f, meta, caps in datos:
        suyos, sueltos = numeros(caps)
        for k, c in sorted(caps.items()):
            n = suyos[k]
            # De las demás fuentes, lo que no lleva número solo vale junto a un capítulo suyo: si no, sería un trozo de otro que ya está
            if n not in elegido and (f is datos[0][0] or k not in sueltos or int(n) in elegido and elegido[int(n)][1] is f):
                elegido[n] = (c, f)
    nums = sorted(elegido)
    meta0 = datos[0][1]
    carpeta = os.path.join(SALIDA, nombre_seguro(novela["titulo"]))
    os.makedirs(carpeta, exist_ok=True)
    portada = os.path.join(DATOS, meta0.get("cover_file", "").replace("novels/", "novels/", 1)) if meta0.get("cover_file") else None
    huellas = novela.setdefault("huellas", {})
    cambiados = 0
    validos = set()
    for i in range(0, len(nums), POR_EPUB):
        bloque = nums[i:i + POR_EPUB]
        indice, desde = i // POR_EPUB + 1, float(int(bloque[0]) or 1)      # el prólogo no lleva número
        nombre = f"{nombre_seguro(novela['titulo'])} - Capítulos {int(desde):04d}-{int(bloque[-1]):04d}.epub"
        ruta = os.path.join(carpeta, nombre)
        validos.add(ruta)
        huella = hashlib.sha1(json.dumps([(n, elegido[n][0]["id"]) for n in bloque]).encode()).hexdigest()
        if huellas.get(nombre) == huella and os.path.exists(ruta):
            continue
        escribir_epub(ruta, novela["titulo"], meta0.get("authors"), meta0.get("synopsis", ""), portada, indice,
                      [(n, elegido[n][0], elegido[n][1]) for n in bloque], desde, bloque[-1])
        huellas[nombre] = huella
        cambiados += 1
    for viejo in glob.glob(os.path.join(carpeta, "*.epub")):
        if viejo not in validos:
            os.remove(viejo)
            huellas.pop(os.path.basename(viejo), None)
    previo = novela.get("capitulos", 0)
    novela["capitulos"] = len(nums)
    novela["de_espana"] = sum(1 for n in nums if elegido[n][1]["variante"] == "España")
    resumen = f"{novela['titulo']}: {len(nums)} capítulos ({novela['de_espana']} de España) · {cambiados} EPUB actualizados"
    print(resumen, flush=True)
    if avisos and len(nums) > previo:
        b.avisar(f"📖 {novela['titulo']}: {len(nums) - previo} capítulos nuevos")
    return cambiados


def anadir(est, entrada, simular=False):
    if re.match(r"https?://", entrada):
        candidatos = [(None, entrada)]
        titulo_buscado = None
    else:
        titulo_buscado = entrada
        if not FUENTES_BUSQUEDA:
            print("No hay fuentes en las que buscar: pega el enlace de la novela o ponlas en NOVELAS_FUENTES.")
            sys.exit(1)
        print(f"Buscando «{entrada}» en {', '.join(FUENTES_BUSQUEDA)}…", flush=True)
        encontrados = buscar(entrada)
        cand = [(t, u, b.parecido(entrada, t)) for t, u in encontrados]
        cand = [c for c in cand if c[2] >= 0.8]
        if not cand:
            print("No hay coincidencias claras. Lo más parecido:")
            for t, u in encontrados[:8]:
                print(f"  {b.parecido(entrada, t):.2f}  {t}  {u}")
            print("Si la novela está en otra web compatible, añádela con su URL: manga-novela https://…")
            sys.exit(1)
        tope = max(c[2] for c in cand)
        candidatos = [(t, u) for t, u, p in cand if p >= tope - 0.05]
    print("Analizando cada fuente (variante del español)…", flush=True)
    fuentes, titulo, total = [], None, 0
    for t, u in candidatos:
        meta, caps = descargar(u, todo=False)
        if not meta or not caps:
            print(f"  ✗ {u}: no se pudo leer")
            continue
        v, es, la = variante(caps)
        n = len(lista_capitulos(meta)) or meta.get("chapter_count", 0)
        print(f"  • {meta['title']} [{meta.get('domain')}] · {n} capítulos · {v} (España {es} / ustedes {la})")
        fuentes.append({"url": u, "dominio": meta.get("domain"), "titulo": meta["title"], "variante": v, "capitulos": n})
        titulo = titulo or meta["title"]
    if not fuentes:
        print("Ninguna fuente deja leer la novela ahora mismo.")
        sys.exit(1)
    fuentes.sort(key=lambda f: (ORDEN_VARIANTE[f["variante"]], -f["capitulos"]))
    previa = next((x for x in est["novelas"] if {f["url"] for f in x["fuentes"]} & {f["url"] for f in fuentes}
                   or b.normalizar(x["titulo"]) == b.normalizar(titulo)), None)
    print("\nOrden de fuentes: " + " → ".join(f"{f['dominio']} ({f['variante']})" for f in fuentes))
    if simular:
        print("(simulación: no se ha descargado nada más)")
        return
    if previa:
        urls = {f["url"] for f in previa["fuentes"]}
        previa["fuentes"] += [f for f in fuentes if f["url"] not in urls]
        novela = previa
    else:
        novela = {"titulo": titulo, "fuentes": fuentes}
        est["novelas"].append(novela)
    print("Descargando capítulos (puede tardar varios minutos)…", flush=True)
    construir(novela)
    guardar_estado(est)
    print("Lista. Aparecerá en Kavita, biblioteca «Novelas ligeras», en unos 10 minutos.")


def quitar(est, texto, confirmar):
    n = b.normalizar(texto)
    cand = [x for x in est["novelas"] if b.normalizar(x["titulo"]) == n] or \
           [x for x in est["novelas"] if n and n in b.normalizar(x["titulo"])]
    if len(cand) != 1:
        print("No encuentro esa novela." if not cand else "Hay varias; escribe el título exacto:")
        for x in cand:
            print("  ", x["titulo"])
        sys.exit(1)
    nov = cand[0]
    if confirmar and b.normalizar(nov["titulo"]) != n:                  # si ya se ha quitado, la que lo contiene es otra
        print(f"Para borrarla hay que escribir su título exacto: «{nov['titulo']}».")
        sys.exit(1)
    carpeta = os.path.join(SALIDA, nombre_seguro(nov["titulo"]))
    print(f"Novela: {nov['titulo']} · {nov.get('capitulos', 0)} capítulos · {len(glob.glob(carpeta + '/*.epub'))} EPUB")
    if not confirmar:
        print(f"\n(No se ha borrado nada. Para borrarla de verdad: manga-novela --quitar \"{nov['titulo']}\" --confirmar)")
        return
    shutil.rmtree(carpeta, ignore_errors=True)
    est["novelas"] = [x for x in est["novelas"] if x is not nov]
    guardar_estado(est)
    print(f"Quitada «{nov['titulo']}». Desaparecerá de Kavita en unos 10 minutos.")


def main():
    ap = argparse.ArgumentParser(description="Novelas ligeras con prioridad de español de España")
    ap.add_argument("entrada", nargs="*", help="título o URL de la novela")
    ap.add_argument("--simular", action="store_true")
    ap.add_argument("--sincronizar", action="store_true")
    ap.add_argument("--lista", action="store_true")
    ap.add_argument("--quitar", metavar="TÍTULO")
    ap.add_argument("--confirmar", action="store_true")
    ap.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.lista:                      # solo lectura: no espera al candado
        lista = [(x["titulo"], " → ".join(f"{f['dominio']} ({f['variante']})" for f in x["fuentes"]) + f" · {x.get('capitulos', 0)} capítulos")
                 for x in leer_estado()["novelas"]]
        print(json.dumps(lista, ensure_ascii=False) if a.json else "\n".join(f"{t}: {f}" for t, f in lista))
        return
    lock = open(os.path.join(BASE, ".novelas.lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    est = leer_estado()
    if a.quitar:
        return quitar(est, a.quitar, a.confirmar)
    if a.sincronizar:
        print(time.strftime("%F %T"), "sincronizando", len(est["novelas"]), "novelas", flush=True)
        for x in est["novelas"]:
            try:
                construir(x, avisos=True)
            except Exception as e:
                b.avisar(f"❌ Novela {x['titulo']}: error al sincronizar ({e})")
        guardar_estado(est)
        b.enviar_avisos("📖 Novelas")
        return
    entrada = " ".join(a.entrada).strip()
    if not entrada:
        ap.error("falta el título o la URL")
    anadir(est, entrada, a.simular)


if __name__ == "__main__":
    main()
