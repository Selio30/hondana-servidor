#!/usr/bin/env python3
"""Registro de lectura de Hondana: guarda en el homelab lo que se lee en la app, con su historial (solo biblioteca estándar).

La app envía cómo está cada serie que cambia (POST /api/series). Aquí se compara con lo que había y se apunta cada avance. Nada se borra:
si una serie se quita de la app, su registro se queda.

A cada serie se la conoce por el número que le da su servidor. Si Kavita se instala de cero, los reparte otra vez. En cuanto se nota, a las de antes se las
reconoce por el título, y siguen con su historial aunque su número sea ahora el de otra.

  registro.py                    arranca el servicio
  registro.py --crear-clave F    crea en F la clave con la que entran la app y el navegador

Variables: REGISTRO_DATOS (carpeta de la base de datos), REGISTRO_CLAVE (archivo con la clave), REGISTRO_PUERTO, REGISTRO_PROXY (IP del
proxy inverso: solo se cree de qué dirección dice que viene cada petición si llega de él), REGISTRO_PORTADAS (carpetas con las
portadas, separadas por «:»; la primera suele ser «covers», de Kavita).
"""
import calendar, csv, hashlib, hmac, html, http.cookies, io, json, os, re, secrets, sqlite3, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NOMBRE = "hondana-registro"
MAX_CUERPO = 16 << 20
SESION = 30 * 86400
MAX_FALLOS, VENTANA, BLOQUEO = 5, 600, 3600
ESTADOS = {"READING": "Leyendo", "PLAN_TO_READ": "Por leer", "COMPLETED": "Completada", "ON_HOLD": "En pausa", "DROPPED": "Abandonada"}
WEBS = {"mal": ("MyAnimeList", "https://myanimelist.net/manga/{}"), "anilist": ("AniList", "https://anilist.co/manga/{}"),
        "mangaupdates": ("MangaUpdates", "https://www.mangaupdates.com/series/{}")}

ESQUEMA = """
CREATE TABLE IF NOT EXISTS serie(
  clave TEXT PRIMARY KEY, titulo TEXT NOT NULL, tipo TEXT NOT NULL, fuente TEXT NOT NULL, publicacion TEXT NOT NULL, adulta INTEGER NOT NULL,
  estado TEXT, nota INTEGER NOT NULL, empezada TEXT, terminada TEXT, total INTEGER NOT NULL, leidos INTEGER NOT NULL, enlaces TEXT NOT NULL,
  cambiada INTEGER NOT NULL, recibida INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS capitulo(
  serie TEXT NOT NULL REFERENCES serie(clave), clave TEXT NOT NULL, titulo TEXT NOT NULL, numero REAL NOT NULL, tomo REAL,
  leido INTEGER NOT NULL, pagina INTEGER NOT NULL, paginas INTEGER, leido_en INTEGER, PRIMARY KEY(serie, clave)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS avance(
  id INTEGER PRIMARY KEY, serie TEXT NOT NULL REFERENCES serie(clave), cuando INTEGER NOT NULL, tipo TEXT NOT NULL, capitulo TEXT, detalle TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reparto(fuente TEXT PRIMARY KEY, cuando INTEGER NOT NULL) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS avance_serie ON avance(serie, cuando);
CREATE INDEX IF NOT EXISTS avance_cuando ON avance(cuando);
"""


class Mal(ValueError):
    """Lo que ha llegado no es lo que envía Hondana."""


def campo(o, nombre, tipos, nulo=False):
    v = o.get(nombre) if isinstance(o, dict) else None
    if v is None and nulo:
        return None
    if isinstance(v, bool) and bool not in tipos or not isinstance(v, tipos):
        raise Mal(nombre)
    return v


def numero(n):
    return f"{n:g}"


def igual(a, b):
    return a["titulo"].strip().casefold() == b["titulo"].strip().casefold()


