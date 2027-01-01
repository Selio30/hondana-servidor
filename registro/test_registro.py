"""python3 -m unittest"""
import http.client, itertools, json, os, re, sys, tempfile, threading, time, unittest, urllib.parse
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

    def test_si_la_fuente_corrige_la_numeracion_son_los_mismos(self):
        leidos = {n: cap(n, clave=str(40 + n), en=T0 + n) for n in (1, 2, 3)}
        self.r.recibir([serie(list(leidos.values()))])
        ahora = [leidos[n] | {"number": n - 1.0, "title": f"Capítulo {n - 1}"} for n in leidos]
        self.assertEqual(self.r.recibir([serie(ahora, T0 + 9)]), 0)
        self.r.recibir([serie(ahora + [cap(3, clave="44", en=T0 + DIA)], T0 + DIA)])
        self.assertEqual(self.avances()[1:], [("leido", "Capítulo 3")])

    def test_dos_que_se_llaman_igual_son_dos(self):
        """En otra biblioteca, o de otra fuente, y aunque no se sepa cuándo se leyó ninguna."""
        una = serie([cap(1), cap(2)], title="Berserk", key="kavita/1/5", status="READING")
        for otra in (una | {"chapters": [cap(n, clave=f"x{n}") for n in (1, 2, 3)]}, una | {"chapters": [], "status": "PLAN_TO_READ"}, una | {"changedAt": T0 - 9}):
            with self.subTest(otra):
                self.r.db.executescript("DELETE FROM avance; DELETE FROM capitulo; DELETE FROM serie;")
                self.r.recibir([una, otra | {"key": "kavita/3/9"}])
                self.r.recibir([una | {"changedAt": T0 + 5}])
                self.assertEqual([(s["clave"], s["leidos"]) for s in self.r.consulta("SELECT * FROM serie ORDER BY clave")], [("kavita/1/5", 2), ("kavita/3/9", sum(c["read"] for c in otra["chapters"]))])

    def test_corregirle_el_titulo_no_la_hace_otra(self):
        """Ni a la vez que se desmarca algo, se sigue leyendo o se cambian sus archivos."""
        self.r.recibir([serie([cap(1), cap(2, en=T0 + 1), cap(3, leido=False, pagina=4, en=T0 + 2)])])
        self.r.recibir([serie([cap(1, clave="otra"), cap(3, en=T0 + 9)], T0 + 9, title="¡Makotadas!")])
        self.assertEqual([s["titulo"] for s in self.r.consulta("SELECT * FROM serie")], ["¡Makotadas!"])
        self.assertEqual(self.avances()[1:], [("leido", "Capítulo 3"), ("desmarcado", "Capítulo 2")])

    def test_ni_ponerle_el_de_otra(self):
        otras = [{"key": "suwayomi/1", "source": "Suwayomi"}, {"key": "kavita/2/1", "kind": "LIGHT_NOVEL"}, {"key": "kavita/3/9"}]
        for otra in otras:
            with self.subTest(otra):
                self.r.db.executescript("DELETE FROM avance; DELETE FROM capitulo; DELETE FROM serie;")
                self.r.recibir([serie([cap(1), cap(2, en=T0 - 5)]), serie([cap(7)], title="Berserk") | otra])
                # En la misma fuente tiene que seguir llegando todo lo que se había leído. En otra, da igual.
                caps = [cap(1), cap(2, en=T0 - 5), cap(3)] if otra == otras[2] else [cap(3)]
                self.r.recibir([serie(caps, T0 + 9, title="Berserk")])
                self.assertEqual({s["clave"]: s["leidos"] for s in self.r.consulta("SELECT * FROM serie")}, {"kavita/1/5": len(caps), otra["key"]: 1})

    def test_sustituir_un_archivo_no_cambia_nada_mas(self):
        una, otra = serie([cap(1, en=T0 + 1), cap(2, en=T0 + 2)]), serie([cap(1, en=T0 + 3)], key="kavita/1/6", title="Azul")
        self.r.recibir([una, otra])
        self.assertEqual(self.r.recibir([una | {"chapters": [cap(1, clave="c9", en=T0 + 1), cap(2, en=T0 + 2)], "changedAt": T0 + 9}]), 0)
        self.r.recibir([otra | {"title": "Azul marino", "changedAt": T0 + 9}])
        self.assertEqual([s["titulo"] for s in self.r.consulta("SELECT * FROM serie ORDER BY clave")], ["Makotadas", "Azul marino"])

    def test_o_entran_todas_o_ninguna(self):
        with self.assertRaises(R.Mal):
            self.r.recibir([serie([cap(1)]), serie([cap(1)]) | {"key": "x", "score": "8"}])
        self.assertEqual(len(self.r.consulta("SELECT * FROM serie")), 0)

    def test_el_csv_no_lleva_formulas(self):
        self.r.recibir([serie([]) | {"title": "=1+1"}])
        self.assertIn("'=1+1", R.csv_avances(self.r))


