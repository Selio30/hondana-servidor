"""Pruebas del buscador contra un Suwayomi, un Kavita y unos catálogos de mentira, sin red: python3 -m unittest

Las de «ContratoPorObra» y «ContratoConHondana» leen las páginas igual que la app (FinderPages, en MangaFinder.kt). Si fallan, la app tampoco
las entendería.
"""
import base64, contextlib, fcntl, hashlib, html, http.client, importlib.util, io, json, os, re, shutil, socket, sqlite3, subprocess, sys, tempfile, threading, time, unittest, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from zipfile import ZipFile

from test_catalogo import Catalogos

APP = os.path.dirname(os.path.realpath(__file__))


def capitulos(manga, numeros):
    return [{"id": manga * 100 + i, "chapterNumber": n, "name": f"Capítulo {n}", "scanlator": "", "isDownloaded": False} for i, n in enumerate(numeros)]


class Suwayomi(BaseHTTPRequestHandler):
    """Tres fuentes: una de España con dos capítulos, otra latinoamericana con cuatro y un extra, y otra en inglés, que no cuenta."""
    MANGAS = {"111": {"id": 7, "title": "El último faro", "thumbnailUrl": "/portada"}, "222": {"id": 8, "title": "El Ultimo Faro", "thumbnailUrl": None}}
    CAPS = {7: capitulos(7, [1, 2]), 8: capitulos(8, [1, 2, 3, 4, 4.5])}
    encolados, entradas = [], []

    def log_message(self, *a):
        pass

    def enviar(self, datos, tipo="application/json", cab=()):
        self.send_response(200)
        for k, v in (("Content-Type", tipo), ("Content-Length", str(len(datos))), *cab):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(datos)

    def do_GET(self):
        if self.path == "/login.html":
            return self.enviar(b'<input name="csrf-token" value="tok">', "text/html")
        self.enviar(b"\x89PNG" + b"0" * 4000, "image/png")

    def do_POST(self):
        cuerpo = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/login.html":
            self.entradas.append(urllib.parse.parse_qs(cuerpo))
            return self.enviar(b"", "text/html", [("Set-Cookie", "sesion=buena; Path=/")])
        if "sesion=buena" not in self.headers.get("Cookie", ""):
            return self.enviar(json.dumps({"errors": [{"message": "Unauthorized"}]}).encode())
        q = json.loads(cuerpo)
        self.enviar(json.dumps({"data": self.contestar(q["query"], q["variables"])}).encode())

    def contestar(self, q, v):
        if "{sources{" in q:
            return {"sources": {"nodes": [{"id": "111", "name": "Uno", "lang": "es"}, {"id": "222", "name": "Dos", "lang": "es-419"},
                                          {"id": "333", "name": "Three", "lang": "en"}]}}
        if "fetchSourceManga" in q:
            return {"fetchSourceManga": {"mangas": [self.MANGAS[v["s"]]]}}
        if "fetchChapterPages" in q:
            return {"fetchChapterPages": {"pages": ["/pagina/1", "/pagina/2"]}}
        if "fetchChapters" in q:
            return {"fetchChapters": {"chapters": self.CAPS[v["id"]]}}
        if "chapters(condition" in q:
            return {"chapters": {"nodes": self.CAPS[v["id"]]}}
        if "manga(id:" in q:
            f, m = next((f, m) for f, m in self.MANGAS.items() if m["id"] == v["id"])
            return {"manga": {"id": m["id"], "title": m["title"], "inLibrary": False, "source": {"id": f, "name": {"111": "Uno", "222": "Dos"}[f], "lang": "es"}}}
        if "enqueueChapterDownloads" in q:
            self.encolados.extend(v["ids"])
            return {"enqueueChapterDownloads": {"clientMutationId": None}}
        if "downloadStatus" in q:
            return {"downloadStatus": {"state": "STARTED", "queue": []}}
        return {"updateManga": {"clientMutationId": None}}


class Kavita(BaseHTTPRequestHandler):
    pedidos = []

    def log_message(self, *a):
        pass

    def enviar(self, o):
        datos = json.dumps(o).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)

    def do_POST(self):
        self.pedidos.append((self.path, self.headers.get("Authorization")))
        self.enviar([] if "/Series/v2" in self.path else {"token": "jwt"})


def modulo(archivo):
    os.environ.setdefault("BUSCADOR_DATOS", tempfile.gettempdir())
    spec = importlib.util.spec_from_file_location(archivo.removesuffix(".py").replace("-", "_"), os.path.join(APP, archivo))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def servir(manejador):
    s = ThreadingHTTPServer(("127.0.0.1", 0), manejador)
    threading.Thread(target=s.serve_forever, args=(0.05,), daemon=True).start()
    return s


def puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ConServicios(unittest.TestCase):
    SUWAYOMI = Suwayomi

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.datos, self.biblioteca = (os.path.join(self.tmp.name, x) for x in ("datos", "biblioteca"))
        for x in (self.datos, os.path.join(self.biblioteca, "mangas"), os.path.join(self.biblioteca, "novelas")):
            os.makedirs(x)
        self.suwayomi, self.kavita = servir(self.SUWAYOMI), servir(Kavita)
        for s in (self.suwayomi, self.kavita):
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)          # antes de cerrar: si no, su hilo sigue dando vueltas
        Suwayomi.encolados.clear(), Suwayomi.entradas.clear(), Kavita.pedidos.clear()
        self.puerto = puerto_libre()
        self.env = {**os.environ, "BUSCADOR_DATOS": self.datos, "BIBLIOTECA": self.biblioteca, "BUSCADOR_PUERTO": str(self.puerto),
                    "BUSCADOR_USUARIO": "lector", "BUSCADOR_CLAVE": "una-clave-larga", "SUWAYOMI_USUARIO": "suwa", "SUWAYOMI_CLAVE": "yomi",
                    "SUWAYOMI_URL": f"http://127.0.0.1:{self.suwayomi.server_port}", "KAVITA_URL": f"http://127.0.0.1:{self.kavita.server_port}",
                    "KAVITA_API_KEY": "clave-kavita", "FUENTES_ESPANA": "111", "FUENTES_CON_SOBRAS": "", "PYTHONIOENCODING": "utf-8",
                    "https_proxy": "http://127.0.0.1:9", "TELEGRAM_TOKEN": "", "TELEGRAM_CHAT": "", "NOVELAS_FUENTES": "", "KOMF_URL": "http://127.0.0.1:9", "KOMF_PAUSA": "0"}

    def orden(self, *args, **env):
        return subprocess.run([sys.executable, *args], cwd=APP, env={**self.env, **env}, capture_output=True, text=True, encoding="utf-8", timeout=60)


class ConWeb(ConServicios):
    """La web en marcha, y lo que hace la app con ella."""

    def programas(self):
        """La carpeta con los programas que se usan."""
        return APP

    def setUp(self):
        super().setUp()
        self.web = subprocess.Popen([sys.executable, "manga-web.py"], cwd=self.programas(), env=self.env, stdout=subprocess.DEVNULL)
        self.addCleanup(self.web.wait)
        self.addCleanup(self.web.terminate)
        self.cookie = ""
        for _ in range(100):
            try:
                return self.pedir("GET", "/login")
            except OSError:
                time.sleep(0.1)
        self.fail("la web no arranca")

    def pedir(self, metodo, ruta, cab=None, **campos):
        c = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=20)
        cab = {**(cab or {}), **({"Cookie": self.cookie} if self.cookie else {})}
        if metodo == "POST":
            cab["Content-Type"] = "application/x-www-form-urlencoded"
        c.request(metodo, ruta, urllib.parse.urlencode(campos) if campos else None, cab)
        r = c.getresponse()
        texto = r.read().decode("utf-8", "replace")
        c.close()
        return r, texto

    def entrar(self, cab=None, clave="una-clave-larga"):
        r, _ = self.pedir("POST", "/login", cab, username="lector", password=clave)
        return r

    def esperar(self, ruta):
        for _ in range(150):
            _, t = self.pedir("GET", ruta)
            if 'class="giro"' not in t.split('class="estado-t"')[-1].split("</div>")[0] or 'class="estado-t"' not in t:
                return t
            time.sleep(0.2)
        self.fail(f"{ruta} no termina")

    def con_sesion(self):
        self.cookie = self.entrar().headers["Set-Cookie"].split(";")[0]

    def series(self):
        with open(os.path.join(self.datos, "series.json"), encoding="utf-8") as f:
            return [(s["titulo"], [m["fuente"] for m in s["espana"]], [m["fuente"] for m in s["latam"]]) for s in json.load(f)["series"]]


def manga_add_con_catalogos():
    """manga-add de verdad, menos lo que contestan los catálogos: así lo lanza la web en ContratoPorObra."""
    if sys.argv[-1] == "lenta":
        print("AniList pide esperar 9 segundos…", flush=True)
        time.sleep(60)
    b, hay = modulo("manga-add.py"), Catalogos()
    hay.media(1, "Saigo no Toudai", "The Last Lighthouse", "El último faro", caps=4, año=2019, pop=900)
    hay.media(2, "Lighthouse & \"Compañía\" <b>", estado="RELEASING", año=None, adulto=True)
    hay.serie("lighthouse", 9, "Lighthouse Keeper", completed=False, latest_chapter=7)
    b.cat.pedir = hay.pedir
    b.main()


