"""Pruebas de catalogo.py, sin red: qué obra es la que se busca, cómo se llama y en qué capítulo acaba, con lo que contestarían los catálogos."""
import contextlib, io, os, re, tempfile, time, types, unittest, urllib.error
from unittest import mock

import catalogo as c


class Catalogos:
    """AniList, MangaUpdates y MangaDex de mentira: contestan con la forma de los de verdad, y apuntan a quién se ha preguntado."""

    def __init__(self):
        self.anilist, self.mangaupdates, self.mangadex, self.preguntas = [], [], [], []

    def media(self, ident, romaji, ingles=None, *otros, pop=9, adulto=False, caps=None, año=2016, pais="JP", estado="FINISHED", etiquetas=()):
        """Una obra de AniList."""
        self.anilist.append({"id": ident, "title": {"romaji": romaji, "english": ingles}, "synonyms": list(otros), "format": "MANGA", "status": estado,
                             "chapters": caps, "startDate": {"year": año}, "popularity": pop, "isAdult": adulto, "countryOfOrigin": pais,
                             "coverImage": {"large": f"https://s4.anilist.co/{ident}.jpg"}, "tags": [{"name": n, "rank": r} for n, r in etiquetas],
                             "staff": {"edges": [{"role": "Story & Art", "node": {"name": {"full": "Fulano"}}}, {"role": "Assistant", "node": {"name": {"full": "Mengano"}}}]}})

    def serie(self, buscando, ident, titulo, *otros, tipo="Manga", año="2016", **mas):
        """Una de MangaUpdates, que sale al buscar [buscando]."""
        self.mangaupdates.append((c.normalizar(buscando), {"hit_title": re.sub(r" \(.*\)", "", titulo), "record": {
            "series_id": ident, "title": titulo, "type": tipo, "year": año, "associated": [{"title": t} for t in otros]} | mas}))

    def pedir(self, url, datos=None, timeout=0):
        self.preguntas.append(url.split("/")[2])
        if "anilist" in url:
            v = datos["variables"]
            if isinstance(v.get("i"), list):
                return {"data": {"Page": {"media": [m for m in self.anilist if m["id"] in v["i"]][:50]}}}
            if "i" in v:
                return {"data": {"Media": next(m for m in self.anilist if m["id"] == v["i"])}}
            hay = {k: [m for m in self.anilist if any(c.normalizar(t) in c.normalizar(x or "") for x in (*m["title"].values(), *m["synonyms"]))] for k, t in v.items()}
            return {"data": {f"{p}{k[1:]}": {"media": x} for k, x in hay.items() for p in "pq"}}
        if "mangadex" in url:
            return {"data": [{"attributes": x} for x in self.mangadex]}
        if datos:
            return {"results": [r for texto, r in self.mangaupdates if texto == c.normalizar(datos["search"])]}
        return next(r["record"] for _, r in self.mangaupdates if str(r["record"]["series_id"]) == url.split("/")[-1])


def ficha(ident, titulo, *otros, estado="en curso", capitulos=None, finales=(), **mas):
    """Una obra ya identificada, como las da catalogo.py."""
    return {"id": ident, "titulo": titulo, "ingles": "", "espanol": [], "otros": list(otros), "tipo": "Manga", "año": 2016, "autor": "", "estado": estado,
            "capitulos": capitulos, "finales": list(finales), "adultos": False, "imagen": "", "popularidad": 9} | mas


class ConCatalogos(unittest.TestCase):
    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.hay = Catalogos()
        for nombre, valor in (("pedir", self.hay.pedir), ("CACHE", os.path.join(carpeta.name, "obras.json"))):
            self.cambiar(nombre, valor)

    def cambiar(self, nombre, valor):
        p = mock.patch.object(c, nombre, valor)
        p.start()
        self.addCleanup(p.stop)

    def callado(self, funcion, *args):
        """El resultado y lo que ha escrito."""
        with contextlib.redirect_stdout(io.StringIO()) as f:
            return funcion(*args), f.getvalue()


