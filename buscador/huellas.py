#!/usr/bin/env python3
"""Huellas de las páginas de los capítulos: sirven para reconocer un mismo capítulo aunque lo publique otra fuente,
con otro número, en otro idioma o en otro escaneado. Las usa revisar-capitulos.py.

  huellas.py            toma las de los capítulos nuevos o cambiados y olvida los que ya no están
  huellas.py --todas    las toma otra vez
"""
import hashlib, io, os, re, sqlite3, sys, time, zipfile
from multiprocessing import Pool

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")      # con más, solo carga la máquina: las cuentas son pequeñas
import numpy as np
from PIL import Image

BIBLIO = os.path.join(os.environ.get("BIBLIOTECA", "/biblioteca"), "mangas")
BD = os.path.join(os.environ.get("BUSCADOR_DATOS", "/datos"), "revision.db")
LADO, TIRA = 16, 24
IGUAL = 0.91            # parecido desde el que dos páginas son la misma (entre distintas no pasa de 0,89)
EN_TIRA = .66           # y desde el que una página está en una tira (medido: si está, 0,67 a 0,88; si no, 0,59 como mucho)
LISA = 14               # por debajo, la página está casi vacía y no distingue nada
Image.MAX_IMAGE_PIXELS = None


# ---- una página ----

def recorta(a):
    """Sin los márgenes lisos, que cambian de un escaneado a otro."""
    def corte(v):
        n = len(v)
        i, j = 0, n
        while i < n * .25 and v[i]:
            i += 1
        while j > n * .75 and v[j - 1]:
            j -= 1
        return i, j

    def liso(eje):
        m = a.mean(eje)
        return (a.max(eje).astype(int) - a.min(eje) < 40) & ((m > 225) | (m < 30))

    (f0, f1), (c0, c1) = corte(liso(1)), corte(liso(0))
    return a[f0:f1, c0:c1]