class ContratoPorObra(ConWeb):
    """Se busca qué obras se llaman así, se elige una y el servidor escoge las fuentes. Así lo hace la app desde la 0.14.5."""

    # Lo que espera la app de cada obra (FinderWork). Con otro tipo no podría leerla
    CAMPOS = {"id": str, "titulo": str, "otro": str, "tipo": str, "año": int | None, "autor": str, "estado": str, "capitulos": int | None, "adultos": bool, "tienes": str}

    def programas(self):
        """La web de verdad y, a su lado, el manga-add de los catálogos de mentira."""
        carpeta = os.path.join(self.tmp.name, "programas")
        os.mkdir(carpeta)
        shutil.copy(os.path.join(APP, "manga-web.py"), carpeta)
        for programa, orden in (("manga-add.py", "import test_buscador; test_buscador.manga_add_con_catalogos()"),
                                ("manga-novela.py", f"import runpy; runpy.run_path({os.path.join(APP, 'manga-novela.py')!r}, run_name='__main__')")):
            with open(os.path.join(carpeta, programa), "w", encoding="utf-8") as f:
                f.write(f"import sys\nsys.path.insert(0, {APP!r})\n{orden}\n")
        os.mkdir(os.path.join(self.datos, "portadas"))
        with open(os.path.join(self.datos, "portadas", "al1"), "wb") as f:      # las demás no se pueden bajar: no hay red
            f.write(b"\x89PNG" + b"0" * 600)
        return carpeta

    def buscar(self, titulo, **mas):
        r, _ = self.pedir("POST", "/buscar", titulo=titulo, **mas)
        self.assertEqual((303, "/candidatos"), (r.status, r.headers["Location"]), "por la dirección sabe la app que este servidor busca obras")
        return self.leer(self.esperar("/candidatos"), titulo)

    def leer(self, t, titulo):
        """({id: (obra, portada, tarjeta)}, aviso) de la página, como la lee la app."""
        self.assertIn('data-busqueda="obras"', t)
        self.assertEqual(titulo, html.unescape(re.search("«(.*)»", re.search("<h1>(.*?)</h1>", t)[1])[1]))
        obras = {}
        for tarjeta in re.findall(r'<div class="cand[ "].*?</form>', t, re.S):
            x, portada = json.loads(html.unescape(re.search(r'data-obra="(.*?)"', tarjeta)[1])), re.search(r'<img[^>]* src="(.*?)"', tarjeta)
            for campo, tipo in self.CAMPOS.items():
                self.assertIsInstance(x[campo], tipo, campo)
            obras[x["id"]] = {k: x[k] for k in self.CAMPOS}, portada and portada[1], tarjeta
        aviso = re.search(r'class="aviso mal">(.*?)</div>', t)
        return obras, aviso and aviso[1]

    def anadir(self, **campos):
        r, _ = self.pedir("POST", "/anadir_obra", **campos)
        self.assertEqual((303, "/trabajo"), (r.status, r.headers["Location"]))
        t = self.esperar("/trabajo")
        self.assertNotIn("error", re.search(r'class="estado-t">(.*?)</div>', t, re.S)[1], t[-1500:])
        return re.search(r"<h1>(.*?)</h1>", t)[1]

    def test_buscar_elegir_y_anadir_como_lo_hace_la_app(self):
        for ruta, campos in (("/buscar", {"titulo": "x"}), ("/anadir_obra", {"obra": "al1", "nombre": "x"})):
            self.assertEqual(401, self.pedir("POST", ruta, **campos)[0].status, "sin sesión no se hace nada, y la app vuelve a entrar")
        self.con_sesion()
        obras, _ = self.buscar("lighthouse")
        self.assertEqual({"al1", "al2", "mu9"}, set(obras))
        obra, portada, tarjeta = obras["al1"]
        self.assertEqual({"id": "al1", "titulo": "Saigo no Toudai", "otro": "The Last Lighthouse", "tipo": "Manga", "año": 2019, "autor": "Fulano", "estado": "terminada",
                          "capitulos": 4, "adultos": False, "tienes": ""}, obra)
        self.assertEqual("image/png", self.pedir("GET", portada)[0].headers["Content-Type"])
        self.assertNotIn("tienes", tarjeta.split(">")[0].split("data-obra")[0])
        rara, sin_portada, _ = obras["al2"]
        self.assertEqual(("Lighthouse & \"Compañía\" <b>", None, None, True, None), (rara["titulo"], rara["año"], rara["capitulos"], rara["adultos"], sin_portada))
        self.assertEqual(("en curso", 7), (obras["mu9"][0]["estado"], obras["mu9"][0]["capitulos"]), "la que solo conoce MangaUpdates")

        self.assertEqual("Añadir: Saigo no Toudai", self.anadir(obra="al1", nombre="Saigo no Toudai", solo_espana="1"))
        self.assertEqual([("Saigo no Toudai", ["Uno ES"], [])], self.series())
        self.assertEqual({700, 701}, set(Suwayomi.encolados))
        obra, _, tarjeta = self.buscar("el último faro")[0]["al1"]
        self.assertEqual("Saigo no Toudai", obra["tienes"])
        self.assertIn('class="cand tienes"', tarjeta)

        inicio = self.pedir("GET", "/")[1].split("Tus novelas")
        self.assertEqual([1, 0], [x.count('<div class="tit">Saigo no Toudai</div>') for x in inicio])

        self.anadir(obra="al1", nombre="Saigo no Toudai")                       # se completa con las demás fuentes, sin duplicarla
        self.assertEqual([("Saigo no Toudai", ["Uno ES"], ["Dos"])], self.series())
        self.assertLessEqual({802, 803, 804}, set(Suwayomi.encolados))

    def test_los_formularios_llevan_lo_que_se_ha_pedido(self):
        """Los que usa el navegador: la app manda los suyos."""
        self.con_sesion()
        for mas, solo in (({}, []), ({"solo_espana": "on"}, ["1"])):
            obras, _ = self.buscar("lighthouse", **mas)
            campos = dict(re.findall(r'name="(\w+)" value="(.*?)"', obras["al2"][2]))
            self.assertEqual(("al2", "Lighthouse & \"Compañía\" <b>"), (campos["obra"], html.unescape(campos["nombre"])))
            pagina = self.pedir("GET", "/candidatos")[1]
            en_fuentes = re.search(r'<form method="post" action="/anadir".*?</form>', pagina, re.S)[0]
            self.assertIn('name="titulo" value="lighthouse"', en_fuentes)
            self.assertIn('name="modo" value="elegir"', en_fuentes)
            for formulario in (obras["al2"][2], en_fuentes):
                self.assertEqual(solo, re.findall(r'name="solo_espana" value="(.*?)"', formulario))
        self.assertIn('<form method="post" action="/buscar"', self.pedir("GET", "/")[1])

    def test_si_no_hay_ninguna_dice_por_que(self):
        self.con_sesion()
        self.assertIn("al1", self.buscar("--lighthouse")[0], "es un título, no una opción")
        for titulo in ("nada que exista", "<b>«nada»</b>"):
            obras, aviso = self.buscar(titulo)
            self.assertEqual({}, obras, titulo)
            self.assertIn("No se conoce ninguna obra que se llame así.", aviso)

    def test_lo_que_no_es_una_obra_no_se_anade(self):
        self.con_sesion()
        for obra, nombre in (("1", "x"), ("al1 --quitar=x", "x"), ("al", "x"), ("al1", " ")):
            self.assertEqual(400, self.pedir("POST", "/anadir_obra", obra=obra, nombre=nombre)[0].status, (obra, nombre))
        self.assertIn("No hay ningún trabajo", self.pedir("GET", "/trabajo")[1])

    def test_una_busqueda_nueva_sustituye_a_la_que_esta_a_medias(self):
        self.con_sesion()
        self.pedir("POST", "/buscar", titulo="lenta")
        t = self.pedir("GET", "/candidatos")[1]
        self.assertEqual(({}, None), self.leer(t, "lenta"))
        estado = re.search(r'class="estado-t">(.*?)</div>', t, re.S)[1]
        self.assertIn('class="giro"', estado)
        self.assertRegex(estado, r'class="chip">\d+ s<')
        self.assertEqual("AniList pide esperar 9 segundos…", re.search(r"<pre[^>]*>(.*?)</pre>", t, re.S)[1].strip())
        self.assertIn("al1", self.buscar("lighthouse")[0])