class KavitaDeCero(Base):
    """Reparte otra vez los números de las series y de los capítulos, y el de una puede ser ahora el de otra."""

    def obra(self, numero, titulo, caps, cuando=T0, primera=1, **mas):
        """[caps]: {número: cómo está}. [primera]: el número que le da Kavita a su capítulo 1; a los demás, los siguientes."""
        return serie([cap(n, clave=f"{numero}/{primera + n - 1}", **c) for n, c in caps.items()], cuando, key=f"kavita/1/{numero}", title=titulo) | mas

    def titulos(self):
        return {s["clave"]: s["titulo"] for s in self.r.consulta("SELECT * FROM serie ORDER BY clave")}

    def historial(self, clave):
        """[(tipo, detalle, el número del capítulo al que señala)]"""
        return [(a["tipo"], a["detalle"], a["numero"]) for a in self.r.consulta(R.AVANCES + " WHERE a.serie=? ORDER BY a.cuando, a.id", clave)]

    def test_cada_obra_sigue_con_lo_suyo(self):
        """Lo que pasó de verdad: cambian de número, y en el de «Yotsuba to!» entra otra que aún no se había leído."""
        yotsuba = {1: dict(en=T0 + 1), 2: dict(leido=False, pagina=5, en=T0 + 2)}
        self.r.recibir([self.obra(2, "Yotsuba to!", {1: yotsuba[1]}, primera=15)])
        self.r.recibir([self.obra(2, "Yotsuba to!", yotsuba, T0 + 2, primera=15), self.obra(3, "Shingeki no Kyojin", {1: {}}, T0 + 2, primera=19)])
        antes = self.historial("kavita/1/2")
        self.assertEqual(self.r.recibir([self.obra(3, "Shingeki no Kyojin", {1: {}}, T0 + DIA, primera=20), self.obra(1, "Yotsuba to!", yotsuba, T0 + DIA, primera=13)]), 0, "no se ha leído nada nuevo")
        self.assertEqual(self.r.recibir([self.obra(2, "Before the fall", {3: dict(en=T0 + DIA + 5)}, T0 + DIA + 5, primera=17)]), 1)
        self.assertEqual(self.titulos(), {"kavita/1/1": "Yotsuba to!", "kavita/1/2": "Before the fall", "kavita/1/3": "Shingeki no Kyojin"})
        self.assertEqual(self.historial("kavita/1/1"), antes)

    def test_aunque_se_cambien_el_numero_entre_ellas(self):
        obras = {"Azul": {1: dict(en=T0 + 1)}, "Blanco": {}, "Cian": {1: {}, 2: {}}, "Dorado": {4: dict(leido=False, pagina=3)}}
        for nuevos in list(itertools.permutations(range(1, 5)))[1:]:       # menos la primera, en la que cada una conserva el suyo
            for orden in (1, -1):
                with self.subTest(nuevos=nuevos, orden=orden):
                    self.r.db.executescript("DELETE FROM avance; DELETE FROM capitulo; DELETE FROM serie; DELETE FROM reparto;")
                    self.r.recibir([self.obra(n, t, c, primera=10 * n) for n, (t, c) in enumerate(obras.items(), 1)])
                    lote = [self.obra(n, t, c, T0 + 9, primera=10 * n + 1) for n, (t, c) in zip(nuevos, obras.items())][::orden]
                    self.assertEqual(self.r.recibir(lote), 0)
                    self.assertEqual(self.titulos(), {f"kavita/1/{n}": t for n, t in sorted(zip(nuevos, obras))})
                    self.assertEqual([len(self.historial(c)) for c in self.titulos()], [1] * 4)

    def test_la_que_ya_no_esta_se_conserva_sin_numero(self):
        self.r.recibir([self.obra(1, "Azul", {1: dict(en=T0 + 1), 2: {}}), self.obra(2, "Blanco", {1: dict(en=T0 + 2)}), self.obra(3, "Cian", {}, status="PLAN_TO_READ")])
        self.r.recibir([self.obra(1, "Blanco", {1: dict(en=T0 + 2)}, T0 + DIA, primera=30)])
        self.r.recibir([self.obra(3, "Dorado", {1: dict(en=T0 + DIA)}, T0 + DIA)])
        self.assertEqual(self.titulos(), {"kavita/1/1": "Blanco", "kavita/1/3": "Dorado", "~kavita/1/1": "Azul", "~kavita/1/3": "Cian"})
        for n in (1, 3):
            with open(os.path.join(self.carpeta.name, f"series{n}.webp"), "wb") as f:
                f.write(b"RIFF0000WEBPx")
        p = R.Portadas(self.carpeta.name)
        self.assertEqual([bool(p.ruta(c)) for c in self.titulos()], [True, True, False, False], "la portada de ese número es la de otra")
        self.assertIn("Azul", R.vista_series(self.r, p))
        self.assertIn("Entró en el registro con 2 de 31", R.vista_serie(self.r, p, "~kavita/1/1"))
        # Vuelven a estar en Kavita
        self.r.recibir([self.obra(8, "Azul", {1: dict(en=T0 + 1), 2: {}, 3: dict(en=T0 + 2 * DIA)}, T0 + 2 * DIA, primera=40), self.obra(9, "Cian", {1: dict(en=T0 + 2 * DIA)}, T0 + 2 * DIA)])
        self.assertEqual(self.titulos(), {"kavita/1/1": "Blanco", "kavita/1/3": "Dorado", "kavita/1/8": "Azul", "kavita/1/9": "Cian"})
        self.assertEqual(self.historial("kavita/1/8"), [("alta", "2 de 31 capítulos ya leídos", None), ("leido", "Capítulo 3", 3)])

    def test_los_capitulos_tambien_cambian_de_clave(self):
        """Ahora cada uno tiene la que tenía el siguiente: el historial tiene que seguir hablando de los mismos."""
        leidos = {n: dict(en=T0 + n) for n in (1, 2, 3)}
        self.r.recibir([self.obra(5, "Azul", {}, primera=19)])
        self.r.recibir([self.obra(5, "Azul", leidos | {4: dict(en=T0 + 4)}, T0 + 5, primera=19)])
        self.r.recibir([self.obra(5, "Azul", leidos, T0 + 6, primera=19)])
        self.assertEqual(self.r.recibir([self.obra(5, "Azul", leidos, T0 + 9, primera=20)]), 0)
        apuntes = [("alta", "Sin nada leído", None)] + [("leido", f"Capítulo {n}", n) for n in (1, 2, 3)] + [("leido", "Capítulo 4", None), ("desmarcado", "Capítulo 4", None)]
        self.assertEqual(self.historial("kavita/1/5"), apuntes)
        # Otra vez de cero, y a la vez se desmarca el 1
        self.r.recibir([self.obra(5, "Azul", {n: leidos[n] for n in (2, 3)}, T0 + 12, primera=21)])
        self.assertEqual(self.historial("kavita/1/5"), [(t, d, None if d == "Capítulo 1" else n) for t, d, n in apuntes] + [("desmarcado", "Capítulo 1", None)])

    def test_basta_con_que_se_note_en_una_del_envio(self):
        """«Blanco» pasa a un número libre y no se sabe cuándo se leyó: sola, no se sabría si es otra que se llama igual."""
        self.r.recibir([self.obra(1, "Azul", {1: dict(en=T0 + 1)}), self.obra(2, "Blanco", {1: {}}), self.obra(3, "Cian", {1: dict(en=T0 + 3)})])
        self.r.recibir([self.obra(7, "Blanco", {1: {}}, T0 + DIA, primera=50), self.obra(1, "Cian", {1: dict(en=T0 + 3)}, T0 + DIA, primera=60)])
        self.assertEqual(self.titulos(), {"kavita/1/1": "Cian", "kavita/1/7": "Blanco", "~kavita/1/1": "Azul"})
        # Y solo en esa fuente
        self.r.recibir([self.obra(1, "Azul", {}, T0 + DIA) | {"key": "suwayomi/4", "source": "Suwayomi"}])
        self.r.recibir([self.obra(1, "Azul, otra vez", {}, T0 + DIA + 1) | {"key": "suwayomi/4", "source": "Suwayomi"}])
        self.assertEqual(self.titulos()["suwayomi/4"], "Azul, otra vez")

    def test_las_que_se_llaman_igual(self):
        """Mandan las horas de lectura y, si no las hay, la biblioteca."""
        uno, tres = {1: dict(en=T0 + 1)}, {1: dict(en=T0 + 3)}
        for fechas in (True, False):
            with self.subTest(fechas=fechas):
                self.r.db.executescript("DELETE FROM avance; DELETE FROM capitulo; DELETE FROM serie; DELETE FROM reparto;")
                a, b = (uno, tres) if fechas else ({1: {}}, {1: {}})
                self.r.recibir([self.obra(1, "Berserk", a, score=1), self.obra(2, "Berserk", b, score=3) | {"key": "kavita/3/2"}, self.obra(5, "Azul", {1: dict(en=T0 + 5)})])
                self.r.recibir([self.obra(5, "Berserk", a, T0 + DIA, primera=90, score=1), self.obra(1, "Azul", {1: dict(en=T0 + 5)}, T0 + DIA, primera=80), self.obra(2, "Berserk", b, T0 + DIA, primera=70, score=3) | {"key": "kavita/3/8"}])
                self.assertEqual({s["clave"]: (s["titulo"], s["nota"]) for s in self.r.consulta("SELECT * FROM serie")}, {"kavita/1/1": ("Azul", 0), "kavita/1/5": ("Berserk", 1), "kavita/3/8": ("Berserk", 3)})
                self.assertEqual({a["tipo"] for a in self.r.consulta("SELECT * FROM avance")}, {"alta"})

    def test_en_la_primera_serie_coinciden_hasta_las_claves(self):
        """Los capítulos de la número 1 son el 1, el 2…: que lleguen esas claves no quiere decir que sea la de antes."""
        for azul, blanco in (({}, dict(en=T0 + 2)), (dict(en=T0 + 1), {})):
            with self.subTest(azul=azul):
                self.r.db.executescript("DELETE FROM avance; DELETE FROM capitulo; DELETE FROM serie; DELETE FROM reparto;")
                self.r.recibir([self.obra(1, "Azul", {1: azul}), self.obra(2, "Blanco", {1: blanco}, primera=9)])
                self.r.recibir([self.obra(1, "Blanco", {1: blanco}, T0 + DIA)])
                self.assertEqual(self.titulos(), {"kavita/1/1": "Blanco", "~kavita/1/1": "Azul"})

    def test_cada_movil_sabe_cuando_leyo_lo_suyo(self):
        """Lo leído en el otro le llega sin hora. La de cada cosa queda en el historial."""
        self.r.recibir([self.obra(1, "Azul", {})])
        self.r.recibir([self.obra(1, "Azul", {1: dict(en=T0 + 1)}, T0 + 1)])
        self.r.recibir([self.obra(1, "Azul", {1: {}, 2: dict(en=T0 + 2)}, T0 + 2)])
        self.assertEqual(self.r.recibir([self.obra(4, "Azul", {1: dict(en=T0 + 1), 2: {}}, T0 + DIA, primera=30)]), 0)
        self.assertEqual(self.historial("kavita/1/4"), [("alta", "Sin nada leído", None), ("leido", "Capítulo 1", 1), ("leido", "Capítulo 2", 2)])
        # Lo que envió el otro antes de saberlo, y llega ahora
        self.assertEqual(self.r.recibir([self.obra(1, "Azul", {1: {}, 2: dict(en=T0 + 2)}, T0 + 3)]), 0)
        self.assertEqual(self.titulos(), {"kavita/1/4": "Azul"})
        self.r.recibir([self.obra(1, "Blanco", {1: {}}, T0 + 2 * DIA, primera=50)])
        self.assertEqual(self.r.recibir([self.obra(1, "Azul", {1: {}, 2: dict(en=T0 + 2), 3: {}}, T0 + DIA + 5)]), 0)
        self.r.recibir([self.obra(4, "Azul marino", {1: dict(en=T0 + 1), 2: {}}, T0 + 3 * DIA, primera=30)])
        self.assertEqual(self.titulos(), {"kavita/1/1": "Blanco", "kavita/1/4": "Azul marino"})

    def test_un_movil_que_aun_no_lo_sabe_no_mezcla_nada(self):
        azul, blanco = {1: dict(en=T0 + 1)}, {1: dict(en=T0 + 2)}
        self.r.recibir([self.obra(1, "Azul", azul), self.obra(2, "Blanco", blanco)])
        self.r.recibir([self.obra(1, "Blanco", blanco, T0 + DIA, primera=10), self.obra(2, "Azul", azul, T0 + DIA, primera=20)])
        self.assertEqual(self.r.recibir([self.obra(1, "Azul", azul, T0 + 5)]), 0, "llega tarde")
        self.assertEqual(self.titulos(), {"kavita/1/1": "Blanco", "kavita/1/2": "Azul"})
        for dia, lo_sabe in ((2, False), (3, True), (4, False), (5, True)):
            azul[dia] = dict(en=T0 + dia * DIA)
            self.assertEqual(self.r.recibir([self.obra(1 + lo_sabe, "Azul", azul, T0 + dia * DIA, primera=10 + 10 * lo_sabe)]), 1)
        self.r.recibir([self.obra(1, "Blanco", blanco, T0 + 6 * DIA, primera=10)])
        self.assertEqual(self.titulos(), {"kavita/1/1": "Blanco", "kavita/1/2": "Azul"})
        self.assertEqual([len(self.historial(c)) for c in self.titulos()], [1, 5])

    def test_los_especiales_y_las_claves_repetidas(self):
        """Los especiales no tienen número, y hay fuentes que dan dos veces el mismo capítulo."""
        especiales = lambda a, b: [cap(-100000, clave=a, tomo=100000.0) | {"title": "Navidad"}, cap(-100000, leido=False, pagina=3, clave=b, tomo=100000.0) | {"title": "Verano"}]
        self.r.recibir([self.obra(1, "Azul", {1: dict(en=T0 + 1)}), self.obra(2, "Blanco", {}) | {"chapters": especiales("2/5", "2/6") + [cap(7, clave="2/7"), cap(7, clave="2/8")]}])
        self.assertEqual(self.r.recibir([self.obra(2, "Azul", {1: dict(en=T0 + 1)}, T0 + 9, primera=30), self.obra(1, "Blanco", {}, T0 + 9) | {"chapters": especiales("1/6", "1/5")[::-1] + [cap(7, clave="1/8") | {"title": "Capítulo 7: El final"}] * 2}]), 0)
        self.assertEqual({c["clave"]: c["titulo"] for c in self.r.consulta("SELECT * FROM capitulo WHERE serie='kavita/1/1'")}, {"1/5": "Verano", "1/6": "Navidad", "1/8": "Capítulo 7: El final"})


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
