"""python3 -m unittest"""
import http.client, json, os, re, sys, tempfile, threading, time, unittest, urllib.parse
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import registro as R

DIA = 86_400_000
T0 = 20_000 * DIA + 10 * 3_600_000
CLAVE = "una-clave-de-prueba-larga"


def cap(n, leido=True, pagina=20, clave=None, en=None, tomo=None):
    return {"key": clave or f"c{n}", "title": f"Capítulo {n}", "number": float(n), "volume": tomo, "read": leido, "page": pagina, "pages": 20, "readAt": en}


def serie(caps, cuando=T0, **mas):
    return {"key": "kavita/1/5", "title": "Makotadas", "kind": "MANGA", "source": "Kavita", "publication": "ONGOING", "adult": False, "status": None, "score": 0,
            "startedOn": None, "finishedOn": None, "total": 31, "changedAt": cuando, "links": {}, "chapters": caps} | mas


class Base(unittest.TestCase):
    def setUp(self):
        self.carpeta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.r = R.Registro(os.path.join(self.carpeta.name, "registro.db"))
        self.addCleanup(lambda: (self.r.db.close(), self.carpeta.cleanup()))

    def avances(self):
        return [(a["tipo"], a["detalle"]) for a in self.r.consulta("SELECT * FROM avance ORDER BY id")]


class Registrar(Base):
    def test_la_primera_vez_es_un_solo_apunte(self):
        self.assertEqual(self.r.recibir([serie([cap(1), cap(2)])]), 1)
        self.assertEqual(self.avances(), [("alta", "2 de 31 capítulos ya leídos")])

    def test_apunta_lo_que_cambia_y_nada_mas(self):
        self.r.recibir([serie([cap(1)])])
        self.assertEqual(self.r.recibir([serie([cap(1)], T0 + 1)]), 0)
        self.r.recibir([serie([cap(1), cap(2, en=T0 + 5)], T0 + 9, status="READING", score=8, startedOn="2026-12-27")])
        self.assertEqual(self.avances()[1:], [("leido", "Capítulo 2"), ("estado", "Leyendo"), ("nota", "8 de 10"), ("empezada", "2026-12-27")])
        self.assertEqual(self.r.consulta("SELECT cuando FROM avance WHERE tipo='leido'")[0][0], T0 + 5)
        self.r.recibir([serie([cap(1)], T0 + 20, status="READING", score=8, startedOn="2026-12-27")])
        self.assertEqual(self.avances()[-1], ("desmarcado", "Capítulo 2"))

    def test_de_un_capitulo_a_medias_solo_queda_lo_ultimo_de_cada_dia(self):
        self.r.recibir([serie([])])
        for i, p in enumerate((3, 7, 12)):
            self.r.recibir([serie([cap(1, False, p)], T0 + 10 + i)])
        self.r.recibir([serie([cap(1, False, 15)], T0 + DIA)])
        self.assertEqual([d for t, d in self.avances() if t == "pagina"], ["Capítulo 1: página 12 de 20", "Capítulo 1: página 15 de 20"])

    def test_lo_que_llega_tarde_no_deshace_nada(self):
        self.r.recibir([serie([cap(1), cap(2)], T0 + 100)])
        self.assertEqual(self.r.recibir([serie([cap(1)], T0)]), 0)
        self.assertEqual(self.r.consulta("SELECT leidos FROM serie")[0][0], 2)

    def test_un_capitulo_que_cambia_de_clave_es_el_mismo(self):
        self.r.recibir([serie([cap(1), cap(2, tomo=1.0)])])
        self.assertEqual(self.r.recibir([serie([cap(1, clave="nuevo"), cap(2, clave="otro", tomo=1.0)], T0 + 1)]), 0)

    def test_o_entran_todas_o_ninguna(self):
        with self.assertRaises(R.Mal):
            self.r.recibir([serie([cap(1)]), serie([cap(1)]) | {"key": "x", "score": "8"}])
        self.assertEqual(len(self.r.consulta("SELECT * FROM serie")), 0)

    def test_el_csv_no_lleva_formulas(self):
        self.r.recibir([serie([]) | {"title": "=1+1"}])
        self.assertIn("'=1+1", R.csv_avances(self.r))