class ContratoConHondana(ConWeb):
    """Se elige la ficha de una fuente: así lo hacen las versiones de la app hasta la 0.14.4 y, con lo que no está en los catálogos, también las
    demás. Aquí los catálogos no responden."""

    def test_buscar_elegir_y_anadir_como_lo_hace_la_app(self):
        r, _ = self.pedir("GET", "/candidatos")
        self.assertEqual((303, "/login"), (r.status, r.headers["Location"]), "sin sesión, la app espera que la manden a entrar")
        self.assertEqual(401, self.pedir("POST", "/anadir", titulo="x")[0].status)
        r = self.entrar()
        self.assertEqual(303, r.status)
        self.cookie = r.headers["Set-Cookie"].split(";")[0]

        r, _ = self.pedir("POST", "/anadir", titulo="El último faro", modo="elegir")
        self.assertEqual((303, "/candidatos"), (r.status, r.headers["Location"]))
        t = self.esperar("/candidatos")
        self.assertEqual("El último faro", re.search(r"<h1>.*?«(.*?)»", t)[1])
        fichas = re.findall(r'<div class="cand[ "].*?</form>', t, re.S)
        self.assertEqual(2, len(fichas), t[-1500:])
        espana, latina = fichas
        self.assertIn('class="chip es"', espana, "la de España va delante, aunque tenga menos capítulos")
        self.assertEqual(1, t.count('<div class="obra">'), "es la misma obra, aunque cada fuente la escriba a su manera")
        self.assertEqual("4", re.search(r'class="chip">(\d+) cap', latina)[1], "los extras van aparte: «4 cap. + 1 extra»")
        self.assertEqual("7", re.search(r'name="id" value="(\d+)"', espana)[1])
        self.assertEqual("El último faro", re.search(r'name="nombre" value="(.*?)"', espana)[1])
        self.assertEqual("Uno", re.search(r'class="fuente">(.*?)<', espana)[1])
        self.assertEqual("2", re.search(r'class="chip">(\d+) cap', espana)[1])
        portada = re.search(r'<img class="portada" src="(.*?)"', espana)[1]
        r, _ = self.pedir("GET", portada)
        self.assertEqual("image/png", r.headers["Content-Type"])

        r, _ = self.pedir("POST", "/elegir", id="7", titulo="El último faro", nombre="El último faro")
        self.assertEqual(303, r.status)
        t = self.esperar("/trabajo")
        self.assertIn("El último faro", re.search(r"<h1>(.*?)</h1>", t)[1])
        self.assertNotIn("error", re.search(r'class="estado-t">(.*?)</div>', t, re.S)[1])
        self.assertEqual([("El último faro", ["Uno ES"], ["Dos"])], self.series())
        self.assertEqual({700, 701, 802, 803, 804}, set(Suwayomi.encolados), "el 1 y el 2 de España, y lo demás de relleno")
        self.assertEqual((["suwa"], ["yomi"]), (Suwayomi.entradas[0]["user"], Suwayomi.entradas[0]["pass"]))

        self.assertEqual(303, self.pedir("POST", "/novela_anadir", titulo="Una novela")[0].status)
        t = self.esperar("/trabajo")
        self.assertIn("error", re.search(r'class="estado-t">(.*?)</div>', t, re.S)[1])
        self.assertIn("NOVELAS_FUENTES", t)

    def test_si_los_catalogos_no_responden_se_puede_buscar_en_las_fuentes(self):
        self.con_sesion()
        self.pedir("POST", "/buscar", titulo="El último faro")
        t = self.esperar("/candidatos")
        self.assertIn('class="aviso mal">Los catálogos no responden ahora mismo.', t)
        self.assertIn('name="modo" value="elegir"', t)

    def test_la_sesion_funciona_por_http_y_va_cifrada_por_https(self):
        self.assertNotIn("Secure", self.entrar().headers["Set-Cookie"])
        self.assertIn("Secure", self.entrar({"X-Forwarded-Proto": "https"}).headers["Set-Cookie"])

    def test_bloquea_tras_cinco_claves_malas(self):
        self.assertEqual([401] * 5 + [429], [self.entrar(clave="mala").status for _ in range(6)])
        self.assertEqual(429, self.entrar().status)

    def test_no_acepta_formularios_de_otra_pagina(self):
        self.assertEqual(403, self.pedir("POST", "/login", {"Origin": "https://otra.example"}, username="lector", password="una-clave-larga")[0].status)


class SuwayomiPorPartes(Suwayomi):
    """La fuente de España solo tiene el primer capítulo, en dos partes."""
    CAPS = Suwayomi.CAPS | {7: capitulos(7, [1.1, 1.2])}


class FichasPorPartes(ConWeb):
    SUWAYOMI = SuwayomiPorPartes

    def test_sus_partes_son_sus_capitulos(self):
        self.con_sesion()
        self.pedir("POST", "/anadir", titulo="El último faro", modo="elegir")
        fichas = re.findall(r'class="fuente">(.*?)<.*?class="chip">(\d+ cap.*?)<', self.esperar("/candidatos"), re.S)
        self.assertEqual([("Uno", "2 cap."), ("Dos", "4 cap. + 1 extra")], fichas, "la app lee el número que va delante de «cap»")


class Quitar(ConWeb):
    """Dos series, y una se llama como empieza la otra."""

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.datos, "series.json"), "w", encoding="utf-8") as f:
            json.dump({"series": [{"titulo": t, "espana": [], "latam": [{"id": i, "titulo": t, "fuente": "Dos"}]} for t, i in (("El faro", 7), ("El faro: Antes de la luz", 8))]}, f)
        self.con_sesion()

    def quitar(self, titulo):
        self.pedir("POST", "/quitar", titulo=titulo)
        return self.esperar("/trabajo")

    def test_cada_papelera_borra_la_suya(self):
        papeleras = re.findall(r'href="(/quitar[^"]+)"', self.pedir("GET", "/")[1])
        preguntas = [html.unescape(re.search(r'name="titulo" value="([^"]+)"', self.pedir("GET", p)[1])[1]) for p in papeleras]
        self.assertEqual(["El faro", "El faro: Antes de la luz"], preguntas)
        self.quitar(preguntas[1])
        self.assertEqual(["El faro"], [t for t, *_ in self.series()])

    def test_confirmar_dos_veces_no_borra_la_que_se_le_parece(self):
        self.quitar("El faro")
        self.assertIn("título exacto", self.quitar("El faro"))
        self.assertEqual(["El faro: Antes de la luz"], [t for t, *_ in self.series()])


class PeticionesRaras(ConWeb):
    def test_varias_entradas_a_la_vez_valen_todas(self):
        with ThreadPoolExecutor(8) as ex:
            self.assertEqual({303}, {r.status for r in ex.map(lambda _: self.entrar(), range(80))})

    def test_un_tamano_que_no_vale_se_rechaza_sin_quedarse_esperando(self):
        for largo in ("abc", "-1"):
            with socket.create_connection(("127.0.0.1", self.puerto), 5) as s:
                s.sendall(f"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: {largo}\r\n\r\n".encode())
                self.assertIn(b" 400 ", s.recv(100), largo)

    def test_lo_que_no_es_texto_no_rompe_nada(self):
        with socket.create_connection(("127.0.0.1", self.puerto), 5) as s:
            s.sendall(b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Length: 4\r\n\r\n\xff\xfe\xfd\xfc")
            self.assertIn(b" 401 ", s.recv(100))


class Arranque(ConServicios):
    def test_sin_clave_no_arranca(self):
        for clave in ("", "corta"):
            r = self.orden("manga-web.py", BUSCADOR_CLAVE=clave)
            self.assertEqual(1, r.returncode)
            self.assertIn("BUSCADOR_CLAVE", r.stderr)

    def test_enseña_las_fuentes_y_sus_numeros(self):
        r = self.orden("manga-add.py", "--fuentes")
        self.assertEqual(["111  Uno (es)  · España", "222  Dos (es-419)"], [x.strip() for x in r.stdout.splitlines()], r.stderr)

    def test_sincronizar_sin_series(self):
        r = self.orden("manga-add.py", "--sincronizar")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)


