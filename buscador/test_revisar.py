"""Pruebas de revisar-capitulos.py, sin red: cada comprobación, la numeración entre fuentes con capítulos inventados y los programas de
verdad con archivos en el disco."""
import contextlib, functools, io, json, os, re, shutil, tempfile, types, unittest, zipfile
from multiprocessing.pool import ThreadPool
from unittest import mock

import numpy as np
import test_buscador
from PIL import Image
from test_catalogo import Catalogos
from test_manga_add import cargar, escrita

azar = np.random.default_rng(7)


def setUpModule():
    global r, b, h
    datos = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(datos.cleanup)
    os.mkdir(os.path.join(datos.name, "mangas"))
    r = cargar("revisar-capitulos.py", datos.name)
    b, h = r.b, r.h
    h.BD, h.BIBLIO = os.path.join(datos.name, "revision.db"), b.BIBLIO


class Caso(unittest.TestCase):
    def cambiar(self, donde, **cosas):
        """Cambia esas cosas de un módulo mientras dura la prueba."""
        for nombre, valor in cosas.items():
            p = mock.patch.object(donde, nombre, valor)
            p.start()
            self.addCleanup(p.stop)


def paginas(n):
    """Las huellas de [n] páginas inventadas: ninguna se parece a otra."""
    return [("p", azar.integers(0, 256, (16, 16), dtype=np.uint8), 1.42, 60.0) for _ in range(n)]


DE_VERDAD = {n: paginas(16) for n in range(80)}