class Buscar(ConCatalogos):
    def primera(self, texto):
        return next((x["titulo"] for x in c.obras(texto)), None)

    def test_la_conocida_y_no_la_primera(self):
        self.hay.media(1, "Taima no Haha", None, "Demon Slayer", pop=900, adulto=True)
        self.hay.media(2, "Kimetsu no Yaiba", "Demon Slayer: Kimetsu no Yaiba", pop=300000)
        self.assertEqual("Kimetsu no Yaiba", self.primera("demon slayer"))

    def test_la_que_se_llama_igual_aunque_haya_otra_mas_conocida(self):
        self.hay.media(1, "Monster Musume", pop=160000)
        self.hay.media(2, "MONSTER", "Monster", pop=120000)
        self.assertEqual("MONSTER", self.primera("Monster"))

    def test_una_errata_que_solo_conoce_mangaupdates(self):
        self.hay.media(1, "Berserk", "Berserk", año=1989)
        self.hay.serie("berzerk", 7, "Berserk dj - Cruel", tipo="Doujinshi")
        self.hay.serie("berzerk", 8, "Berserk (MIURA Kentarou)", año="1989")
        self.assertEqual([("al1", 8)], [(x["id"], x["mu"]) for x in c.obras("berzerk")])
        self.assertEqual(2, self.hay.preguntas.count("graphql.anilist.co"), "con la errata y, después, con el título bueno")

    def test_la_que_no_esta_en_anilist_sale_igual(self):
        self.hay.serie("rara", 9, "Rara", completed=False, latest_chapter=7)
        x = c.obras("rara")[0]
        self.assertEqual(("mu9", 7, "Manga, 2016 · en curso, va por el 7"), (x["id"], x["capitulos"], c.resumen(x)))

    def test_por_cual_va_la_que_no_ha_acabado(self):
        """AniList no lo dice."""
        self.hay.media(1, "Youjo Senki", estado="RELEASING")
        self.hay.serie("youjo senki", 5, "Youjo Senki", completed=False, latest_chapter=119)
        self.assertEqual("Manga de Fulano, 2016 · en curso, va por el 119", c.resumen(c.obras("youjo senki")[0]))

    def test_los_coreanos_por_su_nombre_en_ingles(self):
        self.hay.media(1, "Na Honjaman Level Up", "Solo Leveling", pais="KR", caps=201)
        x = c.obras("solo leveling")[0]
        self.assertEqual(("Solo Leveling", "Manhwa", ["Solo Leveling"]), (x["titulo"], x["tipo"], c.titulos(x)[0]))

    def test_si_no_responden_no_se_rompe(self):
        self.assertEqual([], c.obras("algo que no existe"))
        self.cambiar("pedir", mock.Mock(side_effect=OSError("sin red")))
        lista, dicho = self.callado(c.obras, "algo")
        self.assertEqual([], lista)
        self.assertIn("AniList no responde: sin red", dicho)
        self.assertIn("MangaUpdates no responde: sin red", dicho)

    def test_anilist_pide_esperar(self):
        veces, dormido = [], []

        def pedir(url, datos=None, timeout=0):
            veces.append(url)
            if len(veces) == 1:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": "9"}, None)
            return {"data": {"Media": 1}}
        self.cambiar("pedir", pedir)
        self.cambiar("time", types.SimpleNamespace(sleep=dormido.append, time=time.time))
        self.assertEqual(({"Media": 1}, "AniList pide esperar 9 segundos…\n"), self.callado(c.anilist, "x"))
        self.assertEqual((2, [10]), (len(veces), dormido))