class Servicio(Base):
    proxy = None

    def setUp(self):
        super().setUp()
        self.s = ThreadingHTTPServer(("127.0.0.1", 0), R.servicio(self.r, CLAVE, self.proxy, R.Portadas(self.carpeta.name)))
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.s.shutdown(), self.s.server_close()))

    def pide(self, metodo, ruta, cuerpo=None, **cab):
        c = http.client.HTTPConnection("127.0.0.1", self.s.server_port, timeout=10)
        c.request(metodo, ruta, cuerpo, {k.replace("_", "-"): v for k, v in cab.items()})
        r = c.getresponse()
        texto = r.read().decode(errors="replace")
        c.close()
        return r.status, texto, r.headers

    def app(self, metodo, ruta, o=None, clave=CLAVE):
        return self.pide(metodo, ruta, None if o is None else json.dumps(o), Authorization="Bearer " + clave)

    def test_la_app_envia_y_se_puede_recuperar_todo(self):
        self.assertIn(R.NOMBRE, self.app("GET", "/api/ping")[1])
        codigo, texto, _ = self.app("POST", "/api/series", {"series": [serie([cap(1)])]})
        self.assertEqual((codigo, json.loads(texto)), (200, {"nombre": R.NOMBRE, "avances": 1}))
        s = json.loads(self.app("GET", "/api/series")[1])["series"][0]
        self.assertEqual((s["titulo"], len(s["capitulos"]), len(s["avances"])), ("Makotadas", 1, 1))

    def test_entiende_lo_que_envia_la_app(self):
        # El mismo archivo lo comprueba RegistryTest en la app.
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ejemplo.json"), encoding="utf-8") as f:
            self.assertEqual(self.app("POST", "/api/series", json.load(f))[0], 200)
        self.assertEqual(self.avances(), [("alta", "1 de 3 capítulos ya leídos")])

    def test_lo_que_no_se_entiende_se_rechaza(self):
        for o in ({}, {"series": 3}, {"series": [{}]}, {"series": [serie([{"key": "a"}])]}):
            self.assertEqual(self.app("POST", "/api/series", o)[0], 400, o)
        self.assertEqual(self.pide("POST", "/api/series", "{", Authorization="Bearer " + CLAVE)[0], 400)

    def galleta(self):
        return self.pide("POST", "/entrar", "clave=" + CLAVE)[2]["Set-Cookie"].split(";")[0]

    def test_la_lista_se_reparte_por_estado(self):
        a_medias, nada = cap(1, leido=False, pagina=4), []
        for clave, mas in {"kavita/1/1": dict(chapters=[cap(1)], total=9), "kavita/1/2": dict(chapters=[cap(1)], total=1, publication="COMPLETED"), "kavita/1/3": dict(chapters=[cap(1)], total=1),
                           "kavita/1/4": dict(chapters=nada), "kavita/1/6": dict(chapters=[a_medias]), "kavita/1/7": dict(chapters=[cap(1)], status="PLAN_TO_READ")}.items():
            self.r.recibir([serie([]) | mas | {"key": clave, "title": "Serie " + clave[-1]}])
        g = self.galleta()
        ve = lambda q: [n for n in "123467" if f'data-titulo="serie {n}"' in self.pide("GET", "/" + q, Cookie=g)[1]]
        self.assertEqual(ve(""), list("123467"))
        self.assertEqual(ve("?estado=READING"), ["1", "3", "6"], "al día de una que sigue saliendo no es haberla completado")
        self.assertEqual(ve("?estado=COMPLETED"), ["2"])
        self.assertEqual(ve("?estado=PLAN_TO_READ"), ["4", "7"], "lo elegido en Hondana manda")
        self.assertEqual(ve("?estado=<script>"), list("123467"))
        en_grande = lambda: re.findall(r'<li class=g data-titulo="([^"]+)"', self.pide("GET", "/", Cookie=g)[1])
        self.assertEqual(en_grande(), ["serie 1"])
        self.r.recibir([serie([cap(1)], T0 + 9, key="kavita/1/9", title="Serie 9", adult=True)])
        self.assertEqual(en_grande(), ["serie 1"], "una +18 saldría difuminada")

    def test_las_portadas_piden_sesion_y_no_salen_de_su_carpeta(self):
        for nombre, datos in {"series5.webp": b"RIFF0000WEBPx", "registro.webp": b"RIFF0000WEBPx", "suwayomi77": b"\xff\xd8\xffx", "suwayomi78": b"<script>"}.items():
            with open(os.path.join(self.carpeta.name, nombre), "wb") as f:
                f.write(datos)
        self.r.recibir([serie([cap(1)], adult=True)])
        self.assertEqual(self.pide("GET", "/portada?c=kavita%2F1%2F5")[0], 303)
        g = self.galleta()
        codigo, texto, cab = self.pide("GET", "/portada?c=kavita%2F1%2F5", Cookie=g)
        self.assertEqual((codigo, texto, cab["Content-Type"]), (200, "RIFF0000WEBPx", "image/webp"))
        self.assertEqual(self.pide("GET", "/portada?c=suwayomi%2F77", Cookie=g)[2]["Content-Type"], "image/jpeg")
        self.assertEqual(cab.get_all("Cache-Control"), ["private, max-age=2592000, immutable"])
        for mala in ("kavita/1/6", "suwayomi/5", "suwayomi/78", "../suwayomi/77", "kavita/../registro", "kavita/1/..%2f5", "kavita/1/²", "", "5"):
            self.assertEqual(self.pide("GET", "/portada?" + urllib.parse.urlencode({"c": mala}), Cookie=g)[0], 404, mala)
        self.assertIn('class="port p18"', self.pide("GET", "/", Cookie=g)[1], "las +18 salen difuminadas")

    def test_la_portada_es_la_del_tomo_por_el_que_se_va(self):
        def imagen(nombre):
            with open(os.path.join(self.carpeta.name, nombre), "wb") as f:
                f.write(b"RIFF0000WEBP" + nombre.encode())
        for nombre in ("series5.webp", "kavita5-t1", "kavita5-t2", "series6.webp", "v30_c301.webp", "v31_c311.webp"):
            imagen(nombre)
        g = self.galleta()

        def sale(clave):
            directa = self.pide("GET", "/portada?" + urllib.parse.urlencode({"c": clave}), Cookie=g)[1][12:]
            for pagina in ("/", "/historial", "/serie?" + urllib.parse.urlencode({"c": clave})):
                self.assertIn("v=" + directa + ".", self.pide("GET", pagina, Cookie=g)[1], pagina)      # si no cambiara la dirección, el navegador enseñaría la de antes
            return directa

        self.r.recibir([serie([cap(1)])])
        self.assertEqual(sale("kavita/1/5"), "series5.webp", "aún no se sabe qué lleva cada tomo")
        with open(os.path.join(self.carpeta.name, "kavita5.json"), "w") as f:
            json.dump({"desde": [[1, 1], [6, 2], [11, 3]]}, f)
        self.assertEqual(sale("kavita/1/5"), "kavita5-t1")
        self.r.recibir([serie([cap(0, leido=False, pagina=2)], T0 + 1)])
        self.assertEqual(sale("kavita/1/5"), "kavita5-t1", "el prólogo")
        self.r.recibir([serie([cap(1), cap(2), cap(7), cap(8, leido=False, pagina=3)], T0 + DIA)])
        self.assertEqual(sale("kavita/1/5"), "kavita5-t2")
        self.r.recibir([serie([cap(1, leido=False, pagina=3), cap(7)], T0 + DIA + 1)])
        self.assertEqual(sale("kavita/1/5"), "kavita5-t2", "aunque se haya vuelto a abrir uno de antes")
        self.r.recibir([serie([cap(1), cap(12)], T0 + 2 * DIA)])
        self.assertEqual(sale("kavita/1/5"), "series5.webp", "la del tercero no está")

        def tomo(n, clave, **mas):
            return cap(-100000, clave=clave, tomo=n, **mas)
        self.r.recibir([serie([tomo(1.0, "30/301"), tomo(2.0, "31/311", leido=False, pagina=4)], key="kavita/1/6")])
        self.assertEqual(sale("kavita/1/6"), "v31_c311.webp", "tomos enteros: la de Kavita")
        self.r.recibir([serie([tomo(1.0, "../registro")], T0 + DIA, key="kavita/1/6")])
        self.assertEqual(sale("kavita/1/6"), "series6.webp")

    def test_con_un_kavita_recien_instalado_sale_la_del_capitulo(self):
        """Guarda las portadas en PNG, y la de la serie solo existe si se le ha puesto una propia."""
        def imagen(nombre):
            with open(os.path.join(self.carpeta.name, nombre), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n" + nombre.encode())
        imagen("v1_c2.png")
        self.r.recibir([serie([cap(1, clave="1/1"), cap(2, clave="1/2", leido=False, pagina=5)])])
        g = self.galleta()
        codigo, texto, cab = self.pide("GET", "/portada?c=kavita%2F1%2F5", Cookie=g)
        self.assertEqual((codigo, texto[-9:], cab["Content-Type"]), (200, "v1_c2.png", "image/png"))
        imagen("series5.png")
        self.assertEqual(self.pide("GET", "/portada?c=kavita%2F1%2F5", Cookie=g)[1][-11:], "series5.png", "la propia de la serie va antes")

    def test_lo_leido_de_una_sentada_va_junto(self):
        self.r.recibir([serie([cap(1)])])
        self.r.recibir([serie([cap(n) for n in (1, 2, 3, 4)], T0 + 5)])
        g = self.galleta()
        self.r.recibir([serie([], key="kavita/1/8")])
        self.assertIn("Entró en el registro sin nada leído", self.pide("GET", "/serie?c=kavita%2F1%2F8", Cookie=g)[1])
        for ruta in ("/historial?mes=" + time.strftime("%Y-%m", time.localtime(T0 / 1000)), "/serie?c=kavita%2F1%2F5"):
            self.assertIn("Leíste del 2 al 4", self.pide("GET", ruta, Cookie=g)[1], ruta)
        self.r.recibir([serie([], T0 + 9)])
        self.assertIn("Desmarcaste 4 capítulos", self.pide("GET", "/historial", Cookie=g)[1])

    def test_el_historial_va_por_meses(self):
        t = lambda *f: int(time.mktime((*f, 12, 0, 0, 0, 0, -1)) * 1000)
        self.r.recibir([serie([], t(2025, 11, 3))])
        self.r.recibir([serie([cap(n, en=t(2025, 11, 30)) for n in range(1, 13)], t(2025, 11, 30))])
        self.r.recibir([serie([cap(n) for n in range(1, 13)] + [cap(13, en=t(2026, 1, 2))], t(2026, 1, 2))])
        g = self.galleta()
        ve = lambda mes: self.pide("GET", "/historial" + (f"?mes={urllib.parse.quote(mes)}" if mes else ""), Cookie=g)[1]
        for mes in ("", "2026-01", "2026-13", "2099-01", "x", "٢٠٢٥-11"):
            self.assertIn("Enero de 2026", ve(mes), mes)
        self.assertIn('data-g="2 de enero: 1 capítulo"', ve(""))
        self.assertIn('href="/historial?mes=2025-12" aria-label="Mes anterior"', ve(""))
        self.assertNotIn("Mes siguiente", ve(""))
        self.assertIn("Ningún capítulo terminado este mes", ve("2025-12"))
        noviembre = ve("1999-01")
        self.assertIn("Noviembre de 2025", noviembre)
        self.assertIn('class="v3" href="#d30" data-g="30 de noviembre: 12 capítulos"', noviembre)
        self.assertIn('id="d30"', noviembre)
        self.assertNotIn("Mes anterior", noviembre)

    def test_un_titulo_no_puede_meter_codigo(self):
        malo = '"><script>alert(1)</script>'
        self.r.recibir([serie([cap(1) | {"title": malo}], title=malo, source=malo, startedOn=malo, kind=malo, publication=malo, status=malo, links={"mal": 1, malo: 2})])
        self.r.recibir([serie([cap(1) | {"title": malo}, cap(2) | {"title": malo}], T0 + 5, title=malo, source=malo, startedOn=malo + "x", status=malo)])
        g = self.galleta()
        for ruta in ("/", "/historial", "/serie?c=kavita%2F1%2F5"):
            self.assertNotIn("<script>alert", self.pide("GET", ruta, Cookie=g)[1], ruta)

    def test_sin_clave_no_se_ve_nada(self):
        for ruta in ("/", "/historial", "/exportar.json", "/exportar.csv", "/serie?c=x"):
            codigo, texto, cab = self.pide("GET", ruta)
            self.assertEqual((codigo, texto, cab["Location"]), (303, "", "/entrar"), ruta)
        self.assertEqual(self.pide("GET", "/api/series")[0], 401)
        falsa = "9999999999." + "0" * 64
        self.assertEqual(self.pide("GET", "/", Cookie="sesion=" + falsa)[0], 303)

    def test_tras_varios_intentos_malos_se_bloquea(self):
        self.assertEqual([self.app("GET", "/api/ping", clave="mala")[0] for _ in range(R.MAX_FALLOS + 1)], [401] * R.MAX_FALLOS + [429])
        self.assertEqual(self.app("GET", "/api/ping")[0], 429)

    def test_se_entra_con_la_clave_y_se_ve_lo_leido(self):
        self.r.recibir([serie([cap(1)], title='<script>alert("x")</script>', links={"mangaupdates": 66577264547, "mal": 7})])
        self.assertEqual(self.pide("POST", "/entrar", "clave=mala")[0], 401)
        codigo, _, cab = self.pide("POST", "/entrar", "clave=" + CLAVE)
        self.assertEqual(codigo, 303)
        self.assertIn("HttpOnly; SameSite=Strict", cab["Set-Cookie"])
        galleta = cab["Set-Cookie"].split(";")[0]
        for ruta in ("/", "/historial", "/serie?c=kavita%2F1%2F5"):
            codigo, texto, _ = self.pide("GET", ruta, Cookie=galleta)
            self.assertEqual(codigo, 200)
            self.assertNotIn("<script>alert", texto)
        self.assertIn("mangaupdates.com/series/ul2du3n", texto)
        self.assertEqual(self.pide("GET", "/serie?c=nada", Cookie=galleta)[0], 404)
        self.assertEqual(json.loads(self.pide("GET", "/exportar.json", Cookie=galleta)[1])["nombre"], R.NOMBRE)


class DetrasDelProxy(Servicio):
    proxy = "127.0.0.1"

    def test_cada_direccion_se_bloquea_por_su_cuenta(self):
        for _ in range(R.MAX_FALLOS):
            self.pide("GET", "/api/ping", Authorization="Bearer mala", X_Real_IP="10.0.0.1")
        self.assertEqual(self.pide("GET", "/api/ping", Authorization="Bearer " + CLAVE, X_Real_IP="10.0.0.1")[0], 429)
        self.assertEqual(self.pide("GET", "/api/ping", Authorization="Bearer " + CLAVE, X_Real_IP="10.0.0.2")[0], 200)

    def test_tambien_si_el_proxy_solo_envia_x_forwarded_for(self):
        """Es lo que hace Caddy."""
        for _ in range(R.MAX_FALLOS):
            self.pide("GET", "/api/ping", Authorization="Bearer mala", X_Forwarded_For="10.0.0.1")
        self.assertEqual(self.pide("GET", "/api/ping", Authorization="Bearer " + CLAVE, X_Forwarded_For="10.0.0.1")[0], 429)
        self.assertEqual(self.pide("GET", "/api/ping", Authorization="Bearer " + CLAVE, X_Forwarded_For="10.0.0.2")[0], 200)


if __name__ == "__main__":
    unittest.main()
