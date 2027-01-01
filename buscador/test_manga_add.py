"""Pruebas de manga-add.py por dentro, sin red: qué capítulo se elige de cada número, de qué fuentes sale una obra y qué se guarda."""
import contextlib, html, importlib.util, io, json, os, re, shutil, sys, tempfile, threading, time, types, unittest, zipfile
from unittest import mock

from test_catalogo import Catalogos, ficha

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
    def cambiar(self, donde=None, **cosas):
        """Cambia esas funciones de manga-add, o de otro módulo, mientras dura la prueba."""
        for nombre, valor in cosas.items():
            p = mock.patch.object(donde or b, nombre, valor)
            p.start()
            self.addCleanup(p.stop)

    def con_catalogos(self):
        """Unos catálogos de mentira, a los que se les ponen obras."""
        carpeta, hay = tempfile.TemporaryDirectory(), Catalogos()
        self.addCleanup(carpeta.cleanup)
        self.cambiar(b.cat, pedir=hay.pedir, CACHE=os.path.join(carpeta.name, "obras.json"))
        return hay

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


OBRA = [1, 2, 3.1, 3.2, 4, 5, 6, 7, 7.5, 8, 9, 10, 10.5, 11, 12]        # los capítulos de una, con sus partes y sus extras


def oficial(hasta=99):
    """{número que le pone la fuente: capítulo de verdad} en una que numera como es debido."""
    return {n: n for n in OBRA if n <= hasta}


def de_corrido():
    """Y en otra que cuenta como uno más cada parte y cada extra: llega al 15."""
    return dict(enumerate(OBRA, 1))