class Ficha(ConCatalogos):
    def titanes(self):
        self.hay.media(53390, "Shingeki no Kyojin", "Attack on Titan", "AoT", "Shingeki no Kyojin: Before the Fall", caps=141, año=2009)
        self.hay.media(2, "Shingeki no Kyojin: Before the Fall", caps=73, año=2013)
        self.hay.serie("shingeki no kyojin", 71848480938, "Shingeki no Kyojin", "Ataque de titanes", año="2009", completed=True, latest_chapter=139)
        self.hay.mangadex.append({"title": {"en": "Attack on Titan"}, "altTitles": [{"es-la": "Ataque a los Titanes"}, {"fr": "Les Titans"}],
                                  "links": {"al": "53390", "mu": "x08qap6"}, "lastChapter": "139"})

    def test_junta_lo_que_sabe_cada_catalogo(self):
        self.titanes()
        self.assertEqual("al53390", c.obras("shingeki no kyojin")[0]["id"])
        x = c.obra("al53390")
        self.assertEqual(([141, 139, 139], 71848480938), (x["finales"], x["mu"]))
        buscar, conocidos = c.titulos(x)
        self.assertEqual(["Shingeki no Kyojin", "Attack on Titan", "Ataque a los Titanes", "Ataque de titanes"], buscar)
        self.assertNotIn("Shingeki no Kyojin: Before the Fall", conocidos, "es otra obra, aunque AniList lo dé como apodo de esta")
        self.assertEqual([139, 139, 139], [c.cuantos_son(x, t) for t in ([139, 139, 90], [139, 141], [])])

    def test_la_que_se_acaba_de_buscar_no_se_vuelve_a_pedir(self):
        self.titanes()
        c.obras("shingeki no kyojin")
        self.hay.preguntas.clear()
        c.obra("al53390")
        self.assertNotIn("graphql.anilist.co", self.hay.preguntas)
        self.cambiar("VIGENCIA", -1)                                            # pasado un día, sí
        self.assertEqual("Shingeki no Kyojin", c.obra("al53390")["titulo"])
        self.assertIn("graphql.anilist.co", self.hay.preguntas)

    def test_si_falla_un_catalogo_basta_con_los_demas(self):
        self.titanes()
        self.hay.mangadex = None
        x, dicho = self.callado(c.obra, "al53390")
        self.assertEqual(([141, 139], ["Shingeki no Kyojin", "Attack on Titan", "Ataque de titanes"]), (x["finales"], c.titulos(x)[0]))
        self.assertIn("MangaDex no responde", dicho)

    def test_varias_a_la_vez(self):
        muchas = [f"al{i}" for i in range(1, 61)]
        for i in range(1, 61):
            self.hay.media(i, f"Obra {i}")
        self.assertEqual({i: f"Obra {i[2:]}" for i in muchas}, {i: x["titulo"] for i, x in c.de_varias([*muchas, "mu9", "al999"]).items()})
        self.assertEqual(2, len(self.hay.preguntas), "AniList las da de cincuenta en cincuenta")
        self.assertEqual({}, c.de_varias(["mu9"]))
        self.assertEqual(2, len(self.hay.preguntas), "de las que no son suyas no se le pregunta")

    def test_lo_que_no_es_un_id_no_se_pide(self):
        for malo in ("", "53390", "al", "al1/../2", "xx1", "al1 mu2"):
            self.assertRaises(ValueError, c.obra, malo)
        self.assertEqual([], self.hay.preguntas)

    def test_un_titulo_en_otro_alfabeto_no_se_confunde_con_el_de_otra(self):
        """De «マッシュル-MASHLE- 番外編», que es un especial, solo quedaría «mashle»."""
        self.hay.media(1, "MASHLE", "Mashle: Magic and Muscles", "マッシュル-MASHLE-", caps=162, pop=9000)
        self.hay.media(2, "MASHLE: Tokubetsu Yomikiri", None, "マッシュル-MASHLE-  番外編", "Mashle: Especial", caps=1)
        especial = next(x for x in c.obras("mashle") if x["id"] == "al2")
        self.assertEqual(["MASHLE: Tokubetsu Yomikiri", "Mashle: Especial"], c.titulos(especial)[1])
        self.assertEqual(["Saint Seiya Ω", "Pokémon", "Đại chiến Titan", "86"],
                         c.legibles(["Saint Seiya Ω", "Pokémon", "Ванпанчмен", "Đại chiến Titan", "진격의 거인", None, "86"]))