class EscaneoDeKavita(ConServicios):
    def escanear(self, *args, **env):
        Kavita.pedidos.clear()
        r = self.orden("kavita-escanear.py", *args, **env)
        return r, [p for p, _ in Kavita.pedidos if "/scan" in p]

    def test_solo_si_hay_cambios(self):
        r, pedidos = self.escanear()
        self.assertEqual(["/api/Library/scan?libraryId=1&force=true", "/api/Library/scan?libraryId=2&force=false"], pedidos, r.stdout + r.stderr)
        self.assertEqual("Bearer jwt", Kavita.pedidos[-1][1])
        self.assertEqual([], self.escanear()[1], "no ha cambiado nada")
        viejo = time.time() - 3600
        for x in ("mangas", "novelas"):
            os.utime(os.path.join(self.datos, f".escaneo-{x}"), (viejo, viejo))
        os.utime(os.path.join(self.biblioteca, "novelas"), (viejo - 9, viejo - 9))
        with open(os.path.join(self.biblioteca, "mangas", "nuevo.cbz"), "w"):
            pass
        self.assertEqual(["/api/Library/scan?libraryId=1&force=true"], self.escanear()[1])
        self.assertEqual(2, len(self.escanear("--forzar")[1]))

    def test_los_mangas_esperan_a_la_revision_y_las_novelas_no(self):
        carpeta = os.path.join(self.biblioteca, "mangas", "Uno (ES)", "El último faro")
        os.makedirs(carpeta)
        with open(os.path.join(carpeta, "Capítulo 1.cbz"), "w"):
            pass
        with contextlib.closing(sqlite3.connect(os.path.join(self.datos, "revision.db"))) as db:
            db.execute("CREATE TABLE capitulo(ruta TEXT, revisado REAL)")
        self.assertEqual(["/api/Library/scan?libraryId=2&force=false"], self.escanear()[1])
        self.assertEqual(2, len(self.escanear("--forzar")[1]))

    def test_no_pide_un_escaneo_con_otro_en_marcha(self):
        """Kavita lo retrasaría 3 horas."""
        acaba, con_otro = {"1": 0, "2": 0}, []

        class Lento(Kavita):            # cada escaneo dura un segundo
            def do_GET(self):
                self.enviar([{"id": int(n), "lastScanned": str(t if t < time.time() else 0)} for n, t in acaba.items()])

            def do_POST(self):
                if "/scan" in self.path:
                    con_otro.append(any(t > time.time() for t in acaba.values()))
                    acaba[re.search(r"libraryId=(\d)", self.path)[1]] = time.time() + 1
                super().do_POST()

        lento = servir(Lento)
        self.addCleanup(lento.server_close)
        self.addCleanup(lento.shutdown)
        r, pedidos = self.escanear("--forzar", KAVITA_URL=f"http://127.0.0.1:{lento.server_port}")
        self.assertEqual(2, len(pedidos), r.stdout + r.stderr)
        self.assertEqual([False, False], con_otro)

    def test_sin_clave_no_hace_nada_y_nunca_la_escribe(self):
        self.assertEqual([], self.escanear(KAVITA_API_KEY="")[1])
        r, _ = self.escanear(KAVITA_URL="http://127.0.0.1:9")
        self.assertEqual(1, r.returncode)
        self.assertNotIn("clave-kavita", r.stdout + r.stderr)


class NormalOForzado(ConServicios):
    """Desde Kavita 0.9.2 basta con un escaneo normal, menos cuando la biblioteca no quedaría igual que con uno forzado."""

    def setUp(self):
        super().setUp()
        self.version, self.escaneos, self.acabados, self.acaba, self.catalogos = "0.9.2.0", {1: [], 2: []}, {1: 0, 2: 0}, True, None
        prueba = self

        class KavitaConVersion(Kavita):
            def do_GET(self):
                if self.path == "/api/Server/server-info-slim":
                    return self.enviar({"kavitaVersion": prueba.version}) if prueba.version else self.send_error(403)
                self.enviar([{"id": n, "lastScanned": f"escaneo {x}"} for n, x in prueba.acabados.items()])

            def do_POST(self):
                if m := re.search(r"/scan\?libraryId=(\d)&force=(\w+)", self.path):
                    prueba.escaneos[int(m[1])].append(m[2] == "true")
                    prueba.acabados[int(m[1])] += prueba.acaba
                super().do_POST()

        class Komf(Kavita):
            def do_GET(self):
                prueba.assertEqual("/api/config", self.path)
                self.enviar({"metadataProviders": prueba.catalogos}) if prueba.catalogos else self.send_error(500)

        servidores = [servir(x) for x in (KavitaConVersion, Komf)]
        for s in servidores:
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
        self.env["KAVITA_URL"], self.komf = (f"http://127.0.0.1:{s.server_port}" for s in servidores)

    def capitulo(self, fuente, n, serie="El último faro"):
        carpeta = os.path.join(self.biblioteca, "mangas", f"{fuente} (ES)", serie)
        os.makedirs(carpeta, exist_ok=True)
        ruta = os.path.join(carpeta, f"Capítulo {n}.cbz")
        with ZipFile(ruta, "w") as z:
            z.writestr("ComicInfo.xml", f"<ComicInfo><Title>Capítulo {n}</Title><Series>{serie}</Series><Number>{n}</Number></ComicInfo>")
        return ruta

    def forzados(self, veces=1, *args, **env):
        """Si se fuerza el de los mangas en cada una de esas pasadas, una hora después de la anterior y con algo cambiado en la biblioteca."""
        self.escaneos = {1: [], 2: []}
        for _ in range(veces):
            for x in ("mangas", "novelas"):
                with contextlib.suppress(FileNotFoundError):
                    os.utime(os.path.join(self.datos, f".escaneo-{x}"), (time.time() - 3600,) * 2)
            r = self.orden("kavita-escanear.py", *args, **env)
            self.assertEqual((0, ""), (r.returncode, r.stderr))
        self.assertLessEqual(set(self.escaneos[2]), {"--forzar" in args}, "a las novelas les basta siempre con el normal")
        return self.escaneos[1]

    def test_segun_la_version_de_kavita(self):
        for self.version, esperado in (("0.9.1.4", [True, True]), ("0.9.1.36", [True, True]), ("0.9.2.0", [True, False, False]), ("0.10.0.1", [True, False]), ("1.0.0.0", [True, False]),
                                       ("", [True, True]), ("la de hoy", [True, True]), ("0.9.2.0", [True, False])):
            self.assertEqual(esperado, self.forzados(len(esperado)), self.version)
        self.assertEqual([True, True], self.forzados(2, "--forzar"))
        self.assertEqual([False], self.forzados())

    def test_una_vez_por_semana_se_repasa_todo(self):
        self.assertEqual([True, False], self.forzados(2))
        marca = os.path.join(self.datos, ".escaneo-mangas")
        with open(marca, encoding="utf-8") as f:
            anterior = f.read()
        with open(marca, "w", encoding="utf-8") as f:
            f.write(anterior.replace(time.strftime("%G-%V"), "2026-01"))
        self.assertEqual([True, False], self.forzados(2))

    def test_si_el_anterior_no_llego_a_acabar(self):
        """Kavita se puede parar a medias, y las series que se quedaran sin portada no la tendrían."""
        os.rmdir(os.path.join(self.biblioteca, "novelas"))          # a los mangas no hay que esperarlos
        self.forzados()
        self.acaba = False
        self.assertEqual([False, True, True], self.forzados(3))
        self.acaba = True
        self.assertEqual([True, False], self.forzados(2))

    def test_si_cambia_que_numeros_estan_repetidos(self):
        self.capitulo("Uno", 1), self.capitulo("Uno", 2)
        self.assertEqual([True, False], self.forzados(2))
        self.capitulo("Dos", 3), self.capitulo("Dos", 1, "Otra"), os.remove(self.capitulo("Uno", 2))
        self.assertEqual([False], self.forzados(), "uno nuevo, otra serie y uno que se va")
        otro = self.capitulo("Dos", 1)
        self.assertEqual([True, False], self.forzados(2))
        os.remove(otro)
        self.assertEqual([True, False], self.forzados(2))

    def test_mientras_komf_cambie_los_textos(self):
        def catalogo(enabled=True, **textos):
            return {"enabled": enabled, "seriesMetadata": {"status": True, "summary": False, "authors": False, "genres": False} | textos}

        pone, no_pone = {"aniList": catalogo(), "mangaUpdates": catalogo(genres=True)}, {"aniList": catalogo(), "mal": catalogo(False, summary=True)}
        for self.catalogos, esperado in (({"defaultProviders": pone, "libraryProviders": {}}, [True, True]), ({"defaultProviders": no_pone, "libraryProviders": {}}, [True, False]),
                                         ({"defaultProviders": no_pone, "libraryProviders": {"2": pone}}, [False]), ({"defaultProviders": no_pone, "libraryProviders": {"1": pone}}, [True, True]),
                                         ({"defaultProviders": pone, "libraryProviders": {"1": no_pone}}, [True, False]), (None, [True, True])):
            self.assertEqual(esperado, self.forzados(len(esperado), KOMF_URL=self.komf), self.catalogos)
        self.assertEqual([True, False], self.forzados(2), "sin Komf")

    def test_si_no_se_sabe_se_fuerza_pero_se_pide(self):
        self.capitulo("Uno", 1)
        self.assertEqual([True, False], self.forzados(2))
        for archivo, roto in ((".escaneo-mangas", "{"), ("comicinfo-cache.json", "{")):
            with open(os.path.join(self.datos, archivo), "w") as f:
                f.write(roto)
            self.assertEqual([True], self.forzados(1, *(["--forzar"] if "cache" in archivo else [])), archivo)


