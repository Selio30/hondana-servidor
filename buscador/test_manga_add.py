"""Pruebas de manga-add.py por dentro, sin red: qué capítulo se elige de cada número, cómo se reconoce una obra y qué se guarda."""
import contextlib, importlib.util, io, json, os, shutil, tempfile, threading, time, types, unittest
from unittest import mock

APP = os.path.dirname(os.path.realpath(__file__))


def cargar(archivo, datos, **entorno):
    """Un programa del buscador como módulo, con sus datos y su biblioteca en [datos]. La única fuente de España es la 111."""
    with mock.patch.dict(os.environ, {"BUSCADOR_DATOS": datos, "BIBLIOTECA": datos, "FUENTES_ESPANA": "111", "TELEGRAM_TOKEN": "", "TELEGRAM_CHAT": "", **entorno}):
        spec = importlib.util.spec_from_file_location(archivo.removesuffix(".py").replace("-", "_"), os.path.join(APP, archivo))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    return m


def escrita(texto, letra=40, por_linea=7):
    """Una página con ese texto."""
    from PIL import Image, ImageDraw, ImageFont
    im, palabras = Image.new("L", (1000, 1420), 255), texto.split()
    for i in range(0, len(palabras), por_linea):
        ImageDraw.Draw(im).text((60, 100 + i // por_linea * letra * 1.5), " ".join(palabras[i:i + por_linea]), fill=0, font=ImageFont.load_default(size=letra))
    f = io.BytesIO()
    im.save(f, "PNG")
    return f.getvalue()


def setUpModule():
    global b
    datos = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(datos.cleanup)
    os.mkdir(os.path.join(datos.name, "mangas"))
    b = cargar("manga-add.py", datos.name)


ES, L1, L2 = {"id": 1, "titulo": "A", "fuente": "Uno ES"}, {"id": 2, "titulo": "A", "fuente": "Dos"}, {"id": 3, "titulo": "A", "fuente": "Tres"}


def cap(i, n, bajado=False, nombre=None, grupo=None):
    return {"id": i, "chapterNumber": float(n), "name": nombre or f"Capítulo {n}", "scanlator": grupo, "isDownloaded": bajado}


class Caso(unittest.TestCase):
    def cambiar(self, **cosas):
        """Cambia esas funciones de manga-add mientras dura la prueba."""
        for nombre, valor in cosas.items():
            p = mock.patch.object(b, nombre, valor)
            p.start()
            self.addCleanup(p.stop)

    def callado(self, funcion, *args, **mas):
        """El resultado y lo que ha escrito."""
        with contextlib.redirect_stdout(io.StringIO()) as f:
            return funcion(*args, **mas), f.getvalue()


class Plan(Caso):
    def plan(self, caps, **mas):
        self.cambiar(capitulos=lambda i, refrescar=True: [dict(c) for c in caps.get(i, [])])
        d, x = b.plan_serie({"titulo": "A", "espana": [ES], "latam": [L1, L2]} | mas)
        return {c["chapterNumber"]: c["id"] for c, _ in d}, {c["id"] for c, _ in x}

    def test_espana_primero_y_relleno_latino(self):
        self.assertEqual({1: 10, 2: 21, 3: 32}, self.plan({1: [cap(10, 1)], 2: [cap(20, 1), cap(21, 2)], 3: [cap(31, 2), cap(32, 3)]})[0])

    def test_espana_sustituye_a_lo_latino_cuando_ya_esta(self):
        self.assertEqual(({1: 10}, set()), self.plan({1: [cap(10, 1)], 2: [cap(20, 1, True)]}))
        self.assertEqual(({1: 10}, {20}), self.plan({1: [cap(10, 1, True)], 2: [cap(20, 1, True)]}))

    def test_entre_latinas_se_queda_la_que_ya_esta(self):
        self.assertEqual(({1: 30}, set()), self.plan({2: [cap(20, 1)], 3: [cap(30, 1, True)]}))

    def test_descartado_pide_otra_fuente_y_se_borra(self):
        malo = {"20": {"motivo": "idioma", "desde": int(time.time()), "veces": 1}}
        self.assertEqual(({1: 30}, {20}), self.plan({2: [cap(20, 1, True)], 3: [cap(30, 1)]}, descartados=malo))

    def test_incompleto_no_se_borra_hasta_tener_otro(self):
        malo = {"20": {"motivo": "incompleto", "desde": int(time.time()), "veces": 1}}
        self.assertEqual(({1: 30}, set()), self.plan({2: [cap(20, 1, True)], 3: [cap(30, 1)]}, descartados=malo))
        self.assertEqual(({1: 30}, {20}), self.plan({2: [cap(20, 1, True)], 3: [cap(30, 1, True)]}, descartados=malo))

    def test_un_fallo_no_es_para_siempre(self):
        hace = lambda dias, veces: {"10": {"desde": int(time.time()) - dias * 86400, "veces": veces}}
        for fallidos, elegido in ((hace(0, 1), 20), (hace(2, 1), 10), (hace(2, 2), 20), (hace(4, 2), 10)):
            self.assertEqual({1: elegido}, self.plan({1: [cap(10, 1)], 2: [cap(20, 1)]}, fallidos=fallidos)[0], fallidos)

    def test_repetido_no_se_vuelve_a_intentar(self):
        self.assertEqual({}, self.plan({2: [cap(20, 1)]}, descartados={"20": {"motivo": "repetido", "desde": 0, "veces": 1}})[0])

    def test_desfase(self):
        num = {"desfases": {"3": [{"desde": 294, "suma": -67}]}}
        self.assertEqual({100: 32, 245: 20, 246: 31}, self.plan({2: [cap(20, 245)], 3: [cap(30, 312), cap(31, 313), cap(32, 100)]}, numeracion=num)[0])

    def test_latam_desde_no_toca_a_espana(self):
        num = {"latam_desde": {"2": 5}}
        self.assertEqual(({1: 10, 5: 21}, set()), self.plan({1: [cap(10, 1)], 2: [cap(20, 2), cap(21, 5)], 3: [cap(30, 3, True)]}, numeracion=num))
        self.assertEqual({30}, self.plan({1: [cap(10, 1, True)], 2: [cap(20, 2), cap(21, 5, True)], 3: [cap(30, 3, True)]}, numeracion=num)[1])

    def test_a_mano(self):
        malo = {"20": {"motivo": "idioma", "desde": int(time.time()), "veces": 1}}
        self.assertEqual({366: 21}, self.plan({2: [cap(20, 366, True), cap(21, 366.2, True)]}, numeracion={"a_mano": {"21": 366}}, descartados=malo)[0])

    def test_varios_capitulos_en_uno_solo_si_no_hay_otro(self):
        self.assertEqual({43: 30, 44: 22}, self.plan({2: [cap(20, 43, True, "Capítulos del 43 al 47"), cap(22, 44, True)], 3: [cap(30, 43)]})[0])
        self.assertEqual({43: 20}, self.plan({2: [cap(20, 43, False, "Capítulos del 43 al 47")]})[0])

    def test_la_primera_parte_no_se_pide_con_dos_numeros(self):
        caps = {2: [cap(20, 10), cap(21, 10.2)], 3: [cap(30, 10.1), cap(31, 10.2)]}
        self.assertEqual({10: 20, 10.2: 21}, self.plan(caps)[0])
        self.assertEqual({10: 20, 10.1: 30, 10.2: 21}, self.plan(caps, aceptados=[30])[0])

    def test_numero_absurdo(self):
        caps = {2: [cap(i, i) for i in range(20, 25)] + [cap(99, 401)], 3: [cap(300 + i, i) for i in range(20, 25)]}
        self.assertNotIn(401, self.plan(caps)[0])
        self.assertNotIn(401, self.plan(caps, numeracion={"latam_desde": {"2": 24, "3": 20}})[0])

    def test_descartar_numero(self):
        self.assertEqual({1: 20}, self.plan({2: [cap(20, 1), cap(21, 1.5)]}, descartar=[1.5])[0])

    def test_lista_antigua_de_fallidos(self):
        with open(b.ESTADO, "w") as f:
            f.write('{"series": [{"titulo": "A", "espana": [], "latam": [], "fallidos": [5]}]}')
        self.addCleanup(os.remove, b.ESTADO)
        self.assertFalse(b.en_espera(b.leer_estado()["series"][0]["fallidos"]["5"]))


class Versiones(unittest.TestCase):
    def test_una_racha_de_sueltos_no_son_extras(self):
        color = [cap(100 + n, n) for n in range(1, 21)] + [cap(200 + n, n + .5) for n in (*range(10, 16), 18, 19)] + [cap(300, 3.5)]
        otras = [[cap(1000 * k + n, n) for n in range(1, 21)] for k in (1, 2)]
        self.assertEqual({200 + n for n in (*range(10, 16), 18, 19)}, b.otras_versiones([color, *otras]))

    def test_si_los_tienen_casi_todas_o_no_esta_el_entero_se_quedan(self):
        partido = [cap(n, n / 2) for n in range(2, 41)]                             # 1, 1.5, 2, 2.5…: capítulos en dos partes
        self.assertEqual(set(), b.otras_versiones([partido]))
        self.assertEqual(set(), b.otras_versiones([partido, [cap(500 + n, n / 2) for n in range(2, 41)]]))
        solo_partes = [cap(n, n + .1) for n in range(1, 20)]
        self.assertEqual(set(), b.otras_versiones([solo_partes, *([cap(100 * k + n, n) for n in range(1, 20)] for k in (1, 2))]))


class PrimerasPartes(unittest.TestCase):
    """Un capítulo en dos partes es el 10 y el 10.2 en unas fuentes, y el 10.1 y el 10.2 en otras."""

    def quedan(self, *todos, espana=0):
        malos = b.primeras_partes(todos, espana)
        return [[c["chapterNumber"] for c in caps if c["id"] not in malos] for caps in todos]

    def test_el_10_de_unos_es_el_10_1_de_otros(self):
        enteras, partidas = [cap(1, 10), cap(2, 10.2)], [cap(11, 10.1), cap(12, 10.2)]
        self.assertEqual([[10, 10.2], [10.2]], self.quedan(enteras, partidas))
        self.assertEqual([[10.1, 10.2], [10.2]], self.quedan(partidas, enteras))

    def test_dentro_de_una_fuente_lo_dicen_los_grupos(self):
        junta = [cap(1, 7, grupo="Uno"), cap(2, 7.2, grupo="Uno"), cap(3, 7.1, grupo="Otro"), cap(4, 7.2, grupo="Otro")]
        self.assertEqual([[7, 7.2], [7, 7.2, 7.2]], self.quedan([cap(11, 7), cap(12, 7.2)], junta))

    def test_lo_que_puede_ser_un_extra_se_queda(self):
        extras = [cap(1, 8), cap(2, 8.1), cap(3, 9), cap(4, 9.1), cap(5, 9.2), cap(6, 10), cap(7, 10.5)]
        self.assertEqual([[8, 9, 10], [8, 8.1, 9, 9.1, 9.2, 10, 10.5]], self.quedan([cap(11, 8), cap(12, 9), cap(13, 10)], extras))
        self.assertEqual([[7], [7.1, 7.2]], self.quedan([cap(1, 7)], [cap(11, 7.1), cap(12, 7.2)]))

    def test_manda_espana_y_luego_lo_que_ya_esta(self):
        enteras, partidas = [cap(1, 7, True), cap(2, 7.2, True)], [cap(11, 7.1), cap(12, 7.2)]
        self.assertEqual([[7.2], [7, 7.2]], self.quedan(partidas, enteras))
        self.assertEqual([[7.1, 7.2], [7.2]], self.quedan(partidas, enteras, espana=1))


class Sustituir(Caso):
    def borrados(self, sin_revisar, descartados=None):
        caps, fuera = {1: [cap(10, 1, True)], 2: [cap(20, 1, True), cap(21, 2, True)], 3: [cap(31, 2, True)]}, []
        self.cambiar(capitulos=lambda i, refrescar=True: [dict(c) for c in caps[i]], sin_revisar=lambda ids=None: sin_revisar,
                     gql=lambda q, v=None, **_: fuera.extend(v["ids"]) if "deleteDownloadedChapters" in q else None)
        self.callado(b.sincronizar_serie, {"titulo": "A", "espana": [ES], "latam": [L1, L2], "descartados": descartados or {}}, set(), refrescar=False)
        return sorted(fuera)

    def test_no_se_borra_hasta_que_el_nuevo_esta_revisado(self):
        self.assertEqual([], self.borrados(["uno.cbz"]))
        self.assertEqual([20, 31], self.borrados([]))

    def test_lo_malo_se_borra_siempre(self):
        self.assertEqual([21], self.borrados(["uno.cbz"], {"21": {"motivo": "idioma", "desde": time.time(), "veces": 1}}))


class Reintentos(Caso):
    def test_por_tandas_y_con_un_tope(self):
        pedidos, estado = [], dict.fromkeys(range(1, 6), "ERROR")
        self.cambiar(REINTENTOS=os.path.join(b.BASE, "reintentos-prueba.json"), arrancar_descargas=lambda: True,
                     cola=lambda: [{"state": e, "chapter": {"id": i, "mangaId": 7, "chapterNumber": i}} for i, e in estado.items()],
                     gql=lambda q, v=None, **_: pedidos.append(v["ids"]) if "{enqueueChapterDownloads" in q else None)
        self.callado(b.reintentar_errores, tanda=2, maximo=2)
        self.callado(b.reintentar_errores, tanda=2, maximo=2)
        self.assertEqual([[1, 2], [1, 2]], pedidos)
        del estado[1]                                                           # el 1 ya ha bajado; el 2 ha agotado los suyos
        self.callado(b.reintentar_errores, tanda=2, maximo=2)
        self.assertEqual([3, 4], pedidos[-1])

    def test_lo_que_no_hay_manera_se_pide_a_la_siguiente_fuente(self):
        pedidos, estado = [], {"series": [{"titulo": "A", "espana": [ES], "latam": [L1], "fallidos": {}}]}
        self.cambiar(REINTENTOS=os.path.join(b.BASE, "reintentos-prueba-2.json"), arrancar_descargas=lambda: True, enviar_avisos=lambda *a: None, AVISOS=[],
                     cola=lambda: [{"state": "ERROR", "chapter": {"id": 10, "mangaId": 1, "chapterNumber": 1}}],
                     leer_estado=lambda: estado, guardar_estado=lambda est: None,
                     capitulos=lambda i, refrescar=True: {1: [cap(10, 1)], 2: [cap(20, 1)]}[i],
                     gql=lambda q, v=None, **_: pedidos.append(v["ids"]) if "{enqueueChapterDownloads" in q else None)
        self.callado(b.reintentar_errores, maximo=1)
        self.callado(b.reintentar_errores, maximo=1)
        self.assertEqual([[10], [20]], pedidos)
        self.assertEqual(["10"], list(estado["series"][0]["fallidos"]))


class Busqueda(Caso):
    def test_si_una_fuente_falla_no_se_insiste(self):
        veces = []

        def gql(q, v=None, **_):
            veces.append((v["s"], v["q"]))
            if v["s"] == "mala":
                raise RuntimeError("403")
            return {"fetchSourceManga": {"mangas": [{"id": 1, "title": v["q"], "thumbnailUrl": None}]}}
        self.cambiar(gql=gql, NO_RESPONDEN=set())
        self.assertEqual(2, len(b.buscar_en({"id": "buena"}, "A", "B")))
        self.assertEqual([], b.buscar_en({"id": "mala"}, "A", "B"))
        self.assertEqual([("mala", "A")], [x for x in veces if x[0] == "mala"])

    def test_las_caidas_descansan_y_las_de_espana_no(self):
        caen = set()
        self.cambiar(CAIDAS=os.path.join(b.BASE, "caidas-prueba.json"), NO_RESPONDEN=caen)
        fs = [{"id": i} for i in ("111", "mala", "a", "b", "c", "d", "e", "f")]
        caen.update({"111", "mala"})
        b.anotar_caidas(fs)
        b.anotar_caidas(fs)
        self.assertEqual(8, len(b.en_pie(fs)), "un fallo suelto no cuenta, ni dos seguidos")
        with open(b.CAIDAS) as f:
            ayer = {i: x | {"desde": x["desde"] - 86400} for i, x in json.load(f).items()}
        with open(b.CAIDAS, "w") as f:
            json.dump(ayer, f)
        b.anotar_caidas(fs)
        self.assertEqual(["111", "a", "b", "c", "d", "e", "f"], [f["id"] for f in b.en_pie(fs)])
        caen.clear()
        b.anotar_caidas(fs)
        self.assertEqual(8, len(b.en_pie(fs)), "ha vuelto a responder")
        caen.update({"a", "b", "c", "d"})
        b.anotar_caidas(fs)
        b.anotar_caidas(fs)
        self.assertEqual(8, len(b.en_pie(fs)), "si fallan muchas a la vez no es cosa suya")

    def test_al_actualizar_una_extension_solo_despiertan_las_suyas(self):
        self.cambiar(CAIDAS=os.path.join(b.BASE, "caidas-prueba-2.json"), AVISOS=[])
        with open(b.CAIDAS, "w") as f:
            json.dump({i: {"desde": 1, "veces": 2} for i in ("una", "otra", "rota")}, f)

        def gql(q, v=None, **_):
            if "{updateExtension" in q and v["p"] == "ext.rota":
                raise RuntimeError("no se puede")
            return {"extensions": {"nodes": [{"pkgName": f"ext.{x}", "name": x, "hasUpdate": x != "otra"} for x in ("una", "otra", "rota")]},
                    "sources": {"nodes": [*({"id": x, "extension": {"pkgName": f"ext.{x}"}} for x in ("una", "otra", "rota")), {"id": "0", "extension": None}]}}
        self.cambiar(gql=gql)
        self.callado(b.actualizar_extensiones)
        self.assertEqual(["otra", "rota"], list(b.leer_caidas()))
        self.assertEqual(["🔄 Extensiones actualizadas: una", "⚠️ No se pudieron actualizar: rota"], b.AVISOS)

    def test_mejor_mas_enteros_que_mas_sueltos(self):
        self.assertLess(b.cuantos([cap(i, i) for i in range(1, 30)]), b.cuantos([cap(i, i / 10) for i in range(10, 60)]))

    def test_probar_una_descarga_tiene_un_limite(self):
        fin = threading.Event()
        self.addCleanup(fin.set)
        self.cambiar(gql=lambda *a, **k: {"fetchChapterPages": {"pages": ["/1", "/2"]}}, pagina_ok=lambda ruta: fin.wait(20))
        empieza = time.monotonic()
        self.assertFalse(b.descargable([cap(1, 1)], limite=1))
        self.assertLess(time.monotonic() - empieza, 5)

    def formato(self, ancho, alto, palabras=0):
        from PIL import Image
        datos = io.BytesIO()
        Image.new("L", (ancho, alto), 255).save(datos, "PNG")
        self.cambiar(gql=lambda *a, **k: {"fetchChapterPages": {"pages": [f"/{i}" for i in range(9)]}},
                     WEB=types.SimpleNamespace(open=lambda *a, **k: io.BytesIO(datos.getvalue())),
                     subprocess=types.SimpleNamespace(run=lambda *a, **k: types.SimpleNamespace(stdout=b"farola " * palabras)))
        return b.que_es([cap(1, 1)])

    def test_distingue_una_novela_y_unas_tiras_de_un_manga(self):
        self.assertEqual("", self.formato(100, 142, palabras=60))
        self.assertEqual("novela", self.formato(100, 142, palabras=200))
        self.assertEqual("tiras", self.formato(100, 900))

    @unittest.skipUnless(shutil.which("tesseract"), "hace falta Tesseract, que está en la imagen")
    def test_lee_de_verdad_si_es_una_novela(self):
        frase = "Aquella noche ninguna lancha quiso acercarse hasta el viejo faro porque todas las luces estaban apagadas desde hacía meses "
        for veces, esperado in ((12, "novela"), (3, "")):
            pagina = escrita(frase * veces, letra=28, por_linea=11)
            self.cambiar(gql=lambda *a, **k: {"fetchChapterPages": {"pages": ["/1", "/2", "/3"]}}, WEB=types.SimpleNamespace(open=lambda *a, **k: io.BytesIO(pagina)))
            self.assertEqual(esperado, b.que_es([cap(1, 1)]))


class Obra(Caso):
    def obra(self, texto, *media):
        m = b.obra_buscada(texto, [{"title": {"romaji": r, "english": e}, "synonyms": s, "popularity": p, "isAdult": a} for r, e, s, p, a in media])
        return m and m["title"]["romaji"]

    def test_la_conocida_y_no_la_primera(self):
        self.assertEqual("Kimetsu no Yaiba", self.obra("demon slayer", ("Taima no Haha", None, ["Demon Slayer"], 900, True),
                                                       ("Kimetsu no Yaiba", "Demon Slayer: Kimetsu no Yaiba", [], 300000, False)))

    def test_la_que_se_llama_igual_aunque_haya_otra_mas_conocida(self):
        self.assertEqual("MONSTER", self.obra("Monster", ("Monster Musume", None, [], 160000, False), ("MONSTER", "Monster", [], 120000, False)))

    def test_ninguna(self):
        self.assertIsNone(self.obra("algo que no existe", ("Berserk", None, [], 500000, False)))

    def test_mismo_titulo(self):
        for x, y in (("one peace", "One Piece"), ("HUNTER×HUNTER", "Hunter x Hunter"), ("Sono Bisque Doll wa Koi wo Suru", "Sono Bisque Doll wa Koi o Suru"),
                     ("chainsawman", "Chainsaw Man"), ("Haikyu!!", "Haikyuu!!"), ("El ataque de los titanes", "Ataque a los Titanes"), ("berzerk", "Berserk"),
                     ("Kaguya-sama wa Kokurasetai: Tensaitachi no Renai Zunousen", "Kaguya-sama wa Kokurasetai: Tensai-tachi no Ren'ai Zunousen"),
                     ("hells paradise", "Hell’s Paradise")):
            self.assertTrue(b.mismo_titulo(x, y), (x, y))
        for x, y in (("la reencarnacion de un slime", "La Reencarnacion De Un Angel"), ("Tokyo Ghoul", "Tokyo Ghoul:re"), ("Saint Seiya", "Saint Seiya Ω"),
                     ("One Punch Man", "One Punch-Man 2"), ("Dragon Ball", "Dragon Ball Super"), ("Kimetsu no Yaiba 1", "Kimetsu no Yaiba 2"),
                     ("one peace", "One Pie"), ("monster", "Mon")):
            self.assertFalse(b.mismo_titulo(x, y), (x, y))

    def test_una_errata_que_solo_conoce_mangaupdates(self):
        def post(url, datos, timeout=15):
            if "mangaupdates" in url:
                return {"results": [{"hit_title": "Berserk dj - Cruel", "record": {"title": "Berserk dj - Cruel", "type": "Doujinshi"}},
                                    {"hit_title": "Berserk", "record": {"title": "Berserk", "type": "Manga"}}]}
            hay = [] if datos["variables"]["s"] == "berzerk" else [{"title": {"romaji": "Berserk", "english": "Berserk"},
                                                                    "synonyms": ["Berserk: The Prototype"], "popularity": 9, "isAdult": False}]
            return {"data": {"Page": {"media": hay}}}
        self.cambiar(_post_json=post)
        buscar, conocidos = b.titulos_alternativos("berzerk")
        self.assertEqual(["Berserk"], buscar)
        self.assertIn("Berserk", conocidos)

    def alternativos(self, texto, romaji, ingles, *sinonimos):
        media = [{"title": {"romaji": romaji, "english": ingles}, "synonyms": list(sinonimos), "popularity": 9, "isAdult": False}]
        self.cambiar(_post_json=lambda *a, **k: {"data": {"Page": {"media": media}}})
        return b.titulos_alternativos(texto)

    def test_se_reconoce_con_cualquiera_de_sus_titulos(self):
        self.assertEqual((["Kimetsu no Yaiba"], ["Kimetsu no Yaiba", "Demon Slayer: Kimetsu no Yaiba", "Guardianes de la Noche"]),
                         self.alternativos("demon slayer", "Kimetsu no Yaiba", "Demon Slayer: Kimetsu no Yaiba", "KnY", "Клинок, рассекающий демонов",
                                           "Guardianes de la Noche"))

    def test_a_medias_no_hace_falta_otra_busqueda_pero_se_reconoce(self):
        self.assertEqual(([], ["Sousou no Frieren", "Frieren: Beyond Journey’s End"]),
                         self.alternativos("frieren", "Sousou no Frieren", "Frieren: Beyond Journey’s End"))


class Anadir(Caso):
    """Al añadir «El último faro»: cada fuente es {nombre: (título de su ficha, capítulos, formato)}; las que acaban en « ES» son de España."""

    def anadir(self, est, titulo="El último faro", conocidos=(), **fuentes):
        res, caps, formato = [], {}, {}
        for i, (nombre, (suyo, cuantos, que)) in enumerate(fuentes.items(), 1):
            f = {"id": "111" if nombre.endswith("_ES") else f"9{i}", "name": nombre.removesuffix("_ES"), "lang": "es"}
            caps[i], formato[i] = [cap(i * 100 + n, n) for n in range(1, cuantos + 1)], que
            res.append((f, {"id": i, "title": suyo}, max(b.parecido(t, suyo) for t in (titulo, *conocidos))))
        self.cambiar(buscar_todo=lambda t: (res, [t], [t, *conocidos]), capitulos=lambda i, *a, **k: [dict(c) for c in caps.get(i, [])], cola=lambda: [],
                     descargable=lambda c, limite=45: True, que_es=lambda c: formato[c[0]["id"] // 100], ordenar_biblioteca=lambda series: None,
                     gql=lambda *a, **k: None, guardar_estado=lambda est: None, arrancar_descargas=lambda: True, apuntar_aviso=lambda *a: None, AVISOS=[])
        serie, salida = self.callado(b.anadir, titulo, est)
        return serie, [m["fuente"] for m in serie["espana"]], [m["fuente"] for m in serie["latam"]], salida

    def test_espana_delante_aunque_tenga_menos(self):
        _, espana, latam, _ = self.anadir({"series": []}, Dos=("El Ultimo Faro", 9, ""), Uno_ES=("El último faro", 2, ""))
        self.assertEqual((["Uno ES"], ["Dos"]), (espana, latam))

    def test_la_novela_no_entra_y_las_tiras_van_al_final(self):
        _, espana, latam, salida = self.anadir({"series": []}, Novelas=("El último faro", 99, "novela"), Tiras=("El último faro", 50, "tiras"),
                                               Paginas=("El último faro", 40, ""))
        self.assertEqual(([], ["Paginas", "Tiras"]), (espana, latam))
        self.assertIn("Novelas: es la novela, no el manga", salida)

    def test_en_un_webcomic_todas_son_tiras(self):
        self.assertEqual(["Dos", "Tres"], self.anadir({"series": []}, Dos=("El último faro", 50, "tiras"), Tres=("El último faro", 40, "tiras"))[2])

    def test_no_entra_lo_que_solo_se_parece(self):
        with self.assertRaises(SystemExit):
            self.anadir({"series": []}, Dos=("El último faro 2", 9, ""))
        _, _, latam, _ = self.anadir({"series": []}, conocidos=["The Last Lighthouse"], Dos=("El último faro 2", 9, ""), Tres=("The Last Lighthouse", 4, ""))
        self.assertEqual(["Tres"], latam)

    def test_al_volver_a_anadirla_no_se_pierden_sus_ajustes(self):
        ajustes = {"fija": True, "numeracion": {"desfases": {"2": [{"desde": 5, "suma": 1}]}}, "descartar": [4.5], "aceptados": [203],
                   "descartados": {"207": {"motivo": "idioma", "desde": 1, "veces": 2}}, "fallidos": {"208": {"desde": 1, "veces": 3}}}
        antes = {"titulo": "Mi faro", "espana": [{"id": 1, "titulo": "El último faro", "fuente": "Uno ES"}],
                 "latam": [{"id": 77, "titulo": "El Ultimo Faro", "fuente": "Vieja"}, {"id": 2, "titulo": "El Ultimo Faro", "fuente": "Dos"}]}
        est = {"series": [antes | ajustes]}
        serie, espana, latam, _ = self.anadir(est, Uno_ES=("El último faro", 3, ""), Dos=("El Ultimo Faro", 9, ""), Tres=("El Ultimo Faro", 12, ""))
        self.assertEqual(ajustes, {k: serie[k] for k in ajustes})
        self.assertEqual("Mi faro", serie["titulo"])
        self.assertEqual((["Uno ES"], ["Dos", "Tres", "Vieja"]), (espana, latam), "la que ya tenía no pierde el sitio y la que no se ha encontrado se queda")
        self.assertEqual([serie], est["series"])


if __name__ == "__main__":
    unittest.main()