class Registro:
    def __init__(self, ruta):
        self.cerrojo = threading.Lock()
        self.db = sqlite3.connect(ruta, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(ESQUEMA)
        self.ultimo = self.db.execute("SELECT COALESCE(MAX(recibida), 0) FROM serie").fetchone()[0]

    def consulta(self, sql, *datos):
        with self.cerrojo:
            return self.db.execute(sql, datos).fetchall()

    def actuales(self, clave=None):
        """{serie: el capítulo más avanzado de los leídos, enteros o en parte}. Las que no se han empezado no salen."""
        por_serie = {}
        for c in self.consulta("SELECT serie, clave, numero, tomo FROM capitulo WHERE (leido OR pagina>0) AND (? IS NULL OR serie=?)", clave, clave):
            por_serie.setdefault(c["serie"], []).append(c)
        return {s: max(cc, key=lambda c: c["numero"] if c["numero"] > 0 else c["tomo"] or 0) for s, cc in por_serie.items()}

    def recibir(self, series, ahora=None):
        """Guarda las series y devuelve cuántos avances se han apuntado. O entran todas o ninguna."""
        leidas = [self._leer(s) for s in series]
        with self.cerrojo:
            ahora = self.ultimo = max(ahora or int(time.time() * 1000), self.ultimo + 1)     # siempre después del envío anterior
            self.db.execute("BEGIN IMMEDIATE")
            try:
                # Se mira en todas antes de guardar ninguna: no en cualquiera se nota.
                for fuente in {fila["fuente"] for clave, fila, caps in leidas if self._otro_reparto(clave, fila, caps)}:
                    self.db.execute("INSERT OR REPLACE INTO reparto VALUES(?,?)", (fuente, ahora))
                n = sum(self._guardar(*s, ahora) for s in leidas)
                self.db.execute("COMMIT")
                return n
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    @staticmethod
    def _leer(s):
        """(clave, serie, capítulos) de lo que envía la app."""
        texto, entero = (str,), (int,)
        clave = campo(s, "key", texto)
        caps = [(campo(c, "key", texto), campo(c, "title", texto), campo(c, "number", (int, float)), campo(c, "volume", (int, float), True),
                 int(campo(c, "read", (bool,))), campo(c, "page", entero), campo(c, "pages", entero, True), campo(c, "readAt", entero, True))
                for c in campo(s, "chapters", (list,))]
        fila = dict(titulo=campo(s, "title", texto), tipo=campo(s, "kind", texto), fuente=campo(s, "source", texto), publicacion=campo(s, "publication", texto),
                    adulta=int(campo(s, "adult", (bool,))), estado=campo(s, "status", texto, True), nota=campo(s, "score", entero),
                    empezada=campo(s, "startedOn", texto, True), terminada=campo(s, "finishedOn", texto, True), total=campo(s, "total", entero),
                    leidos=sum(c[4] for c in caps), enlaces=json.dumps(campo(s, "links", (dict,)), sort_keys=True), cambiada=campo(s, "changedAt", entero))
        return clave, fila, caps

    def _guardar(self, clave, fila, caps, ahora):
        esta, cambiada = self._de_clave(clave), fila["cambiada"]
        antes = self._reconocer(esta, clave, fila, caps)
        if any(s and s["cambiada"] > cambiada for s in (esta, antes)):
            return 0        # ha llegado tarde: ya se tiene algo más nuevo
        otra_clave = antes is None or antes["clave"] != clave
        if otra_clave and esta:
            self._mover(clave, None)
        if otra_clave and antes:
            self._mover(antes["clave"], clave)
        if antes and (otra_clave or self._caducada(antes)):
            self._renumerar(clave, caps)
        fila, nombres = fila | {"recibida": ahora}, [*fila, "recibida"]
        self.db.execute(f"INSERT INTO serie(clave,{','.join(nombres)}) VALUES(?{',?' * len(nombres)}) ON CONFLICT(clave) DO UPDATE SET "
                        + ",".join(f"{n}=excluded.{n}" for n in nombres), (clave, *fila.values()))
        previos = {c["clave"]: c for c in self.db.execute("SELECT * FROM capitulo WHERE serie=?", (clave,))}
        avances = self._comparar(antes, fila, previos, caps, cambiada)
        self.db.execute("DELETE FROM capitulo WHERE serie=?", (clave,))
        self.db.executemany("INSERT OR REPLACE INTO capitulo VALUES(?,?,?,?,?,?,?,?,?)", [(clave, *c) for c in caps])
        for cuando, tipo, cap, detalle in avances:
            if tipo == "pagina":    # de un capítulo a medias basta con lo último de cada día
                dia = cuando - cuando % 86_400_000
                self.db.execute("DELETE FROM avance WHERE serie=? AND tipo='pagina' AND capitulo=? AND cuando>=?", (clave, cap, dia))
            self.db.execute("INSERT INTO avance(serie,cuando,tipo,capitulo,detalle) VALUES(?,?,?,?,?)", (clave, cuando, tipo, cap, detalle))
        return len(avances)

    def _de_clave(self, clave):
        return self.db.execute("SELECT * FROM serie WHERE clave=?", (clave,)).fetchone()

    def _capitulos(self, clave):
        return self.db.execute("SELECT * FROM capitulo WHERE serie=?", (clave,)).fetchall()

    def _tocayas(self, clave, fila):
        """Las demás de esa fuente que se llaman igual."""
        return [s for s in self.db.execute("SELECT * FROM serie WHERE fuente=? AND tipo=? AND clave<>?", (fila["fuente"], fila["tipo"], clave)).fetchall() if igual(s, fila)]

    def _leida_a(self, clave, horas):
        """Si se leyó algo de ella a una de esas [horas]. Van al milisegundo: no coinciden en dos series."""
        suyas = self.db.execute("SELECT leido_en FROM capitulo WHERE serie=? UNION SELECT cuando FROM avance WHERE serie=? AND tipo='leido'", (clave, clave))
        return any(h in horas for h, in suyas)

    def _caducada(self, s):
        """Si su número es de antes de que se repartieran otra vez, y ahora puede ser el de otra."""
        r = self.db.execute("SELECT cuando FROM reparto WHERE fuente=?", (s["fuente"],)).fetchone()
        return r is not None and s["recibida"] < r["cuando"]

    def _otro_reparto(self, clave, fila, caps):
        """Si en esta serie se nota que su servidor ha repartido otra vez los números. Un servidor no le da nunca a nadie el que ha sido de otro."""
        esta, horas = self._de_clave(clave), {c[7]: c[0] for c in caps if c[7]}
        if not esta or esta["cambiada"] > fila["cambiada"]:
            return False
        suyos = self._capitulos(clave)
        if igual(esta, fila):
            # Lo que se leyó a una hora tiene ahora la clave de lo que se leyó a otra, y eso también ha llegado, con la suya.
            tenia, hora = {p["leido_en"]: p["clave"] for p in suyos if p["leido_en"]}, {p["clave"]: p["leido_en"] for p in suyos}
            return any(tenia.get(h, k) != k and hora.get(k) in horas for h, k in horas.items())
        # El número era de otra, y ella tenía el suyo. O es la otra, que ahora se llama así: entonces llega todo lo que se había leído de ella.
        tocayas, llegan = [s for s in self._tocayas(clave, fila) if s["cambiada"] <= fila["cambiada"]], {(c[0], c[3], c[2]) for c in caps}
        es_la_otra = suyos and all((p["clave"], p["tomo"], p["numero"]) in llegan for p in suyos) and (self._leida_a(clave, horas) or not any(p["leido_en"] for p in suyos))
        return bool(tocayas and not es_la_otra)

    def _reconocer(self, esta, clave, fila, caps):
        """Cómo estaba la serie que llega, o None si es nueva. [esta]: la que hay con su número."""
        if esta and igual(esta, fila):
            return esta
        tocayas, horas = self._tocayas(clave, fila), {c[7] for c in caps if c[7]}
        ella = [s for s in tocayas if self._leida_a(s["clave"], horas)]
        if not ella:
            if esta and not self._caducada(esta):
                return esta         # le han corregido el título
            ella = [s for s in tocayas if self._caducada(s)]
        biblioteca = lambda c: c.lstrip("~").rpartition("/")[0]
        return max(ella, key=lambda s: (biblioteca(s["clave"]) == biblioteca(clave), s["recibida"], s["clave"]), default=None)

    def _mover(self, clave, otra):
        """Le cambia la clave, con todo lo suyo. Sin [otra], se queda sin número."""
        if not otra:
            otra = "~" + clave
            while self._de_clave(otra):
                otra = "~" + otra
        self.db.execute("PRAGMA defer_foreign_keys=ON")     # hasta el COMMIT
        for tabla, columna in (("serie", "clave"), ("capitulo", "serie"), ("avance", "serie")):
            self.db.execute(f"UPDATE {tabla} SET {columna}=? WHERE {columna}=?", (otra, clave))

    def _renumerar(self, clave, caps):
        """Pone a los capítulos guardados, y a sus apuntes, la clave que tienen ahora. Son los mismos si coinciden tomo y número; y el título, que es lo que
        distingue a los especiales."""
        suyos, nueva = self._capitulos(clave), {}
        for n in (3, 2):
            libres, puestas = {}, set(nueva.values())
            for p in suyos:
                if p["clave"] not in nueva:
                    libres.setdefault((p["tomo"], p["numero"], p["titulo"])[:n], []).append(p["clave"])
            for k, titulo, num, tomo, *_ in caps:
                if k not in puestas and libres.get((tomo, num, titulo)[:n]):
                    nueva[libres[(tomo, num, titulo)[:n]].pop(0)] = k
        ahora = lambda k: nueva.get(k) or "~" + k.lstrip("~")       # la de uno que no llega puede ser ahora la de otro
        self.db.execute("DELETE FROM capitulo WHERE serie=?", (clave,))
        self.db.executemany("INSERT OR REPLACE INTO capitulo VALUES(?,?,?,?,?,?,?,?,?)", [(clave, ahora(p["clave"]), *tuple(p)[2:]) for p in suyos])
        apuntes = self.db.execute("SELECT id, capitulo FROM avance WHERE serie=? AND capitulo IS NOT NULL", (clave,)).fetchall()
        self.db.executemany("UPDATE avance SET capitulo=? WHERE id=?", [(ahora(a["capitulo"]), a["id"]) for a in apuntes])

    @staticmethod
    def _comparar(antes, fila, previos, caps, cuando):
        """[(cuándo, tipo, capítulo, detalle)] de lo que ha cambiado."""
        if antes is None:
            # La primera vez llega todo lo leído hasta entonces: no se sabe cuándo se leyó cada cosa, así que es un solo apunte.
            return [(cuando, "alta", None, f"{fila['leidos']} de {fila['total']} capítulos ya leídos" if fila["leidos"] else "Sin nada leído")]
        r = []
        # Si en el servidor de manga se sustituye un archivo, el capítulo pasa a tener otra clave: es el mismo si coinciden tomo y número.
        previos, claves = dict(previos), {c[0] for c in caps}
        sueltos = {(p["tomo"], p["numero"]): c for c, p in previos.items() if c not in claves}
        ahora = {}
        for clave, titulo, num, tomo, leido, pagina, paginas, leido_en in caps:
            if clave not in previos and (tomo, num) in sueltos:
                previos[clave] = previos.pop(sueltos.pop((tomo, num)))
            ahora[clave] = leido
            p = previos.get(clave)
            if leido and not (p and p["leido"]):
                r.append((leido_en or cuando, "leido", clave, titulo))
            elif not leido and pagina and (p is None or p["leido"] or p["pagina"] != pagina):
                r.append((cuando, "pagina", clave, f"{titulo}: página {pagina}" + (f" de {paginas}" if paginas else "")))
        r += [(cuando, "desmarcado", c, p["titulo"]) for c, p in previos.items() if p["leido"] and not ahora.get(c)]
        if antes["estado"] != fila["estado"]:
            r.append((cuando, "estado", None, ESTADOS.get(fila["estado"], fila["estado"]) if fila["estado"] else "Sin estado"))
        if antes["nota"] != fila["nota"]:
            r.append((cuando, "nota", None, f"{fila['nota']} de 10" if fila["nota"] else "Sin nota"))
        for c in ("empezada", "terminada"):
            if antes[c] != fila[c]:
                r.append((cuando, c, None, fila[c] or "Sin fecha"))
        return sorted(r, key=lambda x: x[0])

    def exportar(self):
        series = [dict(s) | {"enlaces": json.loads(s["enlaces"])} for s in self.consulta("SELECT * FROM serie ORDER BY titulo COLLATE NOCASE")]
        for s in series:
            s["capitulos"] = [{k: c[k] for k in c.keys() if k != "serie"} for c in self.consulta("SELECT * FROM capitulo WHERE serie=? ORDER BY numero", s["clave"])]
            s["avances"] = [{k: a[k] for k in ("cuando", "tipo", "capitulo", "detalle")} for a in self.consulta("SELECT * FROM avance WHERE serie=? ORDER BY cuando, id", s["clave"])]
        return {"nombre": NOMBRE, "version": 1, "series": series}


# ---------------------------------------------------------------- páginas

# Las portadas de lado a lado, y el historial como un diario: día a día, con el calendario del mes. El violeta es el del seguimiento propio.
CSS = """:root{color-scheme:light dark;--f:#f4f3f8;--p:#e4e1f0;--t:#16141f;--s:#5d596d;--a:#5b4fc4;--sa:#fff;--som:rgba(30,24,70,.22);--v0:#e3e0ee;--v1:#a99fe8;--v2:#7568d2;--v3:#40359c;--t1:#14102f;--t2:#fff;--t3:#fff;--mal:#b4383d}
@media(prefers-color-scheme:dark){:root{--f:#0c0b12;--p:#1e1c2a;--t:#f0eef8;--s:#a29eb5;--a:#b3a9ff;--sa:#17123a;--som:rgba(0,0,0,.6);--v0:#1f1d2b;--v1:#5a50a6;--v2:#887cdf;--v3:#c3bbff;--t1:#fff;--t2:#0f0b26;--t3:#0f0b26;--mal:#f08c8f}}
*{box-sizing:border-box}body{margin:0;background:var(--f);color:var(--t);font:15px/1.5 Roboto,system-ui,"Segoe UI",sans-serif}a{color:var(--a);text-decoration:none}h1,h2,h3,p,ul,dl,dd{margin:0;padding:0}ul{list-style:none}h1,h2,h3{line-height:1.2;text-wrap:balance}[hidden]{display:none!important}
:focus-visible{outline:3px solid var(--a);outline-offset:2px}.s{color:var(--s)}.oculto{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.cab{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:22px;padding:11px 18px;background:var(--f)}.marca{display:flex;align-items:center;gap:10px;margin-right:auto;font-size:19px;font-weight:700;color:var(--t)}.marca svg{width:32px;height:32px}.cab nav{display:flex;gap:22px;align-items:center}.cab nav>a,.mas summary{color:var(--t);padding:5px 0;border-bottom:2px solid transparent;cursor:pointer;list-style:none}.mas summary::-webkit-details-marker{display:none}.cab nav>a[aria-current],.cab nav>a:hover{border-color:var(--a)}
.mas{position:relative}.mas div{position:absolute;right:0;top:42px;background:var(--p);border-radius:8px;padding:6px;box-shadow:0 10px 30px var(--som);min-width:180px}.mas div a{display:block;padding:9px 12px;border-radius:5px;color:var(--t)}.mas div a:hover{background:var(--f)}
.busca{display:flex;flex-wrap:wrap;gap:8px 20px;align-items:center;padding:2px 18px 12px}.fichas{display:flex;gap:18px;overflow-x:auto;scrollbar-width:none;margin-right:auto}.fichas a{color:var(--s);white-space:nowrap;padding:6px 0}.fichas a[aria-current]{color:var(--t);font-weight:700}.fichas small{font-size:12px;font-weight:400}
input,select{font:inherit;color:inherit;border:0;border-radius:6px;background:var(--p);padding:8px 12px;max-width:100%}input[type=checkbox]{accent-color:var(--a);width:16px;height:16px;margin:0 7px 0 0;vertical-align:-3px}label{white-space:nowrap}label select{padding:7px 6px}
.port{display:block;position:relative;overflow:hidden;aspect-ratio:5/7;background:#3a3370;color:#e6e1ff}.port img{display:block;width:100%;height:100%;object-fit:cover}.port>b{position:absolute;inset:0;display:grid;place-items:center;font-size:1.5em}.port.sin>b{place-items:start;padding:14px 12px;font-size:19px;line-height:1.2;overflow-wrap:anywhere;overflow:hidden}.p18 img{filter:blur(16px);transform:scale(1.2)}.ver18 .p18 img{filter:none;transform:none}
.muro{display:grid;grid-template-columns:repeat(auto-fill,minmax(max(168px,13vw),1fr));gap:3px;grid-auto-flow:dense}.losa{position:relative;display:block;height:100%;color:#fff}.losa .port{height:100%;width:100%}.g{grid-column:span 2;grid-row:span 2}
.capa{position:absolute;inset:auto 0 0;padding:46px 12px 14px;background:linear-gradient(transparent,rgba(8,6,18,.93));font-size:13.5px;line-height:1.35;opacity:0;transition:opacity .15s}.capa strong{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;font-size:14.5px}.losa:hover .capa,.losa:focus-visible .capa,.g .capa{opacity:1}.capa .q{display:none}.g .capa{padding:100px 20px 24px;font-size:15px}.g .capa .q{display:block}.g .capa strong{font-size:27px;line-height:1.15;margin:3px 0}
.hilo{position:absolute;left:0;right:0;bottom:0;height:5px;background:rgba(8,6,18,.6)}.hilo i{display:block;height:100%;background:#b3a9ff}.punto{position:absolute;top:8px;right:8px;padding:1px 8px;border-radius:5px;background:rgba(8,6,18,.8);font-size:12.5px;font-weight:700;color:#fff}
.dos{display:grid;grid-template-columns:276px minmax(0,1fr);gap:48px;max-width:1080px;margin:auto;padding:22px 18px 60px}.dos aside{position:sticky;top:76px;align-self:start}.mes{display:flex;align-items:center;justify-content:space-between;margin-bottom:12px}.mes h1{font-size:21px}.mes a,.mes span{padding:2px 10px;font-size:20px}.mes span{color:var(--p)}
.cal{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:3px;font-variant-numeric:tabular-nums}.cal>*{aspect-ratio:1;display:grid;place-items:center;border-radius:4px;font-size:12.5px;position:relative;font-style:normal}.cal i{font-size:11.5px;color:var(--s)}.v0{background:var(--v0);color:var(--s)}.v1{background:var(--v1);color:var(--t1)}.v2{background:var(--v2);color:var(--t2)}.v3{background:var(--v3);color:var(--t3)}.cal .fut{color:var(--s);opacity:.6}.cal .hoy{box-shadow:0 0 0 2px var(--f),0 0 0 4px var(--a)}
[data-g]:hover:after,[data-g]:focus-visible:after{content:attr(data-g);position:absolute;z-index:6;bottom:calc(100% + 7px);left:50%;transform:translateX(-50%);background:var(--t);color:var(--f);padding:4px 9px;border-radius:5px;font-size:12.5px;white-space:nowrap}.cal>:nth-child(7n+1)[data-g]:after,.cal>:nth-child(7n+2)[data-g]:after{left:0;transform:none}.cal>:nth-child(7n)[data-g]:after,.cal>:nth-child(7n+6)[data-g]:after{left:auto;right:0;transform:none}
.ley{display:flex;flex-wrap:wrap;gap:4px 12px;margin:11px 0 14px;font-size:12px;color:var(--s)}.ley i{display:inline-block;width:11px;height:11px;border-radius:3px;margin-right:5px;vertical-align:-1px}
.jor{display:grid;grid-template-columns:104px minmax(0,1fr);gap:22px;padding-bottom:36px;scroll-margin-top:84px}.jor h2{font-size:60px;line-height:.9;letter-spacing:-.03em;font-variant-numeric:tabular-nums}.jor h2 small{display:block;font-size:15px;font-weight:400;letter-spacing:0;color:var(--s);margin-top:8px}
.fila{display:grid;grid-template-columns:58px minmax(0,1fr) auto;gap:16px;align-items:center;padding-bottom:14px}.fila h3{font-size:16.5px;overflow-wrap:anywhere}.fila h3 a{color:var(--t)}.fila h3 a:hover{color:var(--a)}.fila p,.fila details{color:var(--s);overflow-wrap:anywhere}time{color:var(--s);font-size:14px;white-space:nowrap}
summary{cursor:pointer}details ul{margin:6px 0 4px;padding-left:18px;list-style:disc;max-height:380px;overflow:auto}
.gran{display:grid;grid-template-columns:minmax(250px,40%) minmax(0,1fr)}.gran>.port{aspect-ratio:auto;height:calc(100vh - 54px);position:sticky;top:54px}.gran>.port.sin>b{font-size:44px;padding:32px 28px}.gran>div{padding:6vh 7% 50px;max-width:800px}.gran h1{font-size:36px;margin:8px 0 26px;overflow-wrap:anywhere}.cifra{font-size:104px;font-weight:700;line-height:.9;letter-spacing:-.03em;font-variant-numeric:tabular-nums}.cifra small{font-size:29px;font-weight:400;color:var(--s);letter-spacing:0;margin-left:10px}
.lin{height:8px;background:var(--p);margin:22px 0 30px}.lin i{display:block;height:100%;background:var(--a)}.datos{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:20px;margin-bottom:36px}.datos dt{color:var(--s);font-size:13px}.datos dd{font-size:16.5px;overflow-wrap:anywhere}.gran h2{font-size:18px;margin:30px 0 8px}.ev{display:flex;justify-content:space-between;gap:16px;padding:11px 0;border-top:1px solid var(--p)}.ev>div{min-width:0;overflow-wrap:anywhere}
.aviso{padding:20px 18px}.entrar{max-width:340px;margin:auto;text-align:center;padding:13vh 20px}.entrar svg{width:86px;height:86px}.entrar form{display:grid;gap:10px;margin-top:22px}.entrar input{text-align:center;padding:13px}button{font:inherit;font-weight:700;padding:13px;border:0;border-radius:6px;background:var(--a);color:var(--sa);cursor:pointer}.mal{color:var(--mal)}
@media(hover:none){.capa{opacity:1}.losa:not(.g *) .capa{padding:34px 9px 12px}}
@media(max-width:700px){.cab{padding:10px 12px;gap:14px}.cab nav{gap:16px}.busca{padding:0 12px 10px}.busca input[type=search]{flex:1 1 100%}.fichas{flex:1 1 100%}.muro{grid-template-columns:repeat(3,minmax(0,1fr))}.capa{font-size:0;padding:34px 8px 11px}.capa strong{font-size:12.5px;line-height:1.25;-webkit-line-clamp:2}.g .capa{padding:70px 14px 18px;font-size:14px}.g .capa strong{font-size:21px;-webkit-line-clamp:3}.port.sin>b{font-size:14px;padding:9px 8px}.sin~.capa{display:none}
.dos{display:block;padding:12px 14px 40px}.dos aside{position:static;margin-bottom:36px}.jor{grid-template-columns:56px minmax(0,1fr);gap:12px}.jor h2{font-size:38px}.jor h2 small{font-size:12px;margin-top:6px}.fila{grid-template-columns:46px minmax(0,1fr);gap:12px}.fila time{display:none}
.gran{display:block}.gran>.port{position:relative;top:0;height:auto;aspect-ratio:1}.gran>.port.sin>b{font-size:30px;padding:20px 16px}.gran>div{padding:20px 16px 44px}.gran h1{font-size:27px;margin:6px 0 18px}.cifra{font-size:74px}.cifra small{font-size:22px}}
@media(prefers-reduced-motion:reduce){.capa{transition:none}}"""

# El icono de la app: tres libros en su balda.
DIBUJO = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="24 24 60 60" aria-hidden="true"><rect x="24" y="24" width="60" height="60" rx="14" fill="#1b2543"/><path d="M34.5 33H41a2 2 0 0 1 2 2v34H32.500V35a2 2 0 0 1 2-2z" fill="#f5efe4"/>'
          '<path d="M32.500 39.500H43v2H32.500zM32.500 61H43v2H32.500z" fill="#3a4d73"/><path d="M47 37h7.500a2 2 0 0 1 2 2v30H45V39a2 2 0 0 1 2-2z" fill="#e5484d"/><path d="M45 56h11.500v7H45z" fill="#faf5ec"/>'
          '<g transform="rotate(-14.500 65.700 69)"><path d="M67.700 35h6.500a2 2 0 0 1 2 2v32H65.700V37a2 2 0 0 1 2-2z" fill="#5fa3c9"/><path d="M65.700 41h10.500v2H65.700zM65.700 60.500h10.500v2H65.700z" fill="#dceef8"/></g>'
          '<rect x="29.500" y="69" width="49" height="4.500" rx="2.250" fill="#dfa96b"/></svg>').replace(".500", ".5").replace(".700", ".7").replace(".250", ".25")