class LoDeKomfTrasEscanear(ConServicios):
    """Con un Kavita que en cada escaneo rehace las fichas con lo que traen los archivos, menos lo bloqueado, como el de verdad."""
    ARCHIVO = {"publicationStatus": 0, "releaseYear": 2019, "tags": [], "summary": "Del archivo", "genres": [{"id": 1, "title": "Misterio"}]}
    KOMF = {"publicationStatus": 4, "releaseYear": 2003, "tags": [{"id": 5, "title": "Detective"}, {"id": 6, "title": "Crime/s"}]}
    ENLACES = "https://fuente.example/x,https://anilist.co/manga/30021"

    def setUp(self):
        super().setUp()
        self.series, self.escaneos, self.miradas, self.cambiadas, self.no_valen, self.ilegibles = {}, [], [], [], set(), set()
        self.escaneado, self.dura, self.rechaza, self.callado, self.fallos, self.mientras = 0, 0, False, False, 0, lambda: None
        prueba = self

        class KavitaQueEscanea(Kavita):
            def do_GET(self):
                if "/server-info-slim" in self.path:
                    return self.enviar({"kavitaVersion": "0.9.2.0"})
                if "/Library/libraries" in self.path:
                    if prueba.fallos:
                        prueba.fallos -= 1
                        return self.send_error(500)
                    return self.enviar([{"id": n, "lastScanned": f"escaneo {prueba.escaneado}"} for n in (1, 2)])
                n = int(self.path.split("=")[1])
                prueba.miradas.append(n)
                self.send_error(500) if n in prueba.ilegibles else self.enviar(prueba.series[n]["ficha"])

            def do_POST(self):
                cuerpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if "/Library/scan" in self.path:
                    if prueba.rechaza:
                        return self.send_error(500)
                    prueba.escaneos.append(self.path)
                    if prueba.dura is not None:         # si no, no acaba
                        threading.Timer(prueba.dura, prueba.acabar).start() if prueba.dura else prueba.acabar()
                elif "/Series/v2" in self.path:
                    if prueba.callado:
                        return self.connection.close()
                    return self.enviar([{"id": i, "name": f"Serie {i}", "created": "2026-01-02", "coverImageLocked": True} | s for i, s in prueba.series.items()])
                elif "/Series/metadata" in self.path:
                    f = json.loads(cuerpo)["seriesMetadata"]
                    if f["seriesId"] in prueba.no_valen:
                        return self.send_error(400)
                    prueba.cambiadas.append(f["seriesId"])
                    prueba.series[f["seriesId"]]["ficha"] = f
                super().do_POST()

        for nombre, manejador in (("KAVITA_URL", KavitaQueEscanea), ("KOMF_URL", Kavita)):
            s = servir(manejador)
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
            self.env[nombre] = f"http://127.0.0.1:{s.server_port}"
        os.rmdir(os.path.join(self.biblioteca, "novelas"))

    def acabar(self):
        for s in self.series.values():
            s["ficha"] |= {c: v for c, v in (self.ARCHIVO | s["archivo"]).items() if not s["ficha"][c + "Locked"]}
        self.mientras()
        self.escaneado += 1

    def pon(self, n, *bloqueados, enlaces=ENLACES, **mas):
        self.series[n] = {"libraryId": 1, "lastChapterAddedUtc": "2026-01-02", "archivo": {}, "ficha": {
            "seriesId": n, "webLinks": enlaces, **self.ARCHIVO, **(self.KOMF if enlaces == self.ENLACES else {}), **mas, **{c + "Locked": c in bloqueados for c in self.ARCHIVO}}}

    def tiene(self, n):
        return {c: self.series[n]["ficha"][c] for c in self.KOMF}

    def escanear(self, *args, **env):
        self.miradas.clear(), self.cambiadas.clear()
        self.r = self.orden("kavita-escanear.py", *(args or ["--forzar"]), **env)
        return self.r.returncode

    def pendientes(self):
        """Las bibliotecas con un escaneo pedido que aún no ha acabado."""
        with open(os.path.join(self.datos, "lo-de-komf.json"), encoding="utf-8") as f:
            return [numero for numero, p in json.load(f).items() if p["pedido"]]

    def test_sigue_lo_de_komf_y_lo_demas_es_del_archivo(self):
        self.pon(1, summary="In English", genres=[{"id": 2, "title": "Mystery"}])
        self.pon(2, enlaces="https://fuente.example/y", publicationStatus=2, tags=[{"id": 9, "title": "De un archivo que ya no está"}])
        self.pon(3, tags=[])
        for vez in (1, 2):
            self.assertEqual(0, self.escanear(), self.r.stdout + self.r.stderr)
            self.assertEqual(self.ARCHIVO | self.KOMF | {"webLinks": self.ENLACES}, {c: self.series[1]["ficha"][c] for c in (*self.ARCHIVO, "webLinks")}, f"escaneo {vez}")
            self.assertFalse(any(v for c, v in self.series[1]["ficha"].items() if c.endswith("Locked")), "bloqueado, Komf no podría cambiarlo")
            self.assertEqual([1, 3], self.cambiadas, "en la que no ha completado Komf manda el archivo")
            self.assertEqual((self.KOMF | {"tags": []}, []), (self.tiene(3), self.pendientes()))
        self.assertEqual("Escaneo forzado de mangas pedido a Kavita\nDevueltos el estado, el año y las etiquetas de Komf a 2 series\n", self.r.stdout)
        self.assertEqual(2, len(self.escaneos))

    def test_si_el_archivo_no_trae_generos_se_conservan_los_de_komf(self):
        """Como los de las novelas."""
        de_komf = [{"id": 2, "title": "Mystery"}]
        self.pon(1, genres=de_komf), self.pon(2, genres=de_komf), self.pon(3, "genres", genres=[])
        self.series[1]["archivo"] = self.series[3]["archivo"] = {"genres": []}
        for _ in range(2):
            self.escanear()
            self.assertEqual([de_komf, self.ARCHIVO["genres"], []], [self.series[n]["ficha"]["genres"] for n in (1, 2, 3)])
            self.assertEqual(self.KOMF, self.tiene(1))

    def test_uno_normal_solo_se_lo_quita_a_las_que_lee(self):
        self.pon(1), self.pon(2)
        sin_komf = {"KOMF_URL": "http://127.0.0.1:9"}
        self.escanear(**sin_komf)
        os.utime(os.path.join(self.datos, ".escaneo-mangas"), (time.time() - 3600,) * 2)
        self.mientras = lambda: self.series[2]["ficha"].update(self.KOMF)       # esta no ha cambiado
        self.escanear("--", **sin_komf)
        self.assertEqual(["true", "false"], [p.split("force=")[1] for p in self.escaneos], self.r.stdout)
        self.assertEqual(([1], self.KOMF, self.KOMF, []), (self.cambiadas, self.tiene(1), self.tiene(2), self.pendientes()))

    def test_a_las_que_tienen_capitulos_nuevos_las_completa_komf(self):
        self.pon(1)
        self.pon(2)
        self.mientras = lambda: self.series[1].update(lastChapterAddedUtc="2026-05-06")
        self.escanear()
        self.assertEqual([2], self.cambiadas, "lo de antes puede no valer: quizá ha terminado")
        self.pon(1)
        self.escanear(KOMF_URL="http://127.0.0.1:9")
        self.assertEqual([1, 2], sorted(self.cambiadas), "si no está en marcha, no las va a completar")
        self.assertEqual(self.KOMF, self.tiene(1))

    def test_lo_que_bloquea_el_usuario_no_se_toca(self):
        self.pon(1, "publicationStatus", publicationStatus=1)
        self.pon(2, "tags", tags=[{"id": 9, "title": "Mía"}])
        self.pon(3, *self.KOMF)
        self.escanear()
        self.assertEqual([self.KOMF | {"publicationStatus": 1}, self.KOMF | {"tags": [{"id": 9, "title": "Mía"}]}, self.KOMF], [self.tiene(n) for n in (1, 2, 3)])
        self.assertEqual([1, 2], sorted(self.cambiadas))

    def test_si_komf_la_completa_mientras_tanto_vale_lo_ultimo(self):
        nuevo = {"publicationStatus": 0, "releaseYear": 2004, "tags": [{"id": 7, "title": "Otra"}]}
        recuperada = self.KOMF | {"tags": []}                                   # la 2 ya lo había perdido, y los catálogos no le dan etiquetas
        self.pon(1), self.pon(2, **{c: self.ARCHIVO[c] for c in self.KOMF})
        self.mientras = lambda: (self.series[1]["ficha"].update(nuevo), self.series[2]["ficha"].update(recuperada))
        self.escanear()
        self.assertEqual((nuevo, recuperada, []), (self.tiene(1), self.tiene(2), self.cambiadas))

    def test_si_se_corta_a_medias_se_sigue_en_la_proxima_pasada(self):
        self.pon(1)
        self.dura = 3
        with self.assertRaises(subprocess.TimeoutExpired):
            subprocess.run([sys.executable, "kavita-escanear.py"], cwd=APP, env=self.env, capture_output=True, timeout=2)
        self.assertEqual((1, 0, self.KOMF), (len(self.escaneos), self.escaneado, self.tiene(1)))
        while not self.escaneado:
            time.sleep(0.1)
        self.assertEqual(0, self.tiene(1)["publicationStatus"])
        self.escanear("--")
        self.assertEqual((1, self.KOMF, []), (len(self.escaneos), self.tiene(1), self.pendientes()), self.r.stdout + self.r.stderr)

    def test_tambien_tras_los_que_se_piden_desde_kavita(self):
        self.pon(1), self.pon(2), self.pon(3)
        self.escanear()
        self.escanear("--")
        self.assertEqual(([], ""), (self.miradas, self.r.stdout), "no ha habido otro")
        self.series[2]["ficha"]["webLinks"] = "https://anilist.co/manga/99"     # en Komf se ha corregido qué obra es
        self.acabar()
        self.escanear("--")
        self.assertEqual((self.KOMF, [1, 3], 1), (self.tiene(1), self.cambiadas, len(self.escaneos)), "lo apuntado de la otra ya no vale")
        self.series[1]["ficha"] |= self.ARCHIVO                                 # hay otro a medias justo cuando toca pedir uno
        self.escanear()
        self.assertEqual((self.KOMF, 2), (self.tiene(1), len(self.escaneos)))

    def test_si_no_acaba_a_tiempo_se_sigue_en_las_proximas_sin_dejar_de_escanear(self):
        """Kavita se puede haber reiniciado a medias, y ese ya no acabaría nunca."""
        self.pon(1), self.pon(2)
        self.dura = None
        with mock.patch.dict(os.environ, self.env), contextlib.redirect_stdout(io.StringIO()):
            m = modulo("kavita-escanear.py")
            m.ESPERA = 0

            def pasada(*args):
                with mock.patch.object(sys, "argv", ["kavita-escanear.py", *args]):
                    return m.main(), len(self.escaneos), self.pendientes()
            self.assertEqual((0, 1, ["1"]), pasada("--forzar"))
            self.series[1]["ficha"] |= self.ARCHIVO                             # ya ha pasado por esta
            self.assertEqual((0, 1, ["1"]), pasada())
            self.assertEqual(self.KOMF, self.tiene(1))
            self.assertEqual((0, 2, ["1"]), pasada("--forzar"))
            self.acabar()
            self.assertEqual((0, 2, []), pasada())
        self.assertEqual((self.KOMF, self.KOMF), (self.tiene(1), self.tiene(2)))

    def test_lo_primero_son_los_capitulos_nuevos(self):
        """Pase lo que pase con las fichas, el escaneo se pide."""
        self.pon(1, enlaces="https://fuente.example/x")
        self.dura = None
        self.assertEqual((0, 1), (self.escanear(), len(self.escaneos)), "sin nada de Komf no se espera")
        self.pon(1)
        self.callado = True
        self.assertEqual((0, 2), (self.escanear(), len(self.escaneos)), self.r.stdout)
        self.assertIn("No se ha podido apuntar", self.r.stdout)
        self.callado, self.dura = False, 0
        for roto in ("{", "7", '["1"]', '{"1": {"series": {}}}', '{"1": null}'):
            with open(os.path.join(self.datos, "lo-de-komf.json"), "w") as f:
                f.write(roto)
            antes = len(self.escaneos)
            self.assertEqual((0, antes + 1, []), (self.escanear(), len(self.escaneos), self.pendientes()), (roto, self.r.stdout + self.r.stderr))

    def test_si_kavita_no_lo_acepta_no_cambia_nada(self):
        self.pon(1)
        self.rechaza = True
        self.assertEqual(1, self.escanear())
        self.rechaza = False
        self.assertEqual(0, self.escanear())
        self.assertEqual((1, self.KOMF, []), (len(self.escaneos), self.tiene(1), self.pendientes()))

    def test_si_kavita_no_contesta_no_es_que_haya_acabado(self):
        self.pon(1)
        self.mientras = lambda: setattr(self, "fallos", 1)
        self.escanear()
        self.assertEqual((self.KOMF, []), (self.tiene(1), self.pendientes()))

    def test_una_que_kavita_no_acepta_no_deja_sin_lo_suyo_a_las_demas(self):
        for n in (1, 2, 3, 4):
            self.pon(n)
        self.no_valen, self.ilegibles = {2}, {3}
        self.assertEqual(0, self.escanear())
        self.assertEqual(([1, 4], []), (self.cambiadas, self.pendientes()))
        self.assertIn("Kavita no ha aceptado la ficha de Serie 2", self.r.stdout)

    def test_si_kavita_deja_de_responder_se_vuelve_a_intentar(self):
        self.pon(1)
        self.mientras = lambda: setattr(self, "callado", True)
        self.assertEqual(0, self.escanear())
        self.assertIn("No se ha podido devolver", self.r.stdout)
        self.assertEqual((0, ["1"]), (self.series[1]["ficha"]["publicationStatus"], self.pendientes()))
        self.callado, self.mientras = False, lambda: None
        self.escanear("--")
        self.assertEqual((1, self.KOMF, []), (len(self.escaneos), self.tiene(1), self.pendientes()), self.r.stdout)


