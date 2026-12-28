"""Pruebas del buscador contra un Suwayomi y un Kavita de mentira, sin red: python3 -m unittest

La de «ContratoConHondana» lee las páginas igual que la app (FinderPages, en MangaFinder.kt). Si falla, la app tampoco las entendería.
"""
import http.client, importlib.util, json, os, re, socket, subprocess, sys, tempfile, threading, time, unittest, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP = os.path.dirname(os.path.realpath(__file__))


def capitulos(manga, numeros):
    return [{"id": manga * 100 + i, "chapterNumber": n, "name": f"Capítulo {n}", "scanlator": "", "isDownloaded": False} for i, n in enumerate(numeros)]


class Suwayomi(BaseHTTPRequestHandler):
    """Tres fuentes: una de España con dos capítulos, otra latinoamericana con cuatro y otra en inglés, que no cuenta."""
    MANGAS = {"111": {"id": 7, "title": "El último faro", "thumbnailUrl": "/portada"}, "222": {"id": 8, "title": "El Ultimo Faro", "thumbnailUrl": None}}
    CAPS = {7: capitulos(7, [1, 2]), 8: capitulos(8, [1, 2, 3, 4])}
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

    def do_POST(self):
        self.pedidos.append((self.path, self.headers.get("Authorization")))
        datos = json.dumps({"token": "jwt"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)


def servir(manejador):
    s = ThreadingHTTPServer(("127.0.0.1", 0), manejador)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ConServicios(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.datos, self.biblioteca = (os.path.join(self.tmp.name, x) for x in ("datos", "biblioteca"))
        for x in (self.datos, os.path.join(self.biblioteca, "mangas"), os.path.join(self.biblioteca, "novelas")):
            os.makedirs(x)
        self.suwayomi, self.kavita = servir(Suwayomi), servir(Kavita)
        self.addCleanup(self.suwayomi.server_close)
        self.addCleanup(self.kavita.server_close)
        Suwayomi.encolados.clear(), Suwayomi.entradas.clear(), Kavita.pedidos.clear()
        self.puerto = puerto_libre()
        self.env = {**os.environ, "BUSCADOR_DATOS": self.datos, "BIBLIOTECA": self.biblioteca, "BUSCADOR_PUERTO": str(self.puerto),
                    "BUSCADOR_USUARIO": "lector", "BUSCADOR_CLAVE": "una-clave-larga", "SUWAYOMI_USUARIO": "suwa", "SUWAYOMI_CLAVE": "yomi",
                    "SUWAYOMI_URL": f"http://127.0.0.1:{self.suwayomi.server_port}", "KAVITA_URL": f"http://127.0.0.1:{self.kavita.server_port}",
                    "KAVITA_API_KEY": "clave-kavita", "FUENTES_ESPANA": "111", "PYTHONIOENCODING": "utf-8",
                    "https_proxy": "http://127.0.0.1:9", "TELEGRAM_TOKEN": "", "TELEGRAM_CHAT": "", "NOVELAS_FUENTES": ""}

    def orden(self, *args, **env):
        return subprocess.run([sys.executable, *args], cwd=APP, env={**self.env, **env}, capture_output=True, text=True, encoding="utf-8", timeout=60)


class ContratoConHondana(ConServicios):
    def setUp(self):
        super().setUp()
        self.web = subprocess.Popen([sys.executable, "manga-web.py"], cwd=APP, env=self.env, stdout=subprocess.DEVNULL)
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
        espana = next(f for f in fichas if 'class="chip es"' in f)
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
        with open(os.path.join(self.datos, "series.json"), encoding="utf-8") as f:
            serie = json.load(f)["series"][0]
        self.assertEqual((["Uno ES"], ["Dos"]), ([m["fuente"] for m in serie["espana"]], [m["fuente"] for m in serie["latam"]]))
        self.assertEqual({700, 701, 802, 803}, set(Suwayomi.encolados), "el 1 y el 2 de España, y el 3 y el 4 de relleno")
        self.assertEqual((["suwa"], ["yomi"]), (Suwayomi.entradas[0]["user"], Suwayomi.entradas[0]["pass"]))

        self.assertEqual(303, self.pedir("POST", "/novela_anadir", titulo="Una novela")[0].status)
        t = self.esperar("/trabajo")
        self.assertIn("error", re.search(r'class="estado-t">(.*?)</div>', t, re.S)[1])
        self.assertIn("NOVELAS_FUENTES", t)

    def test_la_sesion_funciona_por_http_y_va_cifrada_por_https(self):
        self.assertNotIn("Secure", self.entrar().headers["Set-Cookie"])
        self.assertIn("Secure", self.entrar({"X-Forwarded-Proto": "https"}).headers["Set-Cookie"])

    def test_bloquea_tras_cinco_claves_malas(self):
        self.assertEqual([401] * 5 + [429], [self.entrar(clave="mala").status for _ in range(6)])
        self.assertEqual(429, self.entrar().status)

    def test_no_acepta_formularios_de_otra_pagina(self):
        self.assertEqual(403, self.pedir("POST", "/login", {"Origin": "https://otra.example"}, username="lector", password="una-clave-larga")[0].status)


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

    def test_sin_clave_no_hace_nada_y_nunca_la_escribe(self):
        self.assertEqual([], self.escanear(KAVITA_API_KEY="")[1])
        r, _ = self.escanear(KAVITA_URL="http://127.0.0.1:9")
        self.assertEqual(1, r.returncode)
        self.assertNotIn("clave-kavita", r.stdout + r.stderr)


class Capitulos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("BUSCADOR_DATOS", tempfile.gettempdir())
        spec = importlib.util.spec_from_file_location("manga_add", os.path.join(APP, "manga-add.py"))
        cls.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.m)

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