ICONO = "data:image/svg+xml," + urllib.parse.quote(DIBUJO)

# Las portadas de las series +18 salen difuminadas hasta que se pide verlas; se recuerda en el navegador.
GUION_18 = "try{if(localStorage.ver18)document.documentElement.classList.add('ver18')}catch(e){}"
CASILLA_18 = ("""<label><input type="checkbox" id="v18" onchange="document.documentElement.classList.toggle('ver18',this.checked);try{this.checked?localStorage.ver18=1:localStorage.removeItem('ver18')}catch(e){}">Ver portadas +18</label>"""
              "<script>document.getElementById('v18').checked=document.documentElement.classList.contains('ver18')</script>")
GUION_LISTA = """<script>const L=document.querySelector('.muro'),B=document.getElementById('buscar'),O=document.getElementById('orden'),N=document.getElementById('nada'),G=L.querySelector('.g');
function ver(){const q=B.value.trim().toLowerCase(),o=O.value,d=!q&&o=='cambiada';let n=0;[...L.children].sort((a,b)=>d&&(b==G)-(a==G)||(o=='titulo'?a.dataset.titulo.localeCompare(b.dataset.titulo,'es'):b.dataset[o]-a.dataset[o])).forEach(f=>{f.hidden=!f.dataset.titulo.includes(q);
n+=!f.hidden;L.append(f)});G&&G.classList.toggle('g',d);N.hidden=n>0}B.oninput=O.onchange=ver;ver()</script>"""