def huella(datos):
    """(cuadro de 16×16, alto/ancho, contraste) de una página, o la tira entera si es de las largas."""
    im = Image.open(io.BytesIO(datos))
    w, h = im.size
    if h > 2.2 * w:
        im.draft("L", (120, 120 * h // w))
        return "t", np.asarray(im.convert("L").resize((TIRA, max(8, round(TIRA * h / w))), Image.BILINEAR), np.uint8)
    im.draft("L", (320, 320))
    a = recorta(np.asarray(im.convert("L").resize((160, max(16, round(160 * h / w))), Image.BILINEAR)))
    p = np.asarray(Image.fromarray(a).resize((LADO, LADO), Image.BOX), np.uint8)
    return "p", p, a.shape[0] / a.shape[1], float(p.std())


# ---- un capítulo ----

def paginas(z):
    return sorted(n for n in z.namelist() if not n.lower().endswith((".xml", "/")))


def etiqueta(xml, nombre):
    m = re.search(rf"<{nombre}>(.*?)</{nombre}>", xml, re.S)
    return m.group(1).strip().replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&") if m else ""


def de_archivo(ruta, firma=None):
    """Los datos de un CBZ y las huellas de sus páginas, listos para guardar. Si las imágenes son las de [firma], solo ha
    cambiado la ficha y las huellas no se toman otra vez."""
    st = os.stat(ruta)
    d = {"ruta": os.path.relpath(ruta, BIBLIO), "mt": st.st_mtime, "tam": st.st_size, "serie": "", "numero": -1.0, "web": "", "titulo": "",
         "paginas": 0, "ilegibles": 0, "alto": 0.0, "h": b"", "firma": ""}
    try:
        with zipfile.ZipFile(ruta) as z:
            if "ComicInfo.xml" in z.namelist():
                x = z.read("ComicInfo.xml").decode("utf-8", "replace")
                n = etiqueta(x, "Number")
                d |= {"serie": etiqueta(x, "Series"), "web": etiqueta(x, "Web"), "titulo": etiqueta(x, "Title"),
                      "numero": float(n) if re.fullmatch(r"-?\d+(\.\d+)?", n) else -1.0}
            nombres = paginas(z)
            d["firma"] = hashlib.md5(repr([(n, z.getinfo(n).CRC) for n in nombres]).encode()).hexdigest()
            if firma == d["firma"]:
                return {k: d[k] for k in ("ruta", "mt", "tam", "serie", "web", "titulo", "numero")}
            hs = []
            for n in nombres:
                try:
                    hs.append(huella(z.read(n)))
                except Exception:
                    hs.append(None)
    except Exception:
        return d | {"ilegibles": -1}
    return d | {"paginas": len(nombres), "ilegibles": sum(h is None for h in hs), "alto": alto(hs), "h": empaqueta(hs)}


def alto(hs):
    """Cuánto hay que leer, en páginas normales: una tira larga son varias, y una doble, apaisada, son dos."""
    return float(sum(len(h[1]) / TIRA / 1.42 if h[0] == "t" else 2 if h[2] < 1 else h[2] / 1.42 for h in hs if h))


def empaqueta(hs):
    pag = [(i, h) for i, h in enumerate(hs) if h and h[0] == "p"]
    tiras = [h[1] for h in hs if h and h[0] == "t"]
    f = io.BytesIO()
    np.savez_compressed(f, i=np.array([i for i, _ in pag], np.int16), p=np.array([h[1] for _, h in pag], np.uint8).reshape(-1, LADO, LADO),
                        r=np.array([h[2] for _, h in pag], np.float32), c=np.array([h[3] for _, h in pag], np.float32),
                        t=np.vstack(tiras) if tiras else np.zeros((0, TIRA), np.uint8))
    return f.getvalue()


class Capitulo:
    """Las huellas de un capítulo, listas para comparar."""

    def __init__(self, bd=None, hs=None, **datos):
        self.__dict__ |= datos
        with np.load(io.BytesIO(bd if bd is not None else empaqueta(hs))) as f:
            self.i, p, self.r, self.con, self.t = f["i"], f["p"], f["r"], f["c"], f["t"]
        x = p.reshape(len(p), LADO * LADO).astype(np.float32)
        x -= x.mean(1, keepdims=True) if len(x) else 0
        self.x = x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-6)
        self.util = self.con > LISA
        # Es una tira si la mayor parte lo es: hay capítulos normales con una ilustración muy estrecha, y tiras con portada
        self.tira = len(self.t) / TIRA / 1.42 > self.util.sum()

    def __len__(self):
        return int(self.util.sum())

    def __bool__(self):         # aunque no tenga páginas sueltas: puede ser una tira
        return True


def comunes(a, b, fuera=None):
    """Cuántas páginas de [a] están en [b] y cuántas podían estarlo. [fuera]: las de créditos, que están en todas partes.
    Dos tiras no se comparan: las de un webcómic comparten plantilla y se parecen todas."""
    ua = a.util if fuera is None else a.util & ~fuera
    if a.tira and b.tira:
        return 0, 0
    if a.tira:
        n, _ = comunes(b, a)
        return n, max(1, round(len(a.t) / TIRA / 1.42))
    if not ua.any():
        return 0, 0
    if b.tira:                                             # se busca cada página a lo largo de ella, sin sus márgenes lisos
        t, n = b.t.astype(np.float32), 0
        con_dibujo = np.where(t.std(0) > 25)[0]
        if len(con_dibujo) > TIRA / 2:
            t = t[:, con_dibujo[0]:con_dibujo[-1] + 1]
        ancho = t.shape[1]
        for x, r in zip(a.x[ua], a.r[ua]):
            alto_pag = round(ancho * r)
            if not 12 <= alto_pag <= min(48, len(t)):
                continue
            g = np.asarray(Image.fromarray(((x - x.min()) / (np.ptp(x) + 1e-6) * 255).reshape(LADO, LADO).astype(np.uint8)).resize((ancho, alto_pag), Image.BILINEAR), np.float32).ravel()
            g -= g.mean()
            v = np.lib.stride_tricks.sliding_window_view(t, (alto_pag, ancho))[:, 0].reshape(-1, alto_pag * ancho)
            v = v - v.mean(1, keepdims=True)
            n += bool((v @ g / (np.linalg.norm(v, axis=1) * np.linalg.norm(g) + 1e-6)).max() > EN_TIRA)
        return n, int(ua.sum())
    if not b.util.any():
        return 0, int(ua.sum())
    s = a.x[ua] @ b.x[b.util].T
    s[np.abs(a.r[ua][:, None] - b.r[b.util][None]) > .18] = 0
    return int((s.max(1) > IGUAL).sum()), int(ua.sum())


def parejas(a, b):
    """[(página de a, página de b)] de las que son la misma, sin contar las tiras largas."""
    if not a.util.any() or not b.util.any():
        return []
    s = a.x @ b.x.T
    s[np.abs(a.r[:, None] - b.r[None]) > .18] = 0
    s[~a.util] = 0
    return [(int(a.i[k]), int(b.i[j])) for k, j in enumerate(s.argmax(1)) if s[k, j] > IGUAL]


# ---- la base de datos ----

def abrir():
    db = sqlite3.connect(BD, timeout=60)
    db.execute("PRAGMA journal_mode=WAL")       # así se puede leer mientras otro escribe
    db.execute("""CREATE TABLE IF NOT EXISTS capitulo(ruta TEXT PRIMARY KEY, mt REAL, tam INTEGER, serie TEXT, numero REAL, web TEXT, titulo TEXT,
                  paginas INTEGER, ilegibles INTEGER, alto REAL, h BLOB, idioma TEXT, revisado REAL, firma TEXT)""")
    if "firma" not in {c[1] for c in db.execute("PRAGMA table_info(capitulo)")}:
        db.execute("ALTER TABLE capitulo ADD COLUMN firma TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS por_serie ON capitulo(serie)")
    db.execute("CREATE TABLE IF NOT EXISTS frontera(clave TEXT PRIMARY KEY, resultado TEXT, cuando REAL)")
    return db


def guarda(db, d):
    """Al cambiar las imágenes se olvida lo que se sabía del capítulo; al cambiar solo la ficha, no."""
    if "h" in d:
        db.execute(f"INSERT OR REPLACE INTO capitulo({','.join(d)}) VALUES({','.join('?' * len(d))})", tuple(d.values()))
    else:
        db.execute(f"UPDATE capitulo SET {','.join(k + '=?' for k in d)} WHERE ruta=?", (*d.values(), d["ruta"]))


def _uno(x):
    return de_archivo(*x)


def actualizar(todas=False, procesos=3, avance=False):
    """Pone al día la base con lo que hay en el disco. Devuelve las rutas nuevas o cambiadas."""
    db = abrir()
    tiene = {} if todas else {r: (mt, t) for r, mt, t in db.execute("SELECT ruta, mt, tam FROM capitulo")}
    hay = {}
    for d, _, fs in os.walk(BIBLIO):
        for f in fs:
            if f.endswith(".cbz"):
                try:
                    st = os.stat(os.path.join(d, f))
                    hay[os.path.relpath(os.path.join(d, f), BIBLIO)] = (st.st_mtime, st.st_size)
                except FileNotFoundError:
                    pass
    for (r,) in db.execute("SELECT ruta FROM capitulo").fetchall():
        if r not in hay:
            db.execute("DELETE FROM capitulo WHERE ruta=?", (r,))
    faltan = sorted(r for r, x in hay.items() if tiene.get(r) != x)
    firmas = {} if todas else dict(db.execute("SELECT ruta, firma FROM capitulo"))
    db.commit()
    if faltan:
        t = time.time()
        with Pool(min(procesos, len(faltan)), os.nice, (10,)) as pool:
            for n, d in enumerate(pool.imap_unordered(_uno, [(os.path.join(BIBLIO, r), firmas.get(r)) for r in faltan]), 1):
                guarda(db, d)
                db.commit()
                if avance and n % 50 == 0:
                    print(f"{n}/{len(faltan)} capítulos, {time.time() - t:.0f} s", flush=True)
    db.commit()
    db.close()
    return faltan


if __name__ == "__main__":
    n = actualizar("--todas" in sys.argv, avance=True)
    print(f"Huellas nuevas: {len(n)}")