class NumeranDistinto(Caso):
    """15 capítulos donde las demás van por el 12: o va por delante, o cuenta los extras. Lo dicen las páginas."""

    def raras(self, *fuentes, fin=None, sin_leer=()):
        """Las que no numeran como las demás. El nombre de cada capítulo dice cuál es de verdad; «?», que no se han podido ver sus páginas."""
        self.leidos = set()

        def leer(listas, segundos):
            self.leidos |= {c["chapterNumber"] for l in listas for c in l}
            return {c["id"] for l in listas for c in l if c["id"] // 100 not in sin_leer}
        self.cambiar(leer_paginas=leer, mismo_capitulo=lambda c, d: None if "?" in c["name"] + d["name"] else c["name"] == d["name"])
        return b.numeran_distinto([(i, [cap(i * 100 + k, n, nombre=str(cual)) for k, (n, cual) in enumerate(f.items())]) for i, f in enumerate(fuentes, 1)], fin)

    def test_la_que_cuenta_los_extras_como_capitulos(self):
        self.assertEqual({1}, self.raras(de_corrido(), oficial(), oficial()))
        self.assertEqual({12, 11, 10, 6}, self.leidos, "con cuatro números basta")

    def test_aunque_al_final_coincida_de_casualidad(self):
        self.assertEqual({1}, self.raras(de_corrido() | {12: 12}, oficial(), oficial()))

    def test_la_que_solo_va_por_delante(self):
        self.assertEqual(set(), self.raras(oficial(), oficial(10), oficial(10)))
        self.assertEqual(set(), self.raras(oficial() | {10: "otro"}, oficial(10), oficial(10)), "uno puede estar mal subido")

    def test_el_final_en_otro_orden_solo_si_se_sabe_donde_acaba(self):
        """Hay obras con dos desenlaces, y webs que los ponen al revés y partidos: la que acaba donde la obra es la que está bien."""
        buena = {n: n for n in range(1, 13)}
        reves = buena | {11: 12, 12: "11, primera parte", 13: "11, segunda parte"}
        self.assertEqual({1, 2}, self.raras(reves, reves, buena, fin=12))
        self.assertEqual(set(), self.raras(reves, reves, buena), "sin saberlo no está claro, y se quedan todas")

    def test_sin_mayoria_no_se_quita_ninguna(self):
        self.assertEqual(set(), self.raras(de_corrido(), oficial()))
        self.assertEqual(set(), self.raras({1: 1}, {1: 1}))

    def test_si_no_se_puede_saber_se_queda(self):
        self.assertEqual(set(), self.raras(dict.fromkeys(de_corrido(), "?"), oficial(), oficial()))
        self.assertEqual(set(), self.raras(de_corrido(), oficial(), oficial(), sin_leer=[1]), "no ha dado tiempo a leerla")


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

    def test_si_se_sabe_donde_acaba_los_que_pasan_no_cuentan(self):
        justos, de_mas = [cap(i, i) for i in range(1, 13)], [cap(i, i) for i in range(1, 16)]
        self.assertLess(b.cuantos(de_mas), b.cuantos(justos))
        self.assertLess(b.cuantos(justos, fin=12), b.cuantos(de_mas, fin=12))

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
    """Qué obra se busca y cuáles se enseñan para elegir."""

    def test_la_lista_dice_cual_tienes(self):
        hay = self.con_catalogos()
        hay.media(74347, "One Punch-Man", "One-Punch Man", pop=177630, estado="RELEASING", año=2012)
        hay.media(85364, "One Punch Man", pop=13639, estado="RELEASING", año=2009)
        hay.media(2, "Kimetsu no Yaiba", "Demon Slayer: Kimetsu no Yaiba", "Guardianes de la noche", caps=207)
        self.cambiar(bajar_portada_obra=lambda x: None, leer_estado=lambda: {"series": [
            {"titulo": "One Punch-Man", "espana": [], "latam": []}, {"titulo": "Otra", "espana": [], "latam": [], "obra": {"id": "al2"}}]})
        res, _ = self.callado(b.elegir_obra, "one punch man")
        self.assertEqual([("al74347", "One Punch-Man"), ("al85364", "")], [(x["id"], x["tienes"]) for x in res], "se llaman igual: la tuya es la más conocida")
        res, dicho = self.callado(b.elegir_obra, "guardianes de la noche")
        self.assertEqual([("Kimetsu no Yaiba", "Guardianes de la noche", "Otra", 207, "Fulano")],
                         [(x["titulo"], x["otro"], x["tienes"], x["capitulos"], x["autor"]) for x in res], "la tuya se llama de otra forma, pero se sabe cuál es")
        self.assertIn("Kimetsu no Yaiba (Guardianes de la noche) · Manga de Fulano, 2016 · terminada, 207 capítulos · id al2 · 📚 ya la tienes («Otra»)", dicho)

    def test_la_portada_solo_se_pide_a_los_catalogos(self):
        pedidas = []

        def abrir(peticion, timeout):
            pedidas.append(peticion.full_url)
            return contextlib.closing(types.SimpleNamespace(headers={"Content-Type": "image/jpeg"}, read=lambda n: b"x" * 600, close=lambda: None))
        with tempfile.TemporaryDirectory() as carpeta:
            self.cambiar(PORTADAS=carpeta)
            self.cambiar(b.urllib.request, urlopen=abrir)
            for ident, imagen in (("al1", "https://s4.anilist.co/1.jpg"), ("mu2", "https://cdn.mangaupdates.com/2.jpg"), ("al3", "https://otra.example/3.jpg"),
                                  ("al4", "http://s4.anilist.co/4.jpg"), ("al5", "")):
                b.bajar_portada_obra(ficha(ident, "X", imagen=imagen))
            b.bajar_portada_obra(ficha("al1", "X", imagen="https://s4.anilist.co/1.jpg"))
            self.assertEqual(["al1", "mu2"], sorted(os.listdir(carpeta)))
        self.assertEqual(2, len(pedidas), "la que ya está no se vuelve a bajar")

    def test_la_ficha_de_una_fuente_tiene_que_llamarse_como_la_obra(self):
        """Lo que no está en los catálogos no puede acabar siendo la obra que más se le parece."""
        hay = self.con_catalogos()
        hay.media(1, "Shiokaze to Ryuu no Sumika", None, "El hogar de la brisa y el dragón")
        hay.serie("la princesa y el dragón", 7, "Shiokaze to Ryuu no Sumika", "El hogar de la brisa y el dragón")
        hay.mangaupdates[0][1]["hit_title"] = "El hogar de la brisa y el dragón"
        quien = lambda *args, **mas: (b.identificar(*args, **mas) or {}).get("titulo")
        self.assertEqual("Shiokaze to Ryuu no Sumika", quien("la princesa y el dragón"), "si lo ha escrito alguien, puede ser una errata")
        self.assertIsNone(quien("La princesa y el dragón", exacto=True))
        self.assertEqual("Shiokaze to Ryuu no Sumika", quien("El hogar de la brisa y el dragón", exacto=True))
        self.assertEqual([], b.titulos_de({"titulo": "La princesa y el dragón", "espana": [], "latam": []}), "ni se busca en España por los de otra")

    def test_que_titulos_son_de_una_obra(self):
        frieren = ficha("al1", "Sousou no Frieren", "Frieren: Más allá del final del viaje", ingles="Frieren: Beyond Journey's End")
        for t in ("Sousou no Frieren", "Frieren", "frieren: beyond journeys end", "Frieren: Más allá del fin del viaje"):
            self.assertTrue(b.se_llama(t, frieren), t)
        for t in ("Frieren y compañía", "Sousou no Frieren 2", "Más allá del final", ""):
            self.assertFalse(b.se_llama(t, frieren), t)

    def quien(self, titulo, *obras, exacto=True):
        """El id de la obra que se identifica por ese título si AniList tiene esas: (título, inglés, conocida, apodos…)."""
        hay = self.con_catalogos()
        for i, (romaji, ingles, pop, *apodos) in enumerate(obras, 1):
            hay.media(i, romaji, ingles, *apodos, pop=pop)
        return (b.identificar(titulo, exacto=exacto) or {}).get("id")

    def test_un_titulo_que_es_el_principio_de_varias_no_es_de_ninguna(self):
        arcos = ("Sword Art Online: Progressive", None, 90000), ("Sword Art Online: Aincrad", None, 8000)
        self.assertIsNone(self.quien("Sword Art Online", *arcos), "ni siquiera del más conocido")
        self.assertEqual("al2", self.quien("Sword Art Online: Aincrad", *arcos), "la que se llama así, aunque no sea la más conocida")
        self.assertIsNotNone(self.quien("Sword Art Online", *arcos, exacto=False), "si lo ha escrito alguien, la más conocida")
        frieren = ("Sousou no Frieren", "Frieren: Beyond Journey's End", 90000), ("Sousou no Frieren Anthology", None, 900)
        self.assertEqual("al1", self.quien("Frieren", *frieren), "aquí ninguna otra empieza igual")

    def test_un_apodo_que_llevan_varias_no_dice_cual_es(self):
        partes = [(f"Re:Zero kara Hajimeru Isekai Seikatsu: Dai-{n} Shou", None, pop, "ReZero") for n, pop in ((2, 6675), (4, 3489))]
        for t in ("ReZero", "Re:Zero"):
            self.assertIsNone(self.quien(t, ("Re:Zero kara Hajimeru Isekai Seikatsu: Dai-1 Shou", None, 9000), *partes), t)
        slime = ("Tenchura! Tensei Shitara Slime Datta Ken", None, 1192, "Tensura"), ("Tensei Shitara Slime datta Ken", None, 63981, "Tensura")
        self.assertEqual("al2", self.quien("Tensura", *slime), "la serie es mucho más conocida que su derivada")
        self.assertEqual("al2", self.quien("Tensura", ("Tenchura", None, 99999, "Tensura 0"), *slime[1:]), "el apodo es ese, y no uno que se le parece")

    def test_si_varias_llevan_ese_titulo_la_mas_conocida(self):
        self.assertEqual("al2", self.quien("One Punch-Man", ("One Punch Man", None, 13639), ("One Punch-Man", "One-Punch Man", 177630)))
        for t in ("Tokyo Ghoul", "TokyoGhoul"):
            self.assertEqual("al2", self.quien(t, ("Tokyo Ghoul:re", None, 207655, "Tokyo Ghoul", "TokyoGhoul"), ("Tokyo Ghoul", None, 202996, "TokyoGhoul")), "más que un apodo")
        self.assertEqual("al2", self.quien("Youjoku Senki", ("Youjo Senki", None, 60000, "Youjoku Senki 0"), ("Youjoku Senki", None, 9)), "y más que una errata")

    def test_lo_que_anade_la_web_al_titulo_no_cuenta(self):
        for t in ("Sousou no Frieren (Español)", "[ES] Sousou no Frieren", "Sousou no Frieren Manga"):
            self.assertEqual("al1", self.quien(t, ("Sousou no Frieren", None, 9)), t)
        self.assertEqual("al2", self.quien("Fate [Heaven's Feel]", ("Fate", None, 90000), ("Fate: Heaven's Feel", None, 9, "Fate [Heaven's Feel]")), "aquí es parte del título")
        self.assertEqual("al1", self.quien("[Oshi no Ko]", ("[Oshi no Ko]", None, 9)))
        self.assertIsNone(self.quien("(Manga)", ("Sousou no Frieren", None, 9)))

    def test_los_titulos_de_una_serie_de_la_biblioteca(self):
        hay = self.con_catalogos()
        hay.media(1, "Saigo no Toudai", "The Last Lighthouse", "El último faro")
        serie = {"titulo": "Mi faro", "espana": [], "latam": []}
        self.assertEqual(["Saigo no Toudai", "The Last Lighthouse", "El último faro"], b.titulos_de(serie | {"obra": {"id": "al1"}}))
        self.assertEqual(["Saigo no Toudai", "The Last Lighthouse", "El último faro"], b.titulos_de(serie | {"titulo": "El último faro"}))
        self.assertEqual([], b.titulos_de(serie))
        self.cambiar(b.cat, pedir=mock.Mock(side_effect=OSError("sin red")), VIGENCIA=-1)
        self.assertEqual([], self.callado(b.titulos_de, serie | {"obra": {"id": "al1"}})[0], "si no responden, se busca por los que tiene")

    def test_en_el_terminal_se_elige_una_obra_o_una_ficha(self):
        for orden, elegida in (("--preguntar", {"obra": "al2", "elegido": None}), ("--candidatos --preguntar", {"obra": None, "elegido": 72})):
            pedido = mock.Mock()
            self.cambiar(elegir_obra=lambda t, como_json: [{"id": "al1"}, {"id": "al2"}], candidatos=lambda t, como_json: [{"id": 71}, {"id": 72}], anadir=pedido)
            self.cambiar(b.fcntl, flock=lambda candado, _: self.addCleanup(candado.close))
            with mock.patch.object(sys, "argv", ["manga-add", *orden.split(), "faro"]), mock.patch("builtins.input", return_value="2"):
                self.callado(b.main)
            self.assertEqual(elegida, {k: pedido.call_args.kwargs[k] for k in elegida}, orden)


class PorObra(Caso):
    """Se dice la obra y el programa escoge las fuentes, de principio a fin. Cada fuente es {nombre: (título de su ficha, {número que le pone:
    capítulo de verdad})}; las que acaban en «_ES» son de España."""

    FARO = ficha("al1", "Saigo no Toudai", "The Last Lighthouse", "El último faro", capitulos=12)

    def setUp(self):
        self.est, self.obras, self.apuntadas = {"series": []}, {"al1": self.FARO}, []
        self.cambiar(b.cat, obra=lambda i: self.obras[i], obras=lambda t, maximo: [], completa=lambda x: x)
        self.cambiar(en_pie=lambda fs: fs, anotar_caidas=lambda fs: None, descargable=lambda caps, limite=45: True, que_es=lambda caps: "", cola=lambda: [],
                     mismo_capitulo=lambda c, d: c["name"] == d["name"], leer_paginas=lambda listas, segundos: {c["id"] for l in listas for c in l},
                     ordenar_biblioteca=lambda series: None, arrancar_descargas=lambda: True, guardar_estado=lambda est: None, sin_revisar=lambda ids=None: [],
                     gql=lambda *a, **k: None, apuntar_aviso=lambda serie, n: self.apuntadas.append((serie["titulo"], n)), AVISOS=[])

    def con(self, **fuentes):
        self.fichas, self.caps = [], {}
        for i, (nombre, (titulo, numeros)) in enumerate(fuentes.items(), 1):
            f = {"id": "111" if nombre.endswith("_ES") else f"9{i}", "name": nombre.removesuffix("_ES"), "lang": "es"}
            self.fichas.append((f, {"id": i, "title": titulo, "thumbnailUrl": None}))
            self.caps[i] = [cap(i * 1000 + k, n, nombre=str(cual)) for k, (n, cual) in enumerate(numeros.items())]
        self.cambiar(fuentes=lambda: [f for f, _ in self.fichas], buscar_en=lambda f, *titulos: [(f, m, 1.0) for g, m in self.fichas if g is f],
                     capitulos=lambda i, refrescar=True, timeout=120: [dict(c) for c in self.caps[i]],
                     info_manga=lambda i: next(m | {"source": f} for f, m in self.fichas if m["id"] == i))

    def con_faro(self):
        self.con(Uno_ES=("The Last Lighthouse", {1: 1, 2: 2}), Corrida=("Saigo no Toudai", de_corrido()), Corta=("Saigo no Toudai", oficial(11)),
                 Entera=("El último faro", oficial()), Cocina=("Saigo no Toudai Shokudou", {n: f"cocina {n}" for n in range(1, 20)}))

    def anade(self, obra="al1", **mas):
        """(las de España, las demás) de la serie, después de añadirla."""
        _, self.dicho = self.callado(b.anadir, "", self.est, obra=obra, **mas)
        s = self.est["series"][-1]
        return [m["fuente"] for m in s["espana"]], [m["fuente"] for m in s["latam"]]

    def falla(self, obra):
        with self.assertRaises(b.Fallo) as e:
            self.callado(b.anadir, "", self.est, obra=obra)
        return e.exception.motivo

    def test_espana_primero_y_fuera_la_que_cuenta_los_extras(self):
        self.con_faro()
        self.assertEqual((["Uno ES"], ["Entera", "Corta"]), self.anade())
        self.assertIn("Corrida: sus números no son los de las demás", self.dicho)
        self.assertEqual(("Saigo no Toudai", {"id": "al1", "estado": "en curso", "capitulos": None}), (self.est["series"][0]["titulo"], self.est["series"][0]["obra"]))
        self.assertEqual([("Saigo no Toudai", len(OBRA))], self.apuntadas)

    def test_la_ficha_que_se_elige_dice_la_obra_y_no_como_se_numera(self):
        self.con_faro()
        self.cambiar(b.cat, obras=lambda t, maximo: [self.FARO])
        self.assertEqual((["Uno ES"], ["Entera", "Corta"]), self.anade(None, elegido=2))
        self.assertIn("La ficha elegida (Corrida) no sirve", self.dicho)
        self.est["series"].clear()
        self.assertEqual((["Uno ES"], ["Corta", "Entera"]), self.anade(None, elegido=3), "si numera como las demás, va la primera de las suyas")

    def test_la_ficha_que_solo_se_parece_a_una_obra_no_es_esa_obra(self):
        self.con(Dos=("La princesa y el faro", {n: f"princesa {n}" for n in range(1, 6)}), Tres=("El último faro", oficial()))
        self.cambiar(b.cat, obras=lambda t, maximo: [self.FARO])
        self.assertEqual(([], ["Dos"]), self.anade(None, elegido=1))
        self.assertEqual(("La princesa y el faro", None), (self.est["series"][0]["titulo"], self.est["series"][0].get("obra")))

    def test_si_se_sabe_donde_acaba_mandan_las_que_acaban_ahi(self):
        buena = {n: n for n in range(1, 13)}
        reves = buena | {11: 12, 12: "11, primera parte", 13: "11, segunda parte"}
        self.con(A=("Saigo no Toudai", reves), B=("Saigo no Toudai", reves), C=("Saigo no Toudai", reves), X=("Saigo no Toudai", buena), Y=("Saigo no Toudai", buena))
        self.obras["al1"] = self.FARO | {"estado": "terminada", "finales": [12, 12, 9]}
        self.assertEqual(([], ["X", "Y"]), self.anade())
        self.assertEqual(12, self.est["series"][0]["obra"]["capitulos"])
        self.assertIn("La obra acaba en el capítulo 12.", self.dicho)

    def test_otro_escaneo_que_tiene_muchos_mas_se_queda_el_ultimo(self):
        diez = {n: n for n in range(1, 11)}
        self.con(Color=("Saigo no Toudai", {n: f"en color {n}" for n in range(1, 31)}), Una=("Saigo no Toudai", diez), Otra=("Saigo no Toudai", diez))
        self.obras["al1"] = self.FARO | {"capitulos": 30}
        self.assertEqual(([], ["Una", "Otra", "Color"]), self.anade())
        self.est["series"].clear()
        self.obras["al1"] = self.FARO | {"capitulos": 10}                       # la obra va por el 10: lo demás no puede ser verdad
        self.assertEqual(([], ["Una", "Otra"]), self.anade())

    def test_una_que_ya_esta_se_completa_sin_perder_lo_suyo(self):
        self.con_faro()
        self.est["series"] = [{"titulo": "Mi faro", "espana": [], "fallidos": {}, "descartar": [7.5],
                               "latam": [{"id": i, "titulo": "Saigo no Toudai", "fuente": f} for i, f in ((3, "Corta"), (2, "Corrida"))]}]
        self.assertEqual((["Uno ES"], ["Corta", "Entera"]), self.anade(), "la que ya tenía no pierde el sitio, y la que cuenta los extras se va")
        self.assertEqual([("Mi faro", [7.5], "al1")], [(s["titulo"], s["descartar"], s["obra"]["id"]) for s in self.est["series"]])
        for caps in self.caps.values():
            for c in caps:
                c["isDownloaded"] = True
        self.anade()
        self.assertEqual("✅ «Mi faro»: se le han buscado más fuentes, y no había ningún capítulo nuevo que bajar", b.AVISOS[-1])

    def test_la_que_cuenta_los_extras_se_queda_si_ya_se_ha_bajado_de_ella(self):
        self.con_faro()
        self.est["series"] = [{"titulo": "Mi faro", "espana": [], "latam": [{"id": 2, "titulo": "Saigo no Toudai", "fuente": "Corrida"}], "fallidos": {}}]
        self.caps[2][0]["isDownloaded"] = True
        self.assertEqual((["Uno ES"], ["Corrida", "Entera", "Corta"]), self.anade(), "ni pierde el sitio: habría que bajarlo todo otra vez")

    def test_sin_descargar_se_dice(self):
        self.con_faro()
        self.anade(descargar=False)
        self.assertEqual((["✅ «Saigo no Toudai»: añadida, sin descargar nada"], []), (b.AVISOS, self.apuntadas))

    def test_lo_que_no_se_puede_anadir_se_explica(self):
        self.con_faro()
        self.obras |= {"al2": ficha("al2", "Otra cosa"), "al3": self.FARO | {"id": "al3", "estado": "terminada", "finales": [1]}, "al4": self.FARO | {"id": "al4"}}
        self.assertEqual("ninguna fuente en español la tiene", self.falla("al2"))
        self.fichas.pop(0)
        self.assertEqual("en español solo está otra obra más larga que se llama igual", self.falla("al3"))
        self.anade()
        self.assertEqual("las fuentes en español no la distinguen de «Saigo no Toudai», que ya tienes", self.falla("al4"))
        self.est["series"][0]["fija"] = True
        self.assertIn("con sus fuentes elegidas a mano", self.falla("al1"))
        self.cambiar(b.cat, obra=mock.Mock(side_effect=OSError("sin red")))
        self.assertEqual("no responde el catálogo de obras; prueba dentro de un rato", self.falla("al1"))
        self.assertEqual(1, len(self.est["series"]))


class LasQueTerminan(Caso):
    """Al sincronizar se mira si ha terminado alguna de las obras que seguían saliendo."""

    def setUp(self):
        self.hay = self.con_catalogos()
        self.hay.media(1, "Sigue", estado="RELEASING")
        self.hay.media(2, "Acaba", caps=12)
        self.cambiar(capitulos=lambda i, refrescar=True, timeout=120: [cap(n, n) for n in range(1, 13)], AVISOS=[])

    def serie(self, titulo, ident, estado="en curso", capitulos=None, **mas):
        return {"titulo": titulo, "espana": [], "latam": [L1], "obra": {"id": ident, "estado": estado, "capitulos": capitulos}} | mas

    def test_se_apunta_en_que_capitulo(self):
        sin_obra = {"titulo": "Sin obra", "espana": [], "latam": []}
        est = {"series": [self.serie("Sigue", "al1"), self.serie("Acaba", "al2"), self.serie("Ya estaba", "al3", "terminada", 3), sin_obra]}
        _, dicho = self.callado(b.poner_al_dia_las_obras, est)
        self.assertEqual([("en curso", None), ("terminada", 12), ("terminada", 3)], [(s["obra"]["estado"], s["obra"]["capitulos"]) for s in est["series"][:3]])
        self.assertEqual(("Acaba: ahora está terminada\n", {"titulo": "Sin obra", "espana": [], "latam": []}), (dicho, sin_obra))

    def test_cuenta_el_numero_que_tiene_en_la_serie(self):
        """La fuente va uno por delante desde el 5: su 13 es el 12."""
        self.cambiar(capitulos=lambda i, refrescar=True, timeout=120: [cap(n, n) for n in range(1, 14)])
        est = {"series": [self.serie("Acaba", "al2", numeracion={"desfases": {"2": [{"desde": 5, "suma": -1}]}})]}
        self.callado(b.poner_al_dia_las_obras, est)
        self.assertEqual(12, est["series"][0]["obra"]["capitulos"])

    def test_si_anilist_no_responde_se_queda_como_estaba_y_no_se_avisa(self):
        self.cambiar(b.cat, pedir=mock.Mock(side_effect=OSError("sin red")))
        est = {"series": [self.serie("Acaba", "al2")]}
        _, dicho = self.callado(b.paso_seguro, "el estado de las obras", b.poner_al_dia_las_obras, est)
        self.assertEqual(("en curso", []), (est["series"][0]["obra"]["estado"], b.AVISOS))
        self.assertIn("AniList no responde", dicho)

    def test_al_sincronizar_se_guarda(self):
        guardado, nada = [], lambda *a: None
        self.cambiar(AVISAR_NOVEDADES=False, actualizar_extensiones=nada, adoptar_sueltas=nada, revisar_fallos=nada, sincronizar_serie=lambda *a: 0, revisar_disco=nada,
                     ordenar_biblioteca=nada, unificar_series=nada, guardar_estado=lambda est: guardado.append(json.dumps(est)))
        self.callado(b.sincronizar, {"series": [self.serie("Acaba", "al2")]})
        self.assertEqual({"id": "al2", "estado": "terminada", "capitulos": 12}, json.loads(guardado[-1])["series"][0]["obra"])


class ProbarElAviso(Caso):
    """--probar-aviso solo dice que funcionan si de verdad ha llegado."""

    def probar(self, telegram, enviar=None):
        with mock.patch.object(sys, "argv", ["manga-add", "--probar-aviso"]), mock.patch.object(b, "TELEGRAM", telegram), mock.patch.object(b, "AVISOS", []), \
                mock.patch.object(b.urllib.request, "urlopen", side_effect=enviar) as enviado, self.assertRaises(SystemExit) as fin:
            self.callado(b.main)
        return fin.exception.code, enviado.call_count

    def test_sin_configurar_lo_dice(self):
        codigo, enviados = self.probar(("", ""))
        self.assertIn("TELEGRAM_TOKEN", codigo)
        self.assertEqual(0, enviados)

    def test_si_telegram_no_lo_acepta_tambien(self):
        self.assertIn("No ha llegado", self.probar(("mal", "1"), OSError("401"))[0])
        self.assertEqual((0, 1), self.probar(("bien", "1")))


class EnElDisco(Caso):
    """Lo que se cambia en los capítulos ya bajados."""

    def cbz(self, titulo, fuente="Dos (ES-419)", n=1):
        """[n]: el número, o nada si es un extra que no lo lleva."""
        carpeta = os.path.join(b.BIBLIO, fuente, b.nombre_valido(titulo))
        os.makedirs(carpeta, exist_ok=True)
        self.addCleanup(shutil.rmtree, carpeta, True)
        ruta = os.path.join(carpeta, f"Capítulo {n}.cbz")
        with zipfile.ZipFile(ruta, "w") as z:
            z.writestr("ComicInfo.xml", f"<ComicInfo><Title>Capítulo {n}</Title><Series>{b.escapar(titulo)}</Series>{f'<Number>{n}</Number>' if n else ''}</ComicInfo>")
            z.writestr("001.jpg", b"A" * 500)
        return ruta

    def unificar(self, series):
        """[series]: {título común: [(fuente, título de su ficha), …]}, o solo el de la ficha que tiene «Ookami» en Dos."""
        series = {"Ookami": [("Dos", series)]} if isinstance(series, str) else series
        self.callado(b.unificar_series, {"series": [{"titulo": t, "espana": [], "latam": [{"id": 2, "titulo": x, "fuente": f} for f, x in fichas]} for t, fichas in series.items()]})

    def en_kavita(self, *rutas):
        """La serie de cada uno, que es la que lleva dentro."""
        res = []
        for ruta in rutas:
            with zipfile.ZipFile(ruta) as z:
                res.append(html.unescape(re.search("<Series>(.*?)</Series>", z.read("ComicInfo.xml").decode())[1]))
        return res

    def test_un_titulo_con_signos_tambien_se_unifica(self):
        ruta = self.cbz("Spice & Wolf <3")
        with open(b.CACHE_CI, "w", encoding="utf-8") as f:              # ya lo había mirado una versión que no lo reconocía
            json.dump({ruta: os.path.getmtime(ruta), "numeracion": "[]"}, f)
        self.unificar("Spice & Wolf <3")
        with zipfile.ZipFile(ruta) as z:
            self.assertIn(b"<Series>Ookami</Series>", z.read("ComicInfo.xml"))

    def test_que_archivos_comparten_numero(self):
        """De una fuente a otra cambia el título, y cuentan con el que tienen ya unificados."""
        rutas = [self.cbz(t, fuente, n) for t, fuente, n in (("El lobo", "Dos (ES-419)", 1), ("Ookami", "Uno (ES)", 1), ("Ookami", "Uno (ES)", 2), ("El lobo y la zorra", "Uno (ES)", 1),
                                                            ("狼", "Uno (ES)", 1), ("狐", "Uno (ES)", 1), ("Ookami", "Uno (ES)", ""), ("Ookami", "Tres (ES)", ""))]
        self.unificar("El lobo")
        self.cambiar(zipfile=None)          # los que ya ha mirado no los abre otra vez
        self.unificar("El lobo")
        self.assertEqual(sorted(rutas[:2] + rutas[6:]), b.repetidos())
        os.remove(rutas[0])
        self.unificar("El lobo")
        self.assertEqual(sorted(rutas[6:]), b.repetidos())

    def test_al_juntarse_dos_series_se_juntan_sus_capitulos(self):
        """La segunda lleva el título que le puso el catálogo, que no es el de ninguna ficha: se sabe de quién es por la carpeta."""
        una, otra = ("Dos", "Spice & Wolf"), ("Uno ES", "¿El lobo?: la especia")
        rutas = self.cbz("Spice & Wolf"), self.cbz("¿El lobo?: la especia", "Uno (ES)")
        with open(self.cbz("Spice & Wolf", n=2), "wb") as f:
            f.write(b"esto no es un CBZ")
        self.unificar({"Spice & Wolf": [una], "Ookami": [otra]})
        self.assertEqual(["Spice & Wolf", "Ookami"], self.en_kavita(*rutas))
        self.unificar({"Spice & Wolf": [una, otra]})
        self.assertEqual(["Spice & Wolf", "Spice & Wolf"], self.en_kavita(*rutas))
        with mock.patch.object(b.zipfile, "ZipFile") as abrir:
            self.unificar({"Spice & Wolf": [una, otra]})
        self.assertEqual(0, abrir.call_count, "ya llevan el que toca, y el roto no tiene arreglo")

    def test_dos_obras_que_se_llaman_igual_no_se_juntan(self):
        """La fuente «Tres/Manga ES» se llama así; «Uno ES» es «Uno», de España."""
        manga, webcomic = ("Tres/Manga ES", "One Punch Man"), ("Uno ES", "One Punch Man")
        rutas = [self.cbz("One Punch Man", "Tres_Manga ES (ES)")]
        self.unificar({"One Punch-Man": [manga]})
        rutas += self.cbz("One Punch Man", "Tres_Manga ES (ES)", 2), self.cbz("One Punch Man", "Uno (ES)")
        for mas in {}, {"La misma": [manga]}:               # si una ficha está en dos series, lo suyo se queda donde estaba
            self.unificar({"One Punch-Man": [manga], "One Punch-Man (ONE)": [webcomic]} | mas)
            self.assertEqual(["One Punch-Man", "One Punch-Man", "One Punch-Man (ONE)"], self.en_kavita(*rutas), mas)

    def test_un_archivo_danado_no_deja_restos(self):
        ruta = self.cbz("Otro título")
        with open(ruta, "r+b") as f:
            f.seek(f.read().index(b"A" * 100) + 50)
            f.write(b"B")
        self.unificar("Otro título")
        self.assertEqual(["Capítulo 1.cbz"], os.listdir(os.path.dirname(ruta)))


class Anadir(Caso):
    """Al añadir «El último faro», que no está en los catálogos: cada fuente es {nombre: (título de su ficha, capítulos, formato)}; las que
    acaban en « ES» son de España. No se pueden comparar sus páginas."""

    def anadir(self, est, titulo="El último faro", conocidos=(), **fuentes):
        res, caps, formato = [], {}, {}
        for i, (nombre, (suyo, cuantos, que)) in enumerate(fuentes.items(), 1):
            f = {"id": "111" if nombre.endswith("_ES") else f"9{i}", "name": nombre.removesuffix("_ES"), "lang": "es"}
            caps[i], formato[i] = [cap(i * 100 + n, n) for n in range(1, cuantos + 1)], que
            res.append((f, {"id": i, "title": suyo}, max(b.parecido(t, suyo) for t in (titulo, *conocidos))))
        self.cambiar(identificar=lambda *a, **k: None, buscar_todo=lambda t, obra: (res, [t], [t, *conocidos]), leer_paginas=lambda listas, segundos: set(),
                     capitulos=lambda i, *a, **k: [dict(c) for c in caps.get(i, [])], cola=lambda: [],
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
        ajustes = {"numeracion": {"desfases": {"2": [{"desde": 5, "suma": 1}]}}, "descartar": [4.5], "aceptados": [203],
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