PESTANAS = {"READING": "Leyendo", "COMPLETED": "Completadas", "ON_HOLD": "En pausa", "DROPPED": "Abandonadas", "PLAN_TO_READ": "Por leer"}
PUBLICACION = {"ONGOING": "En publicación", "COMPLETED": "Terminada", "HIATUS": "En pausa", "CANCELLED": "Cancelada"}
CLASES = {"MANGA": "Manga", "LIGHT_NOVEL": "Novela ligera"}
NOTAS = ["", "Espantosa", "Horrible", "Muy mala", "Mala", "Regular", "Bien", "Buena", "Muy buena", "Excelente", "Obra maestra"]    # las de la app
TIPOS = {"alta": "Registrada", "leido": "Leído", "pagina": "Por la mitad", "desmarcado": "Ya no está leído", "estado": "Estado", "nota": "Nota", "empezada": "Empezada", "terminada": "Terminada"}
MES = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()
SEMANA = "lunes martes miércoles jueves viernes sábado domingo".split()
MESES = "ene feb mar abr may jun jul ago sep oct nov dic".split()
e = html.escape


def fecha(ms, hora=True):
    return time.strftime("%d/%m/%Y %H:%M" if hora else "%d/%m/%Y", time.localtime(ms / 1000))


def dia(ms):
    """«Hoy», «Ayer» o «5 dic 2026»."""
    t = time.localtime(ms / 1000)
    for nombre, cuando in (("Hoy", time.time()), ("Ayer", time.time() - 86400)):
        if time.localtime(cuando)[:3] == t[:3]:
            return nombre
    return f"{t.tm_mday} {MESES[t.tm_mon - 1]} {t.tm_year}"