class ComoKomf(ConCatalogos):
    """Lo que pone Komf en Kavita, por los enlaces que deja en la ficha."""
    MU, AL = "https://www.mangaupdates.com/series/1ljv3bs/death-note", "https://anilist.co/manga/30021"

    def death_note(self, dice="12 Volumes (Complete)  \n7 Bunkoban Volumes (Complete)", año="2003", **mas):
        self.hay.media(30021, "DEATH NOTE", **{"año": 2004, "etiquetas": [("Time Skip", 67), ("Detective", 96), ("Ninja", 20), ("Crime", None)]} | mas)
        self.hay.serie("death note", int("1ljv3bs", 36), "Death Note", año=año, status=dice,
                       categories=[{"category": "Notebook", "votes": 99}, {"category": "Shinigami &amp; Co", "votes": 136}])

    def ficha(self, *enlaces):
        f = c.como_komf(",".join(enlaces))
        return f.get("publicationStatus"), f.get("releaseYear"), [t["title"] for t in f.get("tags", ())]

    def test_junta_los_dos_catalogos_y_manda_el_primero(self):
        self.death_note()
        mu, al = ["Shinigami & Co", "Notebook"], ["Detective", "Time Skip"]
        self.assertEqual((4, 2003, mu + al), self.ficha("https://fuente.example/manga/7", self.MU, self.AL))
        self.assertEqual((4, 2004, al + mu), self.ficha(self.AL, self.MU))
        self.assertEqual([(4, 2003, mu), (4, 2004, al)], [self.ficha(self.MU), self.ficha(self.AL)])
        self.assertEqual({}, c.como_komf("https://fuente.example/manga/7,https://myanimelist.net/manga/21"), "lo que no se sabe no se pone")

    def test_quince_etiquetas_de_cada_uno_como_mucho(self):
        self.hay.media(30021, "x", etiquetas=[(f"E{i}", i) for i in range(50, 90)])
        self.assertEqual([f"E{i}" for i in range(89, 74, -1)], self.ficha(self.AL)[2])

    def test_el_estado_con_el_numero_de_kavita(self):
        for dice, anilist, estado in (("30 Volumes (Ongoing)", "FINISHED", 0), ("3 Volumes (Hiatus)", "RELEASING", 1), ("2 Volumes (Cancelled)", "RELEASING", 3),
                                      ("S1: 90 Chapters (Complete)\nS2: 9 Chapters (Ongoing)", "HIATUS", 1), (None, "FINISHED", 4), ("", "NOT_YET_RELEASED", 0), ("N/A", None, None)):
            self.hay.anilist.clear(), self.hay.mangaupdates.clear()
            self.death_note(dice, año=None, estado=anilist)
            self.assertEqual((estado, 2004), self.ficha(self.MU, self.AL)[:2], (dice, anilist))

    def test_la_que_ya_no_esta_en_un_catalogo(self):
        self.death_note()
        for codigo in (404, 503):
            def pedir(url, *args, **mas):
                if "mangaupdates" in url:
                    raise urllib.error.HTTPError(url, codigo, "", {}, None)
                return self.hay.pedir(url, *args, **mas)
            self.cambiar("pedir", pedir)
            if codigo == 404:
                self.assertEqual((4, 2004, ["Detective", "Time Skip"]), self.ficha(self.MU, self.AL))
            else:                   # si es que no responde, no se queda a medias
                self.assertRaises(urllib.error.HTTPError, self.ficha, self.MU, self.AL)