def fichas_con_catalogos():
    """kavita-fichas de verdad, menos lo que contestan los catálogos."""
    f, hay = modulo("kavita-fichas.py"), Catalogos()
    hay.media(30021, "DEATH NOTE", año=2003, etiquetas=[("Detective", 96)])
    if "--caidos" not in sys.argv:
        f.cat.pedir = hay.pedir
    f.SIN_IMAGEN = hashlib.md5(b"no hay").hexdigest()
    sys.exit(f.main())


class FichasDeKomf(ConServicios):
    PROGRAMA = "-c", "import test_buscador; test_buscador.fichas_con_catalogos()"

    def setUp(self):
        super().setUp()
        self.series, self.pedidas, self.miradas, self.codigo = {}, [], [], 200
        self.imagenes, self.buscadas, self.mientras, self.no_valen = {}, [], lambda: None, set()
        prueba = self

        class KavitaConSeries(Kavita):
            def do_GET(self):
                if m := re.fullmatch(r"/api/Series/(\d+)", self.path):
                    return self.enviar({"id": int(m[1]), "coverImageLocked": bool(prueba.series[int(m[1])]["portada"])})
                n = int(re.fullmatch(r"/api/Series/metadata\?seriesId=(\d+)", self.path)[1])
                prueba.miradas.append(n)
                self.enviar(prueba.series[n]["ficha"])

            def do_POST(self):
                cuerpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if m := re.fullmatch(r"/api/Series/v2\?PageNumber=(\d+)&PageSize=(\d+)", self.path):
                    sin_etiquetas = json.loads(cuerpo)["statements"]
                    prueba.assertIn(sin_etiquetas, ([], [{"field": 6, "comparison": 16, "value": ""}]))
                    n, t = int(m[1]), int(m[2])
                    return self.enviar([{"id": i, "name": f"Serie {i}", "libraryId": s["biblioteca"], "created": s["creada"], "coverImageLocked": bool(s["portada"]), "lastChapterAddedUtc": s["capitulo"]}
                                        for i, s in sorted(prueba.series.items()) if not (sin_etiquetas and s["ficha"]["tags"])][(n - 1) * t:n * t])
                if self.path == "/api/Series/metadata":
                    f = json.loads(cuerpo)["seriesMetadata"]
                    prueba.series[f["seriesId"]]["ficha"] = f
                if self.path == "/api/Upload/series":
                    p = json.loads(cuerpo)
                    if p["id"] in prueba.no_valen:
                        return self.send_error(400)
                    prueba.assertTrue(p["lockCover"], "sin bloquear, el siguiente escaneo la quitaría")
                    prueba.series[p["id"]]["portada"] = base64.b64decode(p["url"]).decode()
                super().do_POST()

        class Komf(Kavita):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                prueba.assertEqual("/api/kavita/metadata/series-cover", url.path)
                cual = dict(urllib.parse.parse_qsl(url.query))
                prueba.buscadas.append((cual["libraryId"], cual["provider"], cual["providerSeriesId"]))
                prueba.mientras()
                imagen = prueba.imagenes.get(prueba.buscadas[-1][1:])
                if imagen is None:
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Length", str(len(imagen)))
                self.end_headers()
                self.wfile.write(imagen)

            def do_POST(self):
                prueba.pedidas.append(self.path)
                if prueba.codigo != 200:
                    return self.send_error(prueba.codigo)
                self.enviar({"jobId": "1"})

        for nombre, manejador in (("KAVITA_URL", KavitaConSeries), ("KOMF_URL", Komf)):
            s = servir(manejador)
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
            self.env[nombre] = f"http://127.0.0.1:{s.server_port}"

    def pon(self, *ids, biblioteca=1, portada=False, enlaces="", creada="2026-01-02T10:00:00", etiquetas=(), **mas):
        self.series |= {i: dict(biblioteca=biblioteca, portada=portada, creada=creada, capitulo="ayer", ficha={
            "seriesId": i, "webLinks": enlaces, "tags": [{"id": 3, "title": t} for t in etiquetas], "publicationStatus": 0, "releaseYear": 2019, "summary": "Del archivo",
            "genres": [], "tagsLocked": False, "publicationStatusLocked": False, "releaseYearLocked": False, "genresLocked": False} | mas) for i in ids}

    def pasada(self, *args, horas=0, **env):
        """Las series que se piden a Komf en una pasada, [horas] después de la anterior."""
        ruta = os.path.join(self.datos, "fichas.json")
        if horas:
            with open(ruta, encoding="utf-8") as f:
                hay = json.load(f)
            with open(ruta, "w", encoding="utf-8") as f:
                json.dump({c: [n, t - horas * 3600] for c, (n, t) in hay.items()}, f)
        self.pedidas.clear()
        self.r = self.orden(*self.PROGRAMA, *args, **env)
        return [int(p.rsplit("/", 1)[1]) for p in self.pedidas]

    def test_pide_las_que_faltan_y_solo_esas(self):
        self.pon(1, portada=True, etiquetas=("Una",))
        self.pon(2, enlaces="https://fuente.example/x,https://www.mangaupdates.com/series/abc", portada=True, etiquetas=("Una",))
        self.pon(3, enlaces="https://fuente.example/x")     # la dirección de la fuente, no de un catálogo
        self.pon(4, biblioteca=2)
        self.pon(5, biblioteca=7)
        self.assertEqual([], self.pasada(), "si acaban de llegar, las está haciendo Komf")
        self.assertEqual([3, 4], self.pasada())
        self.assertEqual(["/api/kavita/metadata/match/library/1/series/3", "/api/kavita/metadata/match/library/2/series/4"], self.pedidas)
        self.assertEqual("Fichas pedidas a Komf: Serie 3, Serie 4\n", self.r.stdout, self.r.stderr)
        self.series[3]["portada"] = True
        self.assertEqual([[], [4], [], [4], []], [self.pasada(horas=h) for h in (0, 1, 1, 24, 999)], "a la que no encuentra, tres veces en total")
        self.assertEqual((0, 0), (self.miradas.count(1), self.miradas.count(2)), "las que ya la tienen no se miran")
        self.series[4]["capitulo"] = "hoy"
        self.assertEqual([[], [4]], [self.pasada(), self.pasada()], "con un capítulo nuevo se vuelve a empezar")

    def test_si_kavita_se_instala_de_cero_se_vuelven_a_pedir(self):
        self.pon(1)
        self.assertEqual([[], [1], [], [1], []], [self.pasada(horas=h) for h in (0, 0, 0, 1, 1)])
        self.pon(1, creada="2026-05-06T10:00:00")
        self.assertEqual([[], [1]], [self.pasada(), self.pasada()])

    def test_van_unas_pocas_cada_vez(self):
        self.pon(*range(1, 131))
        self.assertEqual([], self.pasada())
        self.assertEqual([list(range(1, 21)), list(range(21, 41))], [self.pasada(), self.pasada()])
        self.assertIn("Serie 21, Serie 22, Serie 23, Serie 24, Serie 25 y 15 más", self.r.stdout)
        self.assertEqual(list(range(1, 131)), self.pasada("--forzar"), "ahora, todas")
        self.series.clear()
        self.assertEqual([], self.pasada("--forzar"))
        self.assertIn("no falta nada", self.r.stdout)

    def test_si_komf_falla_no_cuenta(self):
        self.pon(1)
        self.pasada()
        self.codigo = 500
        self.assertEqual([[1], [1]], [self.pasada(), self.pasada()])
        self.assertIn("No se ha podido pedir la ficha de Serie 1", self.r.stdout)
        self.codigo = 200
        self.assertEqual([[1], []], [self.pasada(), self.pasada()])

    def test_si_komf_no_hace_mas_que_fallar_se_deja_para_otra_vez(self):
        self.pon(*range(1, 51))
        self.pasada()
        self.codigo = 500
        self.assertEqual([[1, 2, 3]] * 2, [self.pasada(), self.pasada("--forzar")])

    def test_no_van_dos_a_la_vez(self):
        self.pon(1)
        self.pasada()
        with open(os.path.join(self.datos, ".fichas.lock"), "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual([], self.pasada())
        self.assertEqual([1], self.pasada())

    def test_sin_komf_o_sin_clave_no_hace_nada(self):
        self.pon(1)
        for env in ({"KOMF_URL": "http://127.0.0.1:9"}, {"KOMF_URL": "http://no-existe.invalid:8085"}, {"KAVITA_API_KEY": ""}):
            self.assertEqual([], self.pasada(**env))
            self.assertEqual((0, "", ""), (self.r.returncode, self.r.stdout, self.r.stderr), env)
            self.assertEqual([], self.pasada("--forzar", **env))
            self.assertRegex(self.r.stdout, "^(Komf no está en marcha|Falta KAVITA_API_KEY)", "si se pide a mano, se dice por qué no hace nada")
        self.assertFalse(os.path.exists(os.path.join(self.datos, "fichas.json")))
        self.pasada(KAVITA_URL="http://127.0.0.1:9")
        self.assertEqual(1, self.r.returncode)
        self.assertNotIn("clave-kavita", self.r.stdout + self.r.stderr)

    PERDIDA = dict(portada=True, enlaces="https://fuente.example/x,https://anilist.co/manga/30021")

    def test_las_que_perdieron_lo_de_komf_lo_recuperan_de_los_catalogos(self):
        self.pon(1, **self.PERDIDA)
        self.pon(2, **self.PERDIDA, etiquetas=("Una",))
        self.pon(3, portada=True)                                               # esa portada la ha puesto el usuario
        antes = {n: dict(s["ficha"]) for n, s in self.series.items()}
        self.assertEqual([[], []], [self.pasada(), self.pasada()], "Komf pondría también su portada")
        self.assertEqual(antes[1] | {"publicationStatus": 4, "releaseYear": 2003, "tags": [{"id": 0, "title": "Detective"}]}, self.series[1]["ficha"])
        self.assertEqual((antes[2], antes[3]), (self.series[2]["ficha"], self.series[3]["ficha"]))
        self.assertEqual("Fichas que recuperan el estado, el año y las etiquetas: Serie 1\n", self.r.stdout, self.r.stderr)
        self.miradas.clear()
        self.assertEqual(([], "", []), (self.pasada(), self.r.stdout, self.miradas))
        self.pon(1, **self.PERDIDA, publicationStatus=1, publicationStatusLocked=True)
        self.pon(*range(4, 30), **self.PERDIDA)
        self.pasada("--forzar")
        self.assertEqual((1, 2003), (self.series[1]["ficha"]["publicationStatus"], self.series[1]["ficha"]["releaseYear"]), "el estado lo ha puesto el usuario")
        self.assertEqual({4}, {self.series[n]["ficha"]["publicationStatus"] for n in range(4, 30)})
        self.pasada()
        self.pon(*range(4, 30), **self.PERDIDA)
        hechas = [self.pasada() or sum(self.series[n]["ficha"]["publicationStatus"] == 4 for n in range(4, 30)) for _ in range(3)]
        self.assertEqual([0, 20, 26], hechas, "van unas pocas cada vez")

    def test_si_los_catalogos_no_responden_se_recuperan_mas_tarde(self):
        self.pon(1, **self.PERDIDA)
        self.pasada()
        for _ in range(2):
            self.pasada("--caidos")
            self.assertIn("No se ha podido pedir la ficha de Serie 1", self.r.stdout)
        self.pasada()
        self.assertEqual(4, self.series[1]["ficha"]["publicationStatus"], self.r.stdout + self.r.stderr)

    def test_si_esta_apuntado_lo_que_tenian_no_hace_falta_preguntar(self):
        suyo = {"publicationStatus": 3, "releaseYear": 1999, "tags": [{"id": 8, "title": "La mía"}]}
        self.pon(1, 2, 3, **self.PERDIDA)
        self.pon(4, **self.PERDIDA, publicationStatus=3, publicationStatusLocked=True)
        with open(os.path.join(self.datos, "lo-de-komf.json"), "w", encoding="utf-8") as f:
            json.dump({"1": {"escaneo": "x", "pedido": False, "series": {
                f"{n} 2026-01-02T10:00:00": suyo | {"capitulo": "ayer", "webLinks": self.PERDIDA["enlaces"]} | mas for n, mas in (
                    (1, {}), (2, {"capitulo": "anteayer"}), (3, {"webLinks": "https://anilist.co/manga/9"}), (4, {"releaseYear": 2019, "tags": []}))}}}, f)
        self.pasada()
        self.pasada()
        quedan = [(f["publicationStatus"], f["releaseYear"], f["tags"][0]["title"]) for f in (s["ficha"] for s in self.series.values())]
        self.assertEqual((3, 1999, "La mía"), quedan[0])
        self.assertEqual([(4, 2003, "Detective")] * 2, quedan[1:3], "con capítulos nuevos puede haber terminado, y con otros enlaces es que era otra obra")
        self.assertEqual((3, 2003, "Detective"), quedan[3], "con el estado bloqueado, lo demás se apuntó cuando ya lo había perdido")

    def test_lo_que_no_dicen_los_catalogos_se_queda_como_esta(self):
        self.pon(1, portada=True, enlaces="https://myanimelist.net/manga/21", publicationStatus=4)
        antes = dict(self.series[1]["ficha"])
        self.assertEqual([[]] * 3, [self.pasada(), self.pasada(), self.pasada("--forzar")])
        self.assertEqual(antes, self.series[1]["ficha"])

    def test_si_cambia_mientras_se_pregunta_vale_lo_ultimo(self):
        self.pon(1, 2, **self.PERDIDA)

        def como_komf(enlaces):
            self.series[1]["ficha"] |= {"tags": [{"id": 9, "title": "De Komf"}]}
            self.series[2]["ficha"] |= {"publicationStatus": 1, "publicationStatusLocked": True}
            return {"publicationStatus": 4, "tags": [{"id": 0, "title": "Detective"}]}
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, "argv", ["kavita-fichas.py", "--forzar"]), contextlib.redirect_stdout(io.StringIO()):
            m = modulo("kavita-fichas.py")
            with mock.patch.object(m.cat, "como_komf", como_komf):
                m.main()
        self.assertEqual([(0, "De Komf"), (1, "Detective")], [(s["ficha"]["publicationStatus"], s["ficha"]["tags"][0]["title"]) for s in self.series.values()])

    def test_la_que_pierde_las_etiquetas_despues_se_vuelve_a_mirar(self):
        """Sin la portada, que le ha quitado el usuario, y con lo demás: no le faltaba nada."""
        self.pon(1, **self.PERDIDA, etiquetas=("Una",))
        self.pasada()
        self.series[1]["portada"] = False
        self.assertEqual([[], [], []], [self.pasada(), self.pasada(), self.pasada()])
        self.assertEqual([1], self.miradas)
        self.pon(1, **self.PERDIDA | dict(portada=False))
        self.assertEqual([[], []], [self.pasada(), self.pasada()])
        self.assertEqual(4, self.series[1]["ficha"]["publicationStatus"])


    COMPLETADA = dict(enlaces="https://www.mangaupdates.com/series/hw02d5o,https://anilist.co/manga/30021", etiquetas=("Una",))

    def portadas(self):
        return [s["portada"] for s in self.series.values()]

    def test_pone_la_portada_de_komf_a_las_que_no_tienen(self):
        self.imagenes = {("MANGA_UPDATES", str(int("hw02d5o", 36))): b"de MangaUpdates", ("ANILIST", "30021"): b"de AniList"}
        self.pon(1, **self.COMPLETADA)
        self.pon(2, **self.COMPLETADA, portada="del usuario")
        self.pon(3, biblioteca=2, enlaces="https://anilist.co/manga/30021", etiquetas=("Una",))
        self.pon(4, enlaces="https://fuente.example/x")
        self.assertEqual([], self.pasada(), "la tienen ya: no hay que esperar a la próxima")
        self.assertEqual(["de MangaUpdates", "del usuario", "de AniList", False], self.portadas(), self.r.stdout + self.r.stderr)
        self.assertEqual([("1", "MANGA_UPDATES", str(int("hw02d5o", 36))), ("2", "ANILIST", "30021")], self.buscadas)
        self.assertEqual("Portadas de Komf puestas: Serie 1, Serie 3\n", self.r.stdout)
        self.series[1]["portada"] = "otra del usuario"
        self.assertEqual([4], self.pasada("--forzar"))
        self.assertEqual(["otra del usuario", "del usuario", "de AniList", False], self.portadas())
        self.assertEqual(2, len(self.buscadas))

    def test_si_se_le_quita_la_portada_no_se_pone_otra(self):
        self.imagenes = {("ANILIST", "30021"): b"de AniList"}
        self.pon(1, **self.PERDIDA | dict(portada=False), etiquetas=("Una",))
        self.pon(2, **self.PERDIDA | dict(portada="del usuario"), etiquetas=("Una",))
        self.pasada()
        self.assertEqual(["de AniList", "del usuario"], self.portadas())
        for s in self.series.values():
            s["portada"] = False
        self.pasada(), self.pasada(horas=999), self.pasada("--forzar")
        for s in self.series.values():
            s["capitulo"] = "hoy"
        self.pasada()
        for s in self.series.values():                                          # un escaneo a medias les ha quitado las etiquetas
            s["ficha"]["tags"] = []
        self.pasada(), self.pasada()
        self.assertEqual([4, 4], [s["ficha"]["publicationStatus"] for s in self.series.values()])
        self.pasada()
        self.assertEqual([False, False], self.portadas())

    def test_si_un_catalogo_no_tiene_portada_vale_la_del_siguiente(self):
        self.pon(1, **self.COMPLETADA)
        cuantas = []
        for horas in (0, 0, 1, 24, 999):
            self.buscadas.clear(), self.pasada(horas=horas)
            cuantas.append(len(self.buscadas))
        self.assertEqual(([2, 0, 2, 2, 0], ""), (cuantas, self.r.stdout), "si no la hay en ninguno, tres veces en total")
        self.imagenes = {("ANILIST", "30021"): b"no hay"}
        self.series[1]["capitulo"] = "hoy"
        self.pasada()
        self.assertEqual((2, [False]), (len(self.buscadas), self.portadas()), "con un capítulo nuevo se vuelve a probar, pero esa no es una portada")
        self.imagenes = {("ANILIST", "30021"): b"de AniList", ("MANGA_UPDATES", str(int("hw02d5o", 36))): b""}
        self.pasada(horas=1)
        self.assertEqual(["de AniList"], self.portadas())

    def test_si_el_usuario_pone_una_mientras_se_busca_vale_la_suya(self):
        self.imagenes = {("ANILIST", "30021"): b"de AniList"}
        self.pon(1, **self.COMPLETADA)
        self.mientras = lambda: self.series[1].update(portada="del usuario")
        self.pasada()
        self.assertEqual((["del usuario"], ""), (self.portadas(), self.r.stdout))

    def test_una_portada_que_kavita_no_acepta_no_deja_sin_la_suya_a_las_demas(self):
        self.imagenes = {("ANILIST", "30021"): b"de AniList"}
        self.pon(*range(1, 6), **self.COMPLETADA)
        self.no_valen = {1, 2, 3, 4}
        self.pasada()
        self.assertEqual([False] * 4 + ["de AniList"], self.portadas())
        self.assertIn("Kavita no ha aceptado la portada de Serie 4", self.r.stdout)
        self.assertEqual("", self.pasada() or self.r.stdout, "se vuelve a probar a la hora")

    def test_si_la_ha_completado_pero_sin_etiquetas_tambien_lleva_portada(self):
        self.imagenes = {("ANILIST", "30021"): b"de AniList"}
        self.pon(1, enlaces="https://anilist.co/manga/30021")
        self.pasada()
        self.assertEqual([False], self.portadas(), "puede que se esté escaneando")
        self.pasada()
        self.assertEqual((["de AniList"], 4), (self.portadas(), self.series[1]["ficha"]["publicationStatus"]))