def dia_iso(texto):
    m = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", texto or "")
    return f"{int(m[3])} {MESES[int(m[2]) - 1]} {m[1]}" if m and 1 <= int(m[2]) <= 12 else e(texto or "") or "—"


def miles(n):
    return f"{n:,}".replace(",", ".")


def base36(n):
    r = ""
    while n:
        n, d = divmod(n, 36)
        r = "0123456789abcdefghijklmnopqrstuvwxyz"[d] + r
    return r or "0"


class Portadas:
    """Archivos con las portadas, en una carpeta o en varias. La clave de una serie acaba en su número. Las de Kavita se llaman como él las
    guarda (kavita/1/12 es series12.webp); las demás, con su fuente y su número (suwayomi/77 es suwayomi77).

    Si se está leyendo, la del tomo por el que se va: la de Kavita si son tomos enteros (v349_c8112.webp) y, si son capítulos sueltos,
    kavita12-t3, donde kavita12.json dice desde qué capítulo empieza cada tomo: {"desde": [[1, 1], [6, 2], [11, 3]]}."""
    def __init__(self, carpetas=""):
        self.carpetas = [c for c in (carpetas or "").split(os.pathsep) if c]

    def ruta(self, clave, actual=None):
        """[actual]: hasta dónde se ha llegado (ver Registro.actuales)."""
        fuente, _, resto = clave.partition("/")
        n = resto.rsplit("/", 1)[-1]
        if not (fuente.isascii() and fuente.isalpha() and n.isascii() and n.isdigit()):
            return None
        if ruta := (actual and self.del_tomo(fuente, n, actual)) or self.archivo(f"series{n}.webp" if fuente == "kavita" else fuente + n):
            return ruta
        # Kavita solo guarda la de la serie si se le ha puesto una propia (lo hace Komf): si no, la del capítulo por el que se va.
        m = fuente == "kavita" and actual and re.fullmatch(r"([0-9]+)/([0-9]+)", actual["clave"])
        return self.archivo(f"v{m[1]}_c{m[2]}.webp") if m else None

    def archivo(self, nombre):
        # Kavita las guarda en PNG si no se cambia en sus ajustes.
        nombres = [nombre] + [nombre.removesuffix(".webp") + x for x in (".png", ".avif") if nombre.endswith(".webp")]
        return next((p for n in nombres for c in self.carpetas if os.path.isfile(p := os.path.join(c, n))), None)

    def del_tomo(self, fuente, n, actual):
        if actual["numero"] < 0 or actual["tomo"] and not actual["numero"]:
            m = fuente == "kavita" and 0 < (actual["tomo"] or 0) < 10000 and re.fullmatch(r"([0-9]+)/([0-9]+)", actual["clave"])
            return m and self.archivo(f"v{m[1]}_c{m[2]}.webp")
        if guia := self.archivo(f"{fuente}{n}.json"):
            try:
                with open(guia, encoding="utf-8") as f:
                    tomos = [int(t) for desde, t in json.load(f)["desde"] if desde <= max(1, actual["numero"])]      # el prólogo es el 0
            except (OSError, ValueError, KeyError, TypeError):
                return None
            return tomos and self.archivo(f"{fuente}{n}-t{tomos[-1]}")

    @staticmethod
    def tipo(datos):
        for tipo, si in (("image/webp", datos[:4] == b"RIFF" and datos[8:12] == b"WEBP"), ("image/jpeg", datos[:3] == b"\xff\xd8\xff"), ("image/png", datos[:8] == b"\x89PNG\r\n\x1a\n"), ("image/avif", datos[4:12] == b"ftypavif")):
            if si:
                return tipo
        return None

    def direccion(self, s, actual=None):
        ruta = self.ruta(s["clave"], actual)        # si cambia la portada, cambia la dirección y el navegador la vuelve a pedir
        return ruta and "/portada?" + urllib.parse.urlencode({"c": s["clave"], "v": f"{os.path.basename(ruta)}.{int(os.path.getmtime(ruta))}"})

    def html(self, s, actual=None, encima="", grande=False):
        """[grande]: si no hay portada cabe el título entero; si no, la inicial."""
        d = self.direccion(s, actual)
        if not d:
            return f'<span class="port{" sin" if grande else ""}"><b aria-hidden="true">{e(s["titulo"] if grande else s["titulo"].strip()[:1].upper())}</b>{encima}</span>'
        return f'<span class="port{" p18" if s["adulta"] else ""}"><img src="{e(d)}" alt="" loading="lazy">{encima}</span>'


def pagina(titulo, cuerpo, actual=None):
    menu = ("<nav>" + "".join(f'<a href="{a}"{" aria-current=page" if a == actual else ""}>{n}</a>' for a, n in (("/", "Mural"), ("/historial", "Historial")))
            + '<details class="mas"><summary>Más</summary><div><a href="/exportar.json">Exportar a JSON</a><a href="/exportar.csv">Exportar a CSV</a><a href="/salir">Salir</a></div></details></nav>') if actual is not None else ""
    cabecera = f'<header class="cab"><a class="marca" href="/" aria-label="Hondana">{DIBUJO}Hondana</a>{menu}</header>' if menu else ""
    return (f'<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(titulo)} · Registro de Hondana</title>'
            f'<link rel="icon" href="{ICONO}"><style>{CSS}</style><script>{GUION_18}</script>{cabecera}{cuerpo}</html>')