class Titulos(unittest.TestCase):
    def test_mismo_titulo(self):
        for x, y in (("one peace", "One Piece"), ("HUNTER×HUNTER", "Hunter x Hunter"), ("Sono Bisque Doll wa Koi wo Suru", "Sono Bisque Doll wa Koi o Suru"),
                     ("chainsawman", "Chainsaw Man"), ("Haikyu!!", "Haikyuu!!"), ("El ataque de los titanes", "Ataque a los Titanes"), ("berzerk", "Berserk"),
                     ("Kaguya-sama wa Kokurasetai: Tensaitachi no Renai Zunousen", "Kaguya-sama wa Kokurasetai: Tensai-tachi no Ren'ai Zunousen"),
                     ("hells paradise", "Hell’s Paradise")):
            self.assertTrue(c.mismo_titulo(x, y), (x, y))
        for x, y in (("la reencarnacion de un slime", "La Reencarnacion De Un Angel"), ("Tokyo Ghoul", "Tokyo Ghoul:re"), ("Saint Seiya", "Saint Seiya Ω"),
                     ("One Punch Man", "One Punch-Man 2"), ("Dragon Ball", "Dragon Ball Super"), ("Kimetsu no Yaiba 1", "Kimetsu no Yaiba 2"),
                     ("one peace", "One Pie"), ("monster", "Mon"), ("", "")):
            self.assertFalse(c.mismo_titulo(x, y), (x, y))

    def test_con_que_se_busca_y_como_se_reconoce(self):
        x = ficha("al1", "Kimetsu no Yaiba", "KnY", "Demon Slayer", "Клинок, рассекающий демонов", "Guardianes de la Noche", "Les Rôdeurs de la nuit",
                  ingles="Demon Slayer: Kimetsu no Yaiba")
        self.assertEqual((["Kimetsu no Yaiba", "Demon Slayer", "Guardianes de la Noche"],
                          ["Kimetsu no Yaiba", "Demon Slayer: Kimetsu no Yaiba", "Demon Slayer", "Guardianes de la Noche", "Les Rôdeurs de la nuit"]),
                         c.titulos(x, "demon slayer"))
        x = ficha("al1", "Tensei Shitara Slime datta Ken", "Tensei Slime")      # «Tensei Slime» no lo encontraría
        self.assertEqual(["Tensei Shitara Slime datta Ken", "slime"], c.titulos(x, "slime")[0])

    def test_cual_esta_en_espanol(self):
        for t in ("Ataque a los titanes", "Guardianes de la noche", "Aquella vez que me convertí en slime", "Diario de guerra", "¡Haikyuu!"):
            self.assertTrue(c.en_espanol(t), t)
        for t in ("Attack on Titan", "Kimetsu no Yaiba", "Ataque dos Titãs", "Les Rôdeurs de la nuit", "Moi, quand je me réincarne en Slime", "L'attacco dei giganti"):
            self.assertFalse(c.en_espanol(t), t)


class Final(unittest.TestCase):
    def test_en_que_capitulo_acaba(self):
        kimetsu, btooom = {"finales": [207, 205]}, {"finales": [125, 125, 104]}
        self.assertEqual([205, None, 205], [c.cuantos_son(kimetsu, t) for t in ([205, 206, 206], [204], [207, 205, 205])])
        self.assertEqual([125, 125, 125], [c.cuantos_son(btooom, t) for t in ([], [104], [127, 127, 125])])
        self.assertIsNone(c.cuantos_son({}, [5, 5]))

    def test_si_no_esta_claro_no_lo_dice(self):
        for finales, topes, acaba in (([20, 20, 1], [1, 1, 1], 20),             # en español solo está el primero
                                      ([20, 1], [1, 1, 1], None), ([201, 200, 201], [200, 200, 199], 200), ([500, 162, 162], [162, 160], 162),
                                      ([104, 104], [270, 268, 104], None), ([257, 258], [260, 256], None)):
            self.assertEqual(acaba, c.cuantos_son({"finales": finales}, topes), finales)


if __name__ == "__main__":
    unittest.main()