class Tareas(ConServicios):
    def setUp(self):
        super().setUp()
        self.m = modulo("tareas.py")

    def test_todas_terminan_bien_aunque_no_haya_nada(self):
        for nombre, orden, *_ in self.m.TAREAS:
            r = self.orden(*orden)
            self.assertEqual((0, ""), (r.returncode, r.stderr), (nombre, r.stdout))

    def test_cada_cuanto_o_a_una_hora(self):
        def a_las(*hora):
            return mock.patch.object(self.m.time, "localtime", lambda: time.struct_time((2026, 1, 2, *hora, 4, 2, 0)))
        self.assertEqual((200, 15), (self.m.hasta(300, 100), self.m.hasta(300, 9000)))
        with a_las(4, 39, 30):
            self.assertEqual(30, self.m.hasta("04:40"))
        with a_las(4, 40, 0):
            self.assertEqual(24 * 3600, self.m.hasta("04:40"))
        with a_las(23, 0, 0):
            self.assertEqual(5 * 3600 + 40 * 60, self.m.hasta("04:40"))

    def test_una_lenta_no_hace_esperar_a_las_demas(self):
        fin, rapida = threading.Event(), threading.Event()
        self.addCleanup(fin.set)
        with mock.patch.multiple(self.m, TAREAS=[("lenta", [], 0, 300), ("rápida", [], 0.1, 300)], hacer=lambda n, _: fin.wait(20) if n == "lenta" else rapida.set()), \
                contextlib.redirect_stdout(io.StringIO()):
            threading.Thread(target=self.m.main, daemon=True).start()
            self.assertTrue(rapida.wait(5))


class Capitulos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = modulo("manga-add.py")

    def test_numeros_absurdos(self):
        buenos, malos = capitulos(1, [1, 2, 3]), capitulos(2, [1, 2, 100001])
        self.assertEqual({202}, self.m.numeros_erroneos([buenos, malos]))

    def test_sin_censura_gana_y_recupera_su_numero(self):
        c = capitulos(1, [7, 7.2])
        c[1]["name"] = "Capítulo 7.2: Capítulo 7 (Sin Censura)"
        self.assertEqual([101], [x["id"] for x in self.m.unicos(self.m.marcar_sin_censura(c))])

    def test_parecido_sin_tildes_ni_signos(self):
        self.assertEqual(1.0, self.m.parecido("¡El Último Faro!", "el ultimo faro"))


if __name__ == "__main__":
    unittest.main()