def estado(s, empezada=False):
    """El elegido en Hondana o, si no hay, el que se deduce de lo leído. [empezada]: hay algún capítulo a medias."""
    if s["estado"] in ESTADOS:
        return s["estado"]
    if s["total"] and s["leidos"] >= s["total"] and s["publicacion"] in ("COMPLETED", "CANCELLED"):
        return "COMPLETED"
    return "READING" if s["leidos"] or empezada else "PLAN_TO_READ"


def enlace(clave):
    return "/serie?c=" + urllib.parse.quote(clave, safe="")


def quedan(s):
    n = s["total"] - s["leidos"]
    return "Al día" if n <= 0 else f"Queda{'n' if n > 1 else ''} {miles(n)} por leer"


def webs(s):
    return [f'<a href="{e(WEBS[k][1].format(base36(v) if k == "mangaupdates" else v))}" target="_blank" rel="noreferrer">{WEBS[k][0]}</a>'
            for k, v in json.loads(s["enlaces"]).items() if k in WEBS and isinstance(v, int)]


def vista_series(r, portadas, elegida=""):
    series = r.consulta("SELECT s.*, EXISTS(SELECT 1 FROM capitulo c WHERE c.serie=s.clave AND c.pagina>0) AS empezada_ya FROM serie s ORDER BY s.cambiada DESC")
    if not series:
        return pagina("Mural", '<main class="aviso"><h1>Aún no ha llegado nada</h1><p class="s">Conéctalo en Hondana: Ajustes → Servidores y seguimiento → Registro de lectura.</p></main>', "/")
    de = {s["clave"]: estado(s, s["empezada_ya"]) for s in series}
    actuales = r.actuales()
    if elegida not in PESTANAS:
        elegida = ""
    fichas = "".join(f'<a href="{"/?estado=" + k if k else "/"}"{" aria-current=page" if k == elegida else ""}>{n} <small>{c}</small></a>'
                     for k, n, c in [("", "Todas", len(series))] + [(k, n, sum(v == k for v in de.values())) for k, n in PESTANAS.items()] if c or k == elegida)
    series = [s for s in series if not elegida or de[s["clave"]] == elegida]
    # Lo último que se está leyendo, delante y en grande. Las +18 no: saldrían difuminadas.
    seguir = next((s["clave"] for s in series if de[s["clave"]] == "READING" and 0 < s["leidos"] < s["total"] and not s["adulta"]), None)
    series.sort(key=lambda s: s["clave"] != seguir)

    def losa(s):
        g, parte = s["clave"] == seguir, s["leidos"] / max(s["total"], 1)
        encima = f'<span class="hilo"><i style="width:{100 * min(parte, 1):.1f}%"></i></span>' + (f'<span class="punto"><span class="oculto">Nota: </span>★ {s["nota"]}</span>' if s["nota"] else "")
        return (f'<li{" class=g" if g else ""} data-titulo="{e(s["titulo"].lower())}" data-nota="{s["nota"]}" data-cambiada="{s["cambiada"]}" data-parte="{parte:.4f}" data-leidos="{s["leidos"]}">'
                f'<a class="losa" href="{enlace(s["clave"])}">{portadas.html(s, actuales.get(s["clave"]), encima, grande=True)}<span class="capa"><span class="q">Seguir leyendo</span><strong>{e(s["titulo"])}</strong>'
                f'{quedan(s) if g else f"{ESTADOS[de[s["clave"]]]}, {miles(s["leidos"])} de {miles(s["total"])}"}</span></a></li>')
    return pagina("Mural", f'<main><h1 class="oculto">Tus series</h1><div class="busca"><nav class="fichas" aria-label="Estado">{fichas}</nav>{CASILLA_18 if any(s["adulta"] for s in series) else ""}'
                  '<label>Ordenar por <select id="orden"><option value="cambiada">último avance<option value="titulo">título<option value="nota">nota<option value="parte">progreso<option value="leidos">capítulos leídos</select></label>'
                  f'<input type="search" id="buscar" placeholder="Buscar" aria-label="Buscar una serie"></div><ul class="muro">{"".join(losa(s) for s in series)}</ul><p class="aviso s" id="nada" hidden>No hay ninguna serie aquí.</p></main>{GUION_LISTA}', "/")


def tramo(avances):
    """«del 12 al 15» si van seguidos; si no, cuántos son."""
    ns = sorted(a["numero"] for a in avances if a["numero"] is not None and a["numero"] >= 0)
    if len(ns) == len(avances) and all(b - a <= 1 for a, b in zip(ns, ns[1:])):
        return f"el {numero(ns[0])}" if len(ns) == 1 else f"del {numero(ns[0])} al {numero(ns[-1])}"
    return f"«{e(avances[0]["detalle"])}»" if len(avances) == 1 else f"{len(avances)} capítulos"


def por_dias(avances):
    """[(día, [(serie, [avance…])…])…], de lo más nuevo a lo más viejo."""
    dias = []
    for a in avances:
        d = time.localtime(a["cuando"] / 1000)[:3]
        if not dias or dias[-1][0] != d:
            dias.append((d, {}))
        dias[-1][1].setdefault(a["serie"], []).append(a)
    return [(d, list(s.items())) for d, s in dias]


def que_paso(avances):
    """Lo de una serie en un día, de lo más nuevo a lo más viejo. Los capítulos van juntos, y de lo demás basta con cómo quedó."""
    r, vistos = [], set()
    for tipo, verbo in (("leido", "Leíste"), ("desmarcado", "Desmarcaste")):
        suyos = [a for a in avances if a["tipo"] == tipo]
        if len(suyos) == 1:
            r.append(f"<p>{verbo} {tramo(suyos)}</p>")
        elif suyos:
            r.append(f'<details><summary>{verbo} {tramo(suyos)}</summary><ul>{"".join(f"<li>{e(a["detalle"])}, {fecha(a["cuando"])[-5:]}" for a in suyos)}</ul></details>')
    for a in avances:
        if a["tipo"] == "pagina":
            r.append(f'<p>A medias, {e(a["detalle"])}</p>')
        elif a["tipo"] == "alta":
            r.append(f'<p>Entró en el registro {"sin nada leído" if a["detalle"].startswith("Sin") else "con " + e(a["detalle"])}</p>')
        elif a["tipo"] not in ("leido", "desmarcado") and a["tipo"] not in vistos:
            vistos.add(a["tipo"])
            if a["detalle"] != "Sin fecha":
                r.append(f'<p>{TIPOS[a["tipo"]]}: {dia_iso(a["detalle"]) if a["tipo"] in ("empezada", "terminada") else e(a["detalle"])}</p>')
    return "".join(r)


AVANCES = "SELECT a.*, c.numero FROM avance a LEFT JOIN capitulo c ON c.serie=a.serie AND c.clave=a.capitulo"