class Mundo:
    """Una serie en unas fuentes inventadas: {nombre: {número que le pone la fuente: capítulo de verdad}}; las que acaban en «_ES» son
    de España. Lo que se pide se da por bajado en el acto. Todo lo demás es de verdad: qué se pide, la revisión y las correcciones."""

    def __init__(self, caso, **fuentes):
        serie, self.caps, self.dentro = {"titulo": "Prueba", "espana": [], "latam": []}, {}, {}
        for i, (nombre, numeros) in enumerate(fuentes.items(), 1):
            fuente = nombre.replace("_", " ")
            serie["espana" if fuente.endswith(" ES") else "latam"].append({"id": i, "titulo": "Prueba", "fuente": fuente})
            for k, (n, cual) in enumerate(numeros.items()):
                self.caps[i * 1000 + k] = {"id": i * 1000 + k, "chapterNumber": float(n), "name": f"Capítulo {n:g}", "scanlator": None, "isDownloaded": False,
                                           "ruta": f"{fuente}/Prueba/{n:g}.cbz"}
                self.dentro[i * 1000 + k] = cual
        for x in ("", "-wal", "-shm"):
            if os.path.exists(h.BD + x):
                os.remove(h.BD + x)
        h.abrir().close()
        b.guardar_estado({"series": [serie]})
        de = lambda i, solo_bajados=False: [dict(c) for c in self.caps.values() if c["id"] // 1000 == i and (c["isDownloaded"] or not solo_bajados)]
        caso.cambiar(b, capitulos=lambda i, refrescar=True, timeout=120: de(i), capitulos_y_rutas=de, gql=self.gql, cola=lambda: [], arrancar_descargas=lambda: True,
                     sin_revisar=lambda ids=None: self.consulta("SELECT ruta FROM capitulo WHERE revisado IS NULL"), AVISOS=[])
        caso.cambiar(h, actualizar=lambda **k: None)
        caso.cambiar(r, paginas_web=lambda c: ["x"] * 16, huellas_web=lambda c, cuantas=10: h.Capitulo(hs=DE_VERDAD[self.dentro[c["id"]]][3:13]))
        caso.cambiar(r.subprocess, run=lambda *a, **k: None)             # el escaneo de Kavita

    def consulta(self, sql, *valores):
        with contextlib.closing(h.abrir()) as db, db:
            return db.execute(sql, valores).fetchall()

    def gql(self, q, v=None, **_):
        for i in v["ids"]:
            c = self.caps[i]
            c["isDownloaded"] = "{enqueueChapterDownloads" in q
            if c["isDownloaded"]:
                self.consulta("INSERT OR REPLACE INTO capitulo(ruta, paginas, ilegibles, alto, idioma, h) VALUES(?,16,0,16,'es',?)", c["ruta"], h.empaqueta(DE_VERDAD[self.dentro[i]]))
            else:
                self.consulta("DELETE FROM capitulo WHERE ruta=?", c["ruta"])

    def estado(self):
        with open(b.ESTADO, encoding="utf-8") as f:
            return f.read(), [i for i, c in self.caps.items() if c["isDownloaded"]], b.sin_revisar()

    def resultado(self):
        """{número: (capítulo de verdad, fuente)} cuando ya no queda nada que hacer."""
        self.salida = io.StringIO()
        with contextlib.redirect_stdout(self.salida):
            for _ in range(200):
                antes = self.estado()
                b.sincronizar_serie(b.leer_estado()["series"][0], set(), refrescar=False)
                r.nuevos()
                if self.estado() == antes:
                    break
            else:
                raise AssertionError("no acaba nunca:\n" + self.salida.getvalue()[-1500:])
            serie = b.leer_estado()["series"][0]
            return {c["chapterNumber"]: (self.dentro[c["id"]], m["fuente"]) for c, m in b.plan_serie(serie, False)[0] if c["isDownloaded"]}


def seguidos(a, z, mas=0):
    return {n: n + mas for n in range(a, z + 1)}


class Numeracion(Caso):
    """Con los defectos que se ven en las fuentes, que cada número acabe siendo el capítulo que es."""

    def comprueba(self, hasta, de_espana=(), **fuentes):
        mundo = Mundo(self, **fuentes)
        res = mundo.resultado()
        registro = mundo.salida.getvalue()
        self.assertEqual({}, {n: v for n, v in res.items() if n == int(n) and v[0] != n}, registro)
        self.assertEqual([], [n for n in range(1, hasta + 1) if n not in res], registro)
        self.assertEqual([], [n for n in de_espana if not res[n][1].endswith(" ES")], registro)
        self.assertEqual([], b.sin_revisar())
        return res, registro

    def test_todas_iguales(self):
        _, registro = self.comprueba(40, range(1, 31), Una_ES=seguidos(1, 30), Otra=seguidos(1, 40))
        self.assertNotIn(" es el ", registro)
        self.assertNotIn("repite", registro)

    def test_a_la_de_espana_le_falta_uno_y_sigue_desplazada_hasta_el_final(self):
        self.comprueba(60, [*range(1, 4), *range(20, 50), *range(51, 60)], Una_ES=seguidos(1, 3) | seguidos(20, 49) | seguidos(50, 58, 1), Otra=seguidos(1, 60))

    def test_le_falta_uno_y_repite_otro_despues(self):
        """El 30 no está; el 30, el 31 y el 32 son el 31, el 32 y el 33, y el 33 está otra vez."""
        self.comprueba(60, [*range(1, 30), *range(31, 51)], Una_ES=seguidos(1, 29) | seguidos(30, 32, 1) | seguidos(33, 50), Otra=seguidos(1, 60))

    def test_las_dos_cosas_y_en_dos_fuentes_de_espana(self):
        espana = seguidos(1, 3) | seguidos(15, 29) | seguidos(30, 32, 1) | seguidos(33, 49) | seguidos(50, 58, 1)
        self.comprueba(62, [*range(1, 4), *range(15, 30), *range(31, 50), *range(51, 60)], Una_ES=espana, Dos_ES=dict(espana), Otra=seguidos(1, 62))

    def test_la_latina_cuenta_un_extra_como_entero(self):
        """Lo que en una es el 20.5, en la otra es el 21, y de ahí en adelante va uno por delante."""
        res, _ = self.comprueba(50, range(1, 41), Una_ES=seguidos(1, 20) | {20.5: 70} | seguidos(21, 40), Otra=seguidos(1, 20) | {21: 70} | seguidos(22, 51, -1))
        self.assertEqual(70, res[20.5][0])

    def test_un_extra_no_quita_el_sitio_al_de_verdad(self):
        res, _ = self.comprueba(45, range(1, 21), Una_ES=seguidos(1, 20), Una=seguidos(1, 29) | {30: 70} | seguidos(31, 46, -1), Dos=seguidos(1, 45), Tres=seguidos(1, 45))
        self.assertEqual(70, res[29.5][0])

    def test_de_dos_extras_iguales_el_numero_mas_usado(self):
        base = seguidos(1, 20)
        res, registro = self.comprueba(20, Una=base | {8.2: 70}, Dos=base | {9.5: 70}, Tres=base | {9.5: 70})
        self.assertEqual([9.5], [n for n in res if n != int(n)])
        self.assertEqual(1, registro.count("| 8.2 Una | repetido |"), registro)

    def test_un_extra_que_repite_su_capitulo_se_aparta_una_sola_vez(self):
        res, registro = self.comprueba(20, Una=seguidos(1, 20) | {5.5: 5}, Otra=seguidos(1, 20) | {5.5: 5})
        self.assertNotIn(5.5, res)
        self.assertEqual(1, registro.count("| 5.5 Una | repetido |"), registro)
        self.assertNotIn("de Otra", registro, "a la otra ni se le pide")

    def test_la_primera_parte_con_dos_numeros(self):
        """Un capítulo partido que en unas fuentes es el 10 y el 10.2, y en otras el 10.1 y el 10.2."""
        partido = lambda n: seguidos(1, 9) | {n: 10, 10.2: 70} | seguidos(11, 25)
        for espana, latina in ((10.1, 10), (10, 10.1)):
            for ya_bajada in (False, True):
                mundo = Mundo(self, Una_ES=partido(espana), Otra=partido(latina))
                if ya_bajada:
                    mundo.gql("{enqueueChapterDownloads", {"ids": [i for i in mundo.caps if i // 1000 == 2]})
                res = mundo.resultado()
                self.assertEqual({espana: (10, "Una ES"), 10.2: (70, "Una ES")}, {n: v for n, v in res.items() if 10 <= n < 11}, mundo.salida.getvalue())
                self.assertEqual(1, sum(c["isDownloaded"] and mundo.dentro[i] == 10 for i, c in mundo.caps.items()), "no queda dos veces")

    def test_entre_latinas(self):
        self.comprueba(56, Una=seguidos(1, 40), Otra=seguidos(1, 24) | seguidos(25, 55, 1))


class Idioma(Caso):
    def idioma(self, *paginas, oriental=False):
        """Lo que dice de un capítulo con esas (palabras españolas, inglesas) en cada página."""
        self.cambiar(r, por_pagina=lambda datos: [paginas[i] for i, in datos], oriental=lambda datos: oriental)
        return r.idioma(len(paginas), lambda i: (i,))[0]

    def test_se_decide_por_paginas_y_no_solo_por_palabras(self):
        self.assertEqual("es", self.idioma(*[(8, 0)] * 20))
        self.assertEqual("en", self.idioma(*[(0, 8)] * 20))
        self.assertEqual("es", self.idioma(*[(6, 0)] * 9, (0, 60), *[(6, 0)] * 10), "se quedó una página en inglés")
        self.assertEqual("en", self.idioma(*[(0, 9)] * 9, (40, 0), *[(0, 9)] * 10), "sin traducir, con un aviso en español")

    def test_casi_sin_texto(self):
        self.assertEqual("ja", self.idioma(*[(0, 0)] * 20, oriental=True))
        self.assertEqual("", self.idioma(*[(0, 0)] * 20), "puede ser de pura acción")
        self.assertEqual("es", self.idioma(*[(8, 0)] * 20, oriental=True), "traducido, aunque se vean rótulos en japonés")

    def test_en_japones_tienen_que_estar_al_menos_dos_paginas(self):
        def lee(*seguras):
            self.cambiar(r, png=lambda datos, alto: datos, tesseract=lambda datos, *_: f"Script: Japanese\nScript confidence: {datos}")
            return r.oriental(seguras)
        self.assertTrue(lee(1.1, 0.9, 0, 0))
        self.assertFalse(lee(3.5, 0, 0, 0), "una sola puede ser la portada")
        self.assertFalse(lee(0.5, 0.5, 0.2, 0))

    def test_sin_tesseract_no_se_juzga(self):
        self.cambiar(r.subprocess, run=mock.Mock(side_effect=FileNotFoundError("tesseract")))
        pagina = imagen((1, 1))
        self.assertEqual(("", 0), r.idioma(20, lambda i: pagina))

    @unittest.skipUnless(shutil.which("tesseract"), "hace falta Tesseract, que está en la imagen")
    def test_lee_de_verdad(self):
        es = escrita("cuando llegamos todo estaba muy oscuro pero nadie dijo nada porque siempre hay algo que hacer antes de entrar "
                     "y nosotros solo tenemos una noche para encontrar el faro entre los hombres que nunca quieren hablar con nadie")
        en = escrita("when they came here nobody was there but you know what this was about because she would never let them see "
                     "the lighthouse and now we have to go back from the island before they get out with all that was in the house")
        self.assertEqual("es", r.idioma(12, lambda i: es)[0])
        self.assertEqual("en", r.idioma(12, lambda i: en)[0])


class Incompleto(Caso):
    def mira(self, n, paginas, *otras, **serie):
        """Qué se dice de un capítulo de [paginas] páginas, en una serie de 20 por capítulo, si en las demás fuentes tiene [otras]."""
        suyo = types.SimpleNamespace(n=n, alto=paginas, paginas=paginas, ilegibles=0, tira=False, c={"id": 0, "n": n, "manga": 1})
        falsa = types.SimpleNamespace(s=serie, disco=[types.SimpleNamespace(n=k, alto=20) for k in range(195, 206)] + [suyo], fuente=lambda o: "Otra",
                                      otros=lambda c: [{"id": i} for i in range(len(otras))], es_espana=lambda c: False)
        self.cambiar(r, paginas_web=lambda o: ["p"] * otras[o["id"]])
        return [o[2] for o in r.Serie.incompleto(falsa, suyo)]

    def test_uno_corto_se_compara_con_las_demas(self):
        self.assertEqual(["incompleto"], self.mira(200, 9, 20, 21))
        self.assertEqual([], self.mira(200, 9, 9, 10))

    def test_los_especiales_del_final_no_son_el_mismo_en_todas(self):
        """Pasado el final de la obra, cada fuente numera los suyos a su manera."""
        acaba = lambda n: {"obra": {"id": "al1", "estado": "terminada", "capitulos": n}}
        self.assertEqual(["incompleto"], self.mira(206, 13, 22, 23))
        self.assertEqual([], self.mira(206, 13, 22, 23, **acaba(205)))
        self.assertEqual(["incompleto"], self.mira(200, 9, 20, 21, **acaba(205)))
        self.assertEqual(["incompleto"], self.mira(206, 13, 22, 23, **acaba(None)), "si no se sabe dónde acaba, se comparan")


class Tramos(unittest.TestCase):
    def test_se_suman_y_se_parten(self):
        s, c = {}, lambda n: {"manga": 1, "suyo": n}
        r.desfase(s, c(50), 1)
        r.desfase(s, c(20), 1, 22)
        self.assertEqual([{"desde": 20, "hasta": 22.999, "suma": 1}, {"desde": 50, "suma": 1}], s["numeracion"]["desfases"]["1"])
        r.desfase(s, c(60), 1)
        r.desfase(s, c(20), -1, 22)
        self.assertEqual([{"desde": 50, "hasta": 59.999, "suma": 1}, {"desde": 60, "suma": 2}], s["numeracion"]["desfases"]["1"])


class Dobles(Caso):
    def quedan(self, paginas):
        """Las páginas que deja en un capítulo que trae estas, y cuántas dice su ficha que tiene."""
        with tempfile.TemporaryDirectory() as carpeta:
            self.cambiar(r, BIBLIO=carpeta)
            ruta = os.path.join(carpeta, "c.cbz")
            with zipfile.ZipFile(ruta, "w") as z:
                for i, p in enumerate(paginas, 1):
                    z.writestr(f"{i:03}.jpg", p * 50)
                z.writestr("ComicInfo.xml", f"<PageCount>{len(paginas)}</PageCount>")
            with contextlib.redirect_stdout(io.StringIO()):
                r.quitar_doble("c.cbz")
            with zipfile.ZipFile(ruta) as z:
                return "".join(z.read(n).decode()[0] for n in h.paginas(z)), int(re.search(r"\d+", z.read("ComicInfo.xml").decode())[0])

    def test_el_capitulo_que_viene_dos_veces_se_queda_en_una(self):
        self.assertEqual(("abcde", 5), self.quedan("abcdeabcde"))
        self.assertEqual(("abc", 3), self.quedan("abcabcabc"))

    def test_lo_que_solo_se_parece_no_se_toca(self):
        for paginas in ("abcdeabcdf", "abcdeabcd", "xabcdxabcde", "aaaaaaaa", "abab"):
            self.assertEqual((paginas, len(paginas)), self.quedan(paginas))


# ---------------------------------------------------------------- con archivos

@functools.lru_cache(None)
def imagen(contenido, ancho=320, proporcion=1.42):
    """Una página inventada. Con el mismo [contenido] es la misma, aunque tenga otro tamaño: así son dos escaneados del mismo capítulo."""
    cuadros = np.random.default_rng(contenido).integers(0, 256, (round(16 * proporcion), 16), dtype=np.uint8)
    f = io.BytesIO()
    Image.fromarray(cuadros).resize((ancho, round(ancho * proporcion)), Image.NEAREST).save(f, "JPEG", quality=85)
    return f.getvalue()



def capitulo(cual, paginas=12, ancho=320, proporcion=1.42):
    return [imagen((cual, i), ancho, proporcion) for i in range(paginas)]


class Biblioteca:
    """Lo que tiene un Suwayomi: las fichas de cada fuente con sus capítulos, y la carpeta en la que los deja."""
    FUENTES = {"111": ("Uno", "es"), "222": ("Dos", "es-419"), "444": ("Cuatro", "es"), "555": ("Cinco", "es")}

    def __init__(self, carpeta):
        self.carpeta, self.fichas, self.caps = carpeta, {}, {}

    def ficha(self, ident, fuente, titulo, capitulos):
        """[capitulos]: {número: páginas}. El identificador de cada uno es el de la ficha y su número: 7015 es el 1.5 de la 7."""
        self.fichas[ident] = {"id": ident, "title": titulo, "fuente": fuente, "thumbnailUrl": None}
        for n, paginas in capitulos.items():
            i = ident * 1000 + round(n * 10)
            self.caps[i] = {"id": i, "chapterNumber": float(n), "name": f"Capítulo {n:g}", "scanlator": None, "isDownloaded": False, "paginas": paginas}

    def de(self, ident, bajados=False):
        return [{k: v for k, v in c.items() if k != "paginas"} for i, c in self.caps.items() if i // 1000 == ident and (c["isDownloaded"] or not bajados)]

    def ruta(self, i):
        f = self.fichas[i // 1000]
        nombre, lengua = self.FUENTES[f["fuente"]]
        return os.path.join(self.carpeta, f"{nombre} ({lengua.upper()})", f["title"], self.caps[i]["name"] + ".cbz")

    def bajar(self, i):
        c, ruta = self.caps[i], self.ruta(i)
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with zipfile.ZipFile(ruta, "w") as z:
            for k, datos in enumerate(c["paginas"], 1):
                z.writestr(f"{k:03}.jpg", datos)
            z.writestr("ComicInfo.xml", f"<ComicInfo><Title>{c['name']}</Title><Series>{self.fichas[i // 1000]['title']}</Series>"
                                        f"<Number>{c['chapterNumber']:g}</Number></ComicInfo>")
        c["isDownloaded"] = True

    def borrar(self, i):
        os.remove(self.ruta(i))
        self.caps[i]["isDownloaded"] = False

    def en_disco(self):
        """{fuente: números que tienen sus archivos}"""
        res = {}
        for i, c in self.caps.items():
            if os.path.exists(self.ruta(i)):
                res.setdefault(self.FUENTES[self.fichas[i // 1000]["fuente"]][0], []).append(c["chapterNumber"])
        return res

    def paginas(self, i):
        with zipfile.ZipFile(self.ruta(i)) as z:
            return len(z.namelist()) - 1

    def dentro(self, i, etiqueta):
        with zipfile.ZipFile(self.ruta(i)) as z:
            return re.search(f"<{etiqueta}>(.*?)</{etiqueta}>", z.read("ComicInfo.xml").decode())[1]


class Suwayomi(test_buscador.Suwayomi):
    """Uno que baja de verdad: lo que se pide queda en la biblioteca, y lo que se borra desaparece."""
    biblioteca = None

    def do_GET(self):
        if self.path.startswith("/pagina/"):
            _, _, i, pagina = self.path.split("/")
            return self.enviar(self.biblioteca.caps[int(i)]["paginas"][int(pagina)], "image/jpeg")
        super().do_GET()

    def contestar(self, q, v):
        s, ident = self.biblioteca, v.get("i") or v.get("id")
        if "{sources{" in q:
            return {"sources": {"nodes": [{"id": i, "name": n, "lang": l} for i, (n, l) in s.FUENTES.items()]}}
        if "fetchSourceManga" in q:
            return {"fetchSourceManga": {"hasNextPage": False, "mangas": [f for f in s.fichas.values() if f["fuente"] == v["s"]]}}
        if "fetchChapterPages" in q:
            return {"fetchChapterPages": {"pages": [f"/pagina/{ident}/{k}" for k in range(len(s.caps[ident]["paginas"]))]}}
        if "fetchChapters" in q:
            return {"fetchChapters": {"chapters": s.de(ident)}}
        if "manga(id:" in q or "chapters(condition" in q:
            f = s.fichas[ident]
            nombre, lengua = s.FUENTES[f["fuente"]]
            return {"manga": f | {"inLibrary": True, "source": {"id": f["fuente"], "name": nombre, "lang": lengua}},
                    "chapters": {"nodes": s.de(ident, "isDownloaded:true" in q)}}
        if "{enqueueChapterDownloads" in q or "{deleteDownloadedChapters" in q:
            for i in v["ids"]:
                (s.bajar if "enqueue" in q else s.borrar)(i)
        return {"downloadStatus": {"state": "STARTED", "queue": []}, "extensions": {"nodes": []}, "mangas": {"nodes": []}}


class ConArchivos(test_buscador.ConServicios):
    SUWAYOMI = Suwayomi

    def setUp(self):
        super().setUp()
        self.s = Suwayomi.biblioteca = Biblioteca(os.path.join(self.biblioteca, "mangas"))
        self.env["PATH"] = self.tmp.name

    def hacer(self, programa, *args, **env):
        x = self.orden(programa, *args, **env)
        self.assertEqual((0, ""), (x.returncode, x.stderr), x.stdout)
        return x.stdout

    def revisar(self, *args, **env):
        return self.hacer("revisar-capitulos.py", *(args or ["--nuevos"]), **env)

    def serie(self):
        with open(os.path.join(self.datos, "series.json"), encoding="utf-8") as f:
            return json.load(f)["series"][0]

    def escaneos(self):
        return [p.split("libraryId=")[1] for p, _ in test_buscador.Kavita.pedidos if "/scan" in p]


class Programas(ConArchivos):
    """Los programas de verdad, uno detrás de otro. Sin Tesseract: el texto se prueba aparte."""

    def test_lo_nuevo_no_se_ensena_hasta_que_esta_revisado_y_con_su_titulo(self):
        self.revisar()                                                          # crea la base de datos
        self.s.ficha(7, "111", "El último faro", {n: capitulo(n) for n in (1, 2, 3)})
        self.s.ficha(8, "222", "El Ultimo Faro", {n: capitulo(n, ancho=400) for n in range(1, 7)})
        self.hacer("manga-add.py", "El último faro")
        self.assertEqual({"Uno": [1, 2, 3], "Dos": [4, 5, 6]}, self.s.en_disco())
        self.hacer("kavita-escanear.py")
        self.assertEqual(["2&force=false"], self.escaneos(), "solo las novelas: los mangas están sin revisar")
        self.assertEqual("El Ultimo Faro", self.s.dentro(8040, "Series"))

        vistos = []

        class Testigo(list):
            def append(yo, pedido):
                if "/scan?libraryId=1" in pedido[0]:
                    vistos.append(self.s.dentro(8040, "Series"))
                list.append(yo, pedido)
        with mock.patch.object(test_buscador.Kavita, "pedidos", Testigo()):
            self.assertIn("revisados 6, con problemas 0", self.revisar())
            self.assertEqual(["1&force=true"], self.escaneos())
        self.assertEqual(["El último faro"], vistos, "cuando Kavita lo mira, ya tiene el título de su serie")
        self.assertGreaterEqual(os.path.getmtime(os.path.join(self.datos, ".escaneo-mangas")), os.path.getmtime(self.s.ruta(8040)),
                                "si no, parecería que ha vuelto a cambiar y se escanearía otra vez")
        self.assertEqual([], [x for x in ("descartados", "numeracion", "descartar") if self.serie().get(x)])

    def test_lo_incompleto_se_pide_a_otra_y_no_se_borra_hasta_tenerla_revisada(self):
        malo = capitulo(4)
        malo[5] = b"esto no es una imagen"
        self.s.ficha(7, "111", "El último faro", {n: capitulo(n) for n in range(1, 7)} | {4: malo})
        self.s.ficha(8, "222", "El Ultimo Faro", {n: capitulo(n, ancho=400) for n in range(1, 7)})
        self.hacer("manga-add.py", "El último faro")
        self.assertIn("4 Uno ES | incompleto | tiene páginas que no se abren", self.revisar())
        self.assertEqual({"Uno": [1, 2, 3, 4, 5, 6], "Dos": [4]}, self.s.en_disco())
        self.revisar()
        self.assertEqual({"Uno": [1, 2, 3, 5, 6], "Dos": [4]}, self.s.en_disco())
        self.assertEqual("incompleto", self.serie()["descartados"]["7040"]["motivo"])

    def test_repetido_y_aceptarlo_de_todas_formas(self):
        self.s.ficha(8, "222", "El último faro", {n: capitulo(n) for n in range(1, 5)} | {5: capitulo(4, ancho=400)})
        self.hacer("manga-add.py", "El último faro")
        antes = self.serie()
        self.assertIn("descartar 5 [Dos]: repetido repite el 4 (Dos)", self.revisar("--informe", "ultimo faro"))
        self.assertEqual((antes, {"Dos": [1, 2, 3, 4, 5]}), (self.serie(), self.s.en_disco()), "el informe no cambia nada")
        self.assertIn("5: repite el 4 (Dos) [8050]", self.revisar())
        self.assertEqual({"Dos": [1, 2, 3, 4]}, self.s.en_disco())
        self.hacer("manga-add.py", "--sincronizar")
        self.assertEqual({"Dos": [1, 2, 3, 4]}, self.s.en_disco(), "no se vuelve a pedir")

        self.assertIn("Aceptado", self.revisar("--aceptar", "8050"))
        self.hacer("manga-add.py", "--sincronizar")
        self.revisar()
        self.assertEqual({"Dos": [1, 2, 3, 4, 5]}, self.s.en_disco())
        self.assertEqual(([8050], {}), (self.serie()["aceptados"], self.serie()["descartados"]))

    def test_aceptar_un_extra_que_se_dio_por_repetido(self):
        self.s.ficha(8, "222", "El último faro", {n: capitulo(n) for n in range(1, 5)} | {2.5: capitulo(2, ancho=400)})
        self.hacer("manga-add.py", "El último faro")
        self.assertIn("2.5: repite el 2 (Dos) [8025]", self.revisar())
        self.assertEqual(({"Dos": [1, 2, 3, 4]}, [2.5]), (self.s.en_disco(), self.serie()["descartar"]))
        self.revisar("--aceptar", "8025")
        self.hacer("manga-add.py", "--sincronizar")
        self.revisar()
        self.assertEqual({"Dos": [1, 2, 3, 4, 2.5]}, self.s.en_disco())

    def test_el_que_es_de_otra_obra(self):
        for i, (fuente, ancho) in enumerate((("222", 320), ("444", 360), ("555", 400)), 7):
            self.s.ficha(i, fuente, "El último faro", {n: capitulo(n, ancho=ancho) for n in range(1, 9 - i % 7)})
        self.s.caps[7040]["paginas"] = capitulo(904, paginas=40)
        self.hacer("manga-add.py", "El último faro")
        self.assertIn("4 Dos | otra obra | no es de esta serie", self.revisar())
        self.assertEqual({"Dos": [1, 2, 3, 5, 6, 7, 8], "Cuatro": [4]}, self.s.en_disco())

    def test_la_que_cuenta_los_extras_como_capitulos_no_entra(self):
        """Lo dicen las páginas: el 3 de la 444 es un extra, y de ahí en adelante va uno por delante. Parecía la más completa."""
        self.s.ficha(7, "444", "El último faro", {n: capitulo({1: 1, 2: 2, 3: 70}.get(n, n - 1), ancho=360) for n in range(1, 10)})
        self.s.ficha(8, "222", "El último faro", {n: capitulo(n) for n in range(1, 9)})
        self.s.ficha(9, "555", "El último faro", {n: capitulo(n, ancho=400) for n in range(1, 8)})
        self.assertIn("Cuatro: sus números no son los de las demás", self.hacer("manga-add.py", "El último faro"))
        self.assertEqual(["Dos", "Cinco"], [m["fuente"] for m in self.serie()["latam"]])
        self.assertEqual({"Dos": [1, 2, 3, 4, 5, 6, 7, 8]}, self.s.en_disco())

    def test_paginas_pegadas_en_tiras(self):
        self.s.ficha(8, "222", "El último faro", {n: capitulo(n) for n in range(1, 9)} | {n: capitulo(n, paginas=3, proporcion=7.1) for n in (4, 5)})
        self.s.ficha(9, "444", "El último faro", {n: capitulo(n, ancho=400) for n in range(1, 7)})
        self.hacer("manga-add.py", "El último faro")
        self.assertIn("4 Dos | tiras | son páginas pegadas en tiras largas; Cuatro las tiene sueltas", self.revisar())
        self.revisar()
        self.assertEqual({"Dos": [1, 2, 3, 6, 7, 8], "Cuatro": [4, 5]}, self.s.en_disco())

    def test_el_numero_corregido_llega_a_la_ficha_que_lee_kavita(self):
        """A la de España le falta el 4 y sigue como si nada: su 4 es el 5, y su 5, el 6."""
        self.s.ficha(7, "111", "El último faro", {n: capitulo(n if n < 4 else n + 1) for n in range(1, 6)})
        self.s.ficha(8, "222", "El Ultimo Faro", {n: capitulo(n, ancho=400) for n in range(1, 10)})
        self.hacer("manga-add.py", "El último faro")
        for _ in range(4):
            self.revisar()
        self.assertEqual({"Uno": [1, 2, 3, 4, 5], "Dos": [4, 7, 8, 9]}, self.s.en_disco())
        self.assertEqual({7030: "3", 7040: "5", 7050: "6", 8040: "4", 8070: "7"}, {i: self.s.dentro(i, "Number") for i in (7030, 7040, 7050, 8040, 8070)})
        self.assertEqual(("Capítulo 5", "Capítulo 4"), (self.s.dentro(7040, "Title"), self.s.dentro(8040, "Title")))
        self.assertEqual({"El último faro"}, {self.s.dentro(i, "Series") for i in (7040, 8040, 8070)})

    def test_cuando_sale_en_espana(self):
        self.s.ficha(8, "222", "El último faro", {n: capitulo(n) for n in range(1, 7)})
        self.hacer("manga-add.py", "El último faro")
        self.revisar()
        self.assertNotIn("España", self.revisar("--espana"))
        self.s.ficha(7, "111", "El Último Faro", {n: capitulo(n, ancho=400) for n in range(1, 5)})
        self.assertIn("ya está en español de España en Uno ES (4 capítulos)", self.revisar("--espana", "10"))
        self.hacer("manga-add.py", "--sincronizar")
        self.assertEqual({"Uno": [1, 2, 3, 4], "Dos": [1, 2, 3, 4, 5, 6]}, self.s.en_disco(), "los nuevos están sin revisar")
        self.revisar()
        self.assertEqual({"Uno": [1, 2, 3, 4], "Dos": [5, 6]}, self.s.en_disco())

    def test_si_en_espana_numeran_de_otra_forma_solo_se_avisa_una_vez(self):
        self.s.ficha(8, "222", "El último faro", {n: capitulo(n) for n in range(1, 7)})
        self.hacer("manga-add.py", "El último faro")
        self.revisar()
        self.s.ficha(7, "111", "El Último Faro", {n: capitulo(n + 2, ancho=400) for n in range(1, 5)})
        self.assertIn("no numera igual y no se ha añadido", self.revisar("--espana"))
        self.assertNotIn("AVISO", self.revisar("--espana"))
        self.assertEqual([], self.serie()["espana"])

    def test_quita_lo_que_no_es_del_comic_solo_si_se_pide(self):
        comic, otras = capitulo(1, paginas=5, proporcion=4), capitulo(900, paginas=3)
        self.s.ficha(9, "444", "El último faro", {1: comic + otras})
        self.hacer("manga-add.py", "El último faro")
        self.revisar()
        self.assertEqual(8, self.s.paginas(9010))
        self.s.borrar(9010)
        self.revisar()                                                          # olvida el que había
        self.s.bajar(9010)
        self.assertIn("quitadas 3 imágenes que no son del cómic", self.revisar(FUENTES_CON_SOBRAS="444"))
        self.assertEqual(5, self.s.paginas(9010))

    def test_el_que_viene_dos_veces_en_el_mismo_archivo(self):
        self.s.ficha(8, "222", "El último faro", {n: capitulo(n) for n in range(1, 7)} | {4: capitulo(4) * 2})
        self.hacer("manga-add.py", "El último faro")
        salida = self.revisar()
        self.assertIn("estaba 2 veces seguidas: quitadas 12 páginas", salida)
        self.assertIn("revisados 6, con problemas 0", salida)
        self.assertEqual((12, [1, 2, 3, 4, 5, 6]), (self.s.paginas(8040), self.s.en_disco()["Dos"]))

    def test_un_archivo_roto_no_para_la_revision(self):
        self.s.ficha(9, "444", "El último faro", {n: capitulo(n, paginas=5, proporcion=4) for n in (1, 3, 4)} | {2: [b"nada"] * 6})
        self.hacer("manga-add.py", "El último faro")
        with open(self.s.ruta(9030), "wb") as f:
            f.write(b"esto no es un CBZ")
        self.assertIn("2 Cuatro | incompleto | tiene páginas que no se abren", self.revisar(FUENTES_CON_SOBRAS="444"))


class EnElMismoProceso(ConArchivos):
    def revisora(self, **cosas):
        """revisar-capitulos.py con los archivos de la prueba, y con esas cosas cambiadas."""
        self.enterContext(mock.patch.dict(os.environ, self.env))
        m = cargar("revisar-capitulos.py", self.datos, BIBLIOTECA=self.biblioteca, SUWAYOMI_URL=self.env["SUWAYOMI_URL"])
        for modulo, cambios in ((m.h, {"BD": os.path.join(self.datos, "revision.db"), "BIBLIO": m.BIBLIO, "Pool": ThreadPool}), (m, cosas)):
            for nombre, valor in cambios.items():
                self.enterContext(mock.patch.object(modulo, nombre, valor))
        return m


class EnEspana(EnElMismoProceso):
    def test_se_busca_por_los_titulos_que_le_conocen_los_catalogos(self):
        self.s.ficha(8, "222", "El último faro", {n: capitulo(n) for n in range(1, 7)})
        self.hacer("manga-add.py", "El último faro")
        self.revisar()
        self.s.ficha(7, "111", "The Last Lighthouse", {n: capitulo(n, ancho=400) for n in range(1, 5)})
        self.assertNotIn("España", self.revisar("--espana"), "sin los catálogos no se sabe que es la misma")

        m, hay = self.revisora(), Catalogos()
        hay.media(1, "Saigo no Toudai", "The Last Lighthouse", "El último faro")
        self.enterContext(mock.patch.multiple(m.b.cat, pedir=hay.pedir, CACHE=os.path.join(self.datos, "obras.json")))
        with contextlib.closing(m.h.abrir()) as db:
            hallado = m.en_espana(self.serie(), [{"id": "111", "name": "Uno"}], db)
        self.assertEqual([({"id": 7, "titulo": "The Last Lighthouse", "fuente": "Uno ES"}, 4, 4, 4)], hallado, "sus cuatro capítulos son los mismos")


class SinTraducir(EnElMismoProceso):
    """Con lo que «lee» Tesseract en cada página ya puesto."""

    def test_se_pide_a_otra_fuente_y_el_malo_se_borra(self):
        lengua = {}

        def escrito(cual, en, **mas):
            paginas = capitulo(cual, **mas)
            lengua.update(dict.fromkeys(paginas, en))
            return paginas
        self.s.ficha(7, "111", "El último faro", {n: escrito(n, {2: "ja", 3: "en"}.get(n, "es")) for n in range(1, 6)})
        self.s.ficha(8, "222", "El último faro", {n: escrito(n, "ja" if n == 2 else "es", ancho=400) for n in range(1, 6)})
        self.hacer("manga-add.py", "El último faro")
        palabras = {"es": ["cuando", "nadie", "nosotros", "siempre"], "en": ["when", "they", "would", "never", "them"], "ja": []}
        m = self.revisora(leer=lambda datos: palabras[lengua[datos]], oriental=lambda datos: sum(lengua[d] == "ja" for d in datos) >= 2)
        with contextlib.redirect_stdout(io.StringIO()) as salida:
            m.nuevos()
            self.assertEqual({"Uno": [1, 4, 5], "Dos": [2, 3]}, self.s.en_disco(), salida.getvalue())
            m.nuevos()
        self.assertIn("2 Uno ES | idioma | está sin traducir, en japonés o coreano", salida.getvalue())
        self.assertIn("3 Uno ES | idioma | está en inglés", salida.getvalue())
        self.assertEqual({"Uno": [1, 4, 5], "Dos": [3]}, self.s.en_disco(), "el 2 tampoco lo tiene traducido la otra: se probará otro día")


if __name__ == "__main__":
    unittest.main()