def vista_serie(r, portadas, clave):
    s = r.consulta("SELECT * FROM serie WHERE clave=?", clave)
    if not s:
        return None
    s = s[0]
    caps = r.consulta("SELECT * FROM capitulo WHERE serie=? ORDER BY numero DESC", clave)
    est = estado(s, any(c["pagina"] for c in caps))
    datos = [("Estado", ESTADOS[est] + ("" if s["estado"] else " <span class=s>por lo leído</span>")), ("Nota", f'{s["nota"]}, {NOTAS[s["nota"]].lower()}' if 0 < s["nota"] < 11 else "Sin nota"),
             ("Te quedan", miles(s["total"] - s["leidos"]) if s["leidos"] < s["total"] else "Nada, al día"), ("Empezada", dia_iso(s["empezada"])), ("Terminada", dia_iso(s["terminada"])), ("Fichas", ", ".join(webs(s)) or "En ningún servicio")]
    encabeza = ", ".join(x for x in (CLASES.get(s["tipo"], ""), PUBLICACION.get(s["publicacion"], "").lower(), "en " + e(s["fuente"]), "+18" if s["adulta"] else "") if x)
    leidos = [c for c in caps if c["leido"]]
    medias = "".join(f'<div class="ev"><div>{e(c["titulo"])}</div><span class="s">página {c["pagina"]}{f" de {c["paginas"]}" if c["paginas"] else ""}</span></div>' for c in caps if not c["leido"] and c["pagina"])
    lista = f'<div class="ev"><details><summary>Ver los {miles(len(leidos))} leídos</summary><ul>{"".join(f"<li>{e(c["titulo"])}{f" <span class=s>{dia(c["leido_en"])}</span>" if c["leido_en"] else ""}" for c in leidos)}</ul></details></div>' if leidos else ""
    historia = "".join(f'<div class="ev"><div>{que_paso(a)}</div><time>{dia(a[0]["cuando"])}, {fecha(a[0]["cuando"])[-5:]}</time></div>'
                       for _, ss in por_dias(r.consulta(AVANCES + " WHERE a.serie=? ORDER BY a.cuando DESC, a.id DESC LIMIT 2000", clave)) for _, a in ss)
    return pagina(s["titulo"], f'<main class="gran">{portadas.html(s, r.actuales(clave).get(clave), grande=True)}<div><p class="s">{encabeza}</p><h1>{e(s["titulo"])}</h1><p class="cifra">{miles(s["leidos"])}<small>de {miles(s["total"])}</small></p>'
                  f'<div class="lin"><i style="width:{min(100, 100 * s["leidos"] / max(s["total"], 1)):.1f}%"></i></div><dl class="datos">{"".join(f"<div><dt>{n}</dt><dd>{v}</dd></div>" for n, v in datos)}</dl>'
                  f'{CASILLA_18 if s["adulta"] and portadas.ruta(clave) else ""}{f"<h2>Capítulos</h2>{medias}{lista}" if medias or lista else ""}<h2>Cuándo la has leído</h2>{historia}</div></main>', "")


def calendario(anyo, mes, por_dia, con_algo):
    """El mes con los capítulos leídos cada día ({día: cuántos}). Los días [con_algo] llevan a lo que se leyó."""
    hoy, n = time.localtime()[:3], calendar.monthrange(anyo, mes)
    r = "".join(f"<i>{d[0].upper() if d != "miércoles" else "X"}</i>" for d in SEMANA) + "<i></i>" * n[0]
    for d in range(1, n[1] + 1):
        c, clase = por_dia.get(d, 0), " hoy" if (anyo, mes, d) == hoy else ""
        if (anyo, mes, d) > hoy:
            r += f'<span class="fut">{d}</span>'
        elif d in con_algo:
            que = f"{d} de {MES[mes - 1]}: " + (f"{c} capítulo{'s' if c > 1 else ''}" if c else "ninguno terminado")
            r += f'<a class="v{0 if not c else 1 if c < 5 else 2 if c < 10 else 3}{clase}" href="#d{d}" data-g="{que}" aria-label="{que}">{d}</a>'
        else:
            r += f'<span class="v0{clase}">{d}</span>'
    return f'<div class="cal">{r}</div><p class="ley"><span><i class="v1"></i>1 a 4</span><span><i class="v2"></i>5 a 9</span><span><i class="v3"></i>10 o más capítulos</span></p>'


def vista_historial(r, portadas, pedido=""):
    """Un mes del diario. [pedido]: «2026-12»; si no, el último en el que haya algo."""
    limites = r.consulta("SELECT MIN(cuando) a, MAX(cuando) b FROM avance")[0]
    if limites["b"] is None:
        return pagina("Historial", '<main class="aviso"><h1>Historial</h1><p class="s">Aún no hay nada.</p></main>', "/historial")
    primero, ultimo = (time.localtime(limites[k] / 1000)[:2] for k in "ab")
    m = re.fullmatch(r"([0-9]{4})-([0-9]{2})", pedido)
    anyo, mes = min(max((int(m[1]), int(m[2])), primero), ultimo) if m and 1 <= int(m[2]) <= 12 else ultimo
    antes, luego = (anyo - (mes == 1), (mes - 2) % 12 + 1), (anyo + (mes == 12), mes % 12 + 1)
    desde, hasta = (int(time.mktime((*x, 1, 0, 0, 0, 0, 0, -1)) * 1000) for x in ((anyo, mes), luego))
    dias = por_dias(r.consulta(AVANCES + " WHERE a.cuando>=? AND a.cuando<? ORDER BY a.cuando DESC, a.id DESC", desde, hasta))
    series, actuales, hoy = {s["clave"]: s for s in r.consulta("SELECT * FROM serie")}, r.actuales(), time.localtime()[:3]
    por_dia = {d[2]: n for d, ss in dias if (n := sum(a["tipo"] == "leido" for _, aa in ss for a in aa))}
    paso = lambda x, texto, hay, flecha: f'<a href="/historial?mes={x[0]}-{x[1]:02}" aria-label="{texto}">{flecha}</a>' if hay else f"<span aria-hidden=true>{flecha}</span>"
    total = sum(por_dia.values())
    diario = "".join(f'<section class="jor" id="d{d[2]}"><h2>{d[2]}<small>{"hoy" if d == hoy else SEMANA[calendar.weekday(*d)]}</small></h2><div>' + "".join(
        f'<div class="fila"><a href="{enlace(c)}" tabindex="-1" aria-hidden="true">{portadas.html(series[c], actuales.get(c))}</a><div><h3><a href="{enlace(c)}">{e(series[c]["titulo"])}</a></h3>{que_paso(a)}</div><time>{fecha(a[0]["cuando"])[-5:]}</time></div>'
        for c, a in ss) + "</div></section>" for d, ss in dias)
    return pagina("Historial", f'<main class="dos"><aside><div class="mes">{paso(antes, "Mes anterior", (anyo, mes) > primero, "‹")}<h1>{MES[mes - 1].capitalize()} de {anyo}</h1>{paso(luego, "Mes siguiente", (anyo, mes) < ultimo, "›")}</div>'
                  f'{calendario(anyo, mes, por_dia, {d[2] for d, _ in dias})}<p class="s">{f"<strong style=color:var(--t)>{miles(total)}</strong> capítulo{"s" if total > 1 else ""} en {len(por_dia)} día{"s" if len(por_dia) > 1 else ""}" if total else "Ningún capítulo terminado este mes"}</p></aside>'
                  f'<div>{diario or "<p class=s>Este mes no hay nada.</p>"}</div></main>', "/historial")


def csv_avances(r):
    s = io.StringIO()
    w = csv.writer(s)
    w.writerow(["fecha", "serie", "tipo", "detalle"])
    for a in r.consulta("SELECT a.*, s.titulo FROM avance a JOIN serie s ON s.clave=a.serie ORDER BY a.cuando, a.id"):
        # Una hoja de cálculo tomaría por fórmula un título que empiece así.
        w.writerow([fecha(a["cuando"]), *(("'" + t if t[:1] in "=+-@\t" else t) for t in (a["titulo"], TIPOS.get(a["tipo"], a["tipo"]), a["detalle"]))])
    return s.getvalue()


# ---------------------------------------------------------------- servicio

def servicio(registro, clave, proxy=None, portadas=Portadas()):
    """La clase que atiende las peticiones."""
    fallos, bloqueadas, candado = {}, {}, threading.Lock()
    firma = hmac.new(clave.encode(), b"sesion", hashlib.sha256).digest()    # si cambia la clave se cierran las sesiones

    def sesion_nueva():
        hasta = str(int(time.time()) + SESION)
        return hasta + "." + hmac.new(firma, hasta.encode(), hashlib.sha256).hexdigest()

    def sesion_vale(t):
        hasta, _, sello = t.partition(".")
        return hasta.isdigit() and int(hasta) > time.time() and hmac.compare_digest(sello.encode(), hmac.new(firma, hasta.encode(), hashlib.sha256).hexdigest().encode())

    class Manejador(BaseHTTPRequestHandler):
        server_version, sys_version, timeout = NOMBRE, "", 30

        def log_message(self, *a):
            pass

        def ip(self):
            ip = self.client_address[0]
            if proxy and ip == proxy:       # Caddy no envía X-Real-IP
                ip = self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For", ip).split(",")[0].strip()
            return ip

        def bloqueada(self):
            with candado:
                return bloqueadas.get(self.ip(), 0) > time.time()

        def comprobar(self, dada):
            """La clave es buena. Tras varios intentos malos seguidos se deja de atender a esa dirección un rato."""
            ip, ahora = self.ip(), time.time()
            bien = hmac.compare_digest(dada.encode(), clave.encode())
            with candado:
                if bien:
                    fallos.pop(ip, None)
                else:
                    fallos[ip] = [t for t in fallos.get(ip, []) if t > ahora - VENTANA] + [ahora]
                    if len(fallos[ip]) >= MAX_FALLOS:
                        bloqueadas[ip] = ahora + BLOQUEO
                        fallos.pop(ip)
                        print(f"bloqueada {ip} por clave equivocada", flush=True)
            return bien

        def enviar(self, cuerpo, codigo=200, tipo="text/html; charset=utf-8", **cabeceras):
            datos = cuerpo if isinstance(cuerpo, bytes) else cuerpo.encode()
            self.send_response(codigo)
            for k, v in ({"Content-Type": tipo, "Content-Length": len(datos), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                         "Referrer-Policy": "no-referrer", "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; form-action 'self'; base-uri 'none'"} | {k.replace("_", "-"): v for k, v in cabeceras.items()}).items():
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(datos)

        def json(self, o, codigo=200):
            self.enviar(json.dumps({"nombre": NOMBRE} | o, ensure_ascii=False), codigo, "application/json")

        def ir(self, a, **cabeceras):
            self.enviar("", 303, Location=a, **cabeceras)

        def galleta(self, valor, dura):
            segura = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            return f"sesion={valor}; Max-Age={dura}; Path=/; HttpOnly; SameSite=Strict{segura}"

        def con_clave(self):
            """Las peticiones de la app."""
            if self.bloqueada():
                self.json({"error": "bloqueada"}, 429)
            elif not self.comprobar(self.headers.get("Authorization", "").removeprefix("Bearer ")):
                self.json({"error": "clave"}, 401)
            else:
                return True
            return False

        def con_sesion(self):
            try:
                c = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
            except http.cookies.CookieError:
                c = {}
            if "sesion" in c and sesion_vale(c["sesion"].value):
                return True
            self.ir("/entrar")
            return False

        def cuerpo(self, maximo):
            largo = self.headers.get("Content-Length", "")
            if not largo.isdigit() or int(largo) > maximo:
                self.close_connection = True
                return None
            return self.rfile.read(int(largo))

        def entrar(self, error=""):
            return pagina("Entrar", f'<main class="entrar">{DIBUJO}<h1>Hondana</h1><p class="s">Tu registro de lectura</p><form method="post" action="/entrar"><input type="password" id="clave" name="clave" aria-label="Clave del registro" placeholder="Clave del registro" autocomplete="current-password" autofocus required><button>Entrar</button>{f"<p class=mal role=alert>{error}</p>" if error else ""}</form></main>')

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if u.path == "/api/ping":
                return self.con_clave() and self.json({"version": 1})
            if u.path == "/api/series":
                return self.con_clave() and self.json(registro.exportar())
            if u.path == "/entrar":
                return self.enviar(self.entrar())
            if u.path == "/salir":
                return self.ir("/entrar", Set_Cookie=self.galleta("", 0))
            if not self.con_sesion():
                return
            consulta = urllib.parse.parse_qs(u.query)
            if u.path == "/portada":
                c = consulta.get("c", [""])[0]
                ruta = portadas.ruta(c, registro.actuales(c).get(c))
                if ruta:
                    with open(ruta, "rb") as f:
                        datos = f.read()
                    if tipo := portadas.tipo(datos):
                        return self.enviar(datos, tipo=tipo, Cache_Control="private, max-age=2592000, immutable")
                return self.enviar("", 404)
            if u.path == "/":
                return self.enviar(vista_series(registro, portadas, consulta.get("estado", [""])[0]))
            if u.path == "/historial":
                return self.enviar(vista_historial(registro, portadas, consulta.get("mes", [""])[0]))
            if u.path == "/exportar.json":
                return self.enviar(json.dumps(registro.exportar(), ensure_ascii=False, indent=1), tipo="application/json", Content_Disposition='attachment; filename="hondana.json"')
            if u.path == "/exportar.csv":
                return self.enviar("\ufeff" + csv_avances(registro), tipo="text/csv; charset=utf-8", Content_Disposition='attachment; filename="hondana.csv"')
            vista = vista_serie(registro, portadas, consulta.get("c", [""])[0]) if u.path == "/serie" else None
            self.enviar(vista or pagina("No está", '<main class="aviso"><h1>Aquí no hay nada</h1><p><a href="/">Volver al mural</a></p></main>', ""), 200 if vista else 404)

        def do_POST(self):
            ruta = urllib.parse.urlparse(self.path).path
            if ruta == "/entrar":
                datos = self.cuerpo(4096)
                if datos is None:
                    return self.enviar(self.entrar("Petición no válida."), 400)
                if self.bloqueada():
                    return self.enviar(self.entrar("Demasiados intentos. Prueba más tarde."), 429)
                if not self.comprobar(urllib.parse.parse_qs(datos.decode(errors="replace")).get("clave", [""])[0].strip()):
                    return self.enviar(self.entrar("Clave incorrecta."), 401)
                return self.ir("/", Set_Cookie=self.galleta(sesion_nueva(), SESION))
            if ruta != "/api/series":
                self.close_connection = True
                return self.json({"error": "no existe"}, 404)
            if not self.con_clave():
                self.close_connection = True    # lo que venía detrás no se lee
                return
            datos = self.cuerpo(MAX_CUERPO)
            if datos is None:
                return self.json({"error": "tamaño"}, 413)
            try:
                n = registro.recibir(campo(json.loads(datos), "series", (list,)))
            except (Mal, ValueError, OverflowError) as e:
                return self.json({"error": f"no se entiende: {e}"[:200]}, 400)
            self.json({"avances": n})

    return Manejador


def main():
    if sys.argv[1:2] == ["--crear-clave"]:
        with open(os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(24) + "\n")
        return
    with open(os.environ["REGISTRO_CLAVE"]) as f:
        clave = f.read().strip()
    if len(clave) < 16:
        sys.exit("La clave es demasiado corta")
    registro = Registro(os.path.join(os.environ["REGISTRO_DATOS"], "registro.db"))
    puerto = int(os.environ.get("REGISTRO_PUERTO", "8092"))
    print(f"{NOMBRE} en el puerto {puerto}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", puerto), servicio(registro, clave, os.environ.get("REGISTRO_PROXY"), Portadas(os.environ.get("REGISTRO_PORTADAS")))).serve_forever()


if __name__ == "__main__":
    main()
