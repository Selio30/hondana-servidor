"""Pruebas de manga-novela.py, sin red: qué capítulos lleva cada EPUB y qué se borra."""
import contextlib, glob, io, json, os, re, shutil, tempfile, unittest, zipfile
from unittest import mock

from test_manga_add import cargar


def setUpModule():
    global n
    datos = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(datos.cleanup)
    n = cargar("manga-novela.py", datos.name)


def fuente(*titulos):
    return {i: {"serial": i, "id": f"{t}-{i}", "title": t, "content": f"<p>{t}</p>", "is_available": True} for i, t in enumerate(titulos, 1)}


class Epub(unittest.TestCase):
    def montar(self, *fuentes):
        """Los títulos que lleva la novela, por orden, con lo que hay en cada fuente (la primera manda)."""
        self.addCleanup(shutil.rmtree, n.SALIDA, True)
        webs = {str(i): caps for i, caps in enumerate(fuentes)}
        novela = {"titulo": "N", "fuentes": [{"url": u, "variante": "España" if u == "0" else "Latinoamérica", "dominio": u} for u in webs]}
        with mock.patch.object(n, "descargar", lambda url, todo=True: ({"title": "N"}, webs[url])), contextlib.redirect_stdout(io.StringIO()):
            n.construir(novela)
        self.archivos = sorted(glob.glob(os.path.join(n.SALIDA, "N", "*.epub")))
        res = []
        for ruta in self.archivos:
            with zipfile.ZipFile(ruta) as z:
                res += [re.search("<h2>(.*?)</h2>", z.read(x).decode())[1] for x in sorted(z.namelist()) if re.search(r"/c\d+\.xhtml$", x)]
        return res

    def test_si_cada_tomo_empieza_por_el_1_no_se_pierde_ninguno(self):
        titulos = [f"Volumen {t} Capítulo {c}" for t in (1, 2, 3) for c in range(1, 6)]
        self.assertEqual(titulos, self.montar(fuente(*titulos)))
        self.assertEqual(["N - Capítulos 0001-0015.epub"], [os.path.basename(a) for a in self.archivos])

    def test_los_prologos_y_las_segundas_partes_van_en_su_sitio(self):
        titulos = ["Prólogo", "Capítulo 1", "Capítulo 2 Parte 1", "Capítulo 2 Parte 2", "Epílogo", "Tomo 2: Prólogo", "Capítulo 1", "Capítulo 2", "Capítulo 3"]
        self.assertEqual(titulos, self.montar(fuente(*titulos)))

    def test_con_la_numeracion_seguida_nada_cambia(self):
        titulos = [f"Capítulo {c}" for c in range(1, 61)]
        self.assertEqual(titulos, self.montar(fuente(*titulos)))
        self.assertEqual(["N - Capítulos 0001-0050.epub", "N - Capítulos 0051-0060.epub"], [os.path.basename(a) for a in self.archivos])

    def test_sin_numeros_vale_el_orden_de_la_web(self):
        titulos = ["El comienzo", "La llegada", "El final"]
        self.assertEqual(titulos, self.montar(fuente(*titulos)))

    def test_otra_fuente_solo_rellena_lo_que_falta(self):
        una = fuente("Prólogo", *(f"Volumen {t} Capítulo {c}" for t in (1, 2) for c in (1, 2, 3)))
        otra = fuente("Nota del traductor", *(f"Capítulo {c}" for c in range(1, 9)))
        self.assertEqual([c["title"] for c in una.values()] + ["Capítulo 7", "Capítulo 8"], self.montar(una, otra))

    def test_solo_cita_la_portada_si_la_hay(self):
        portada, ruta = os.path.join(n.BASE, "tapa.jpg"), os.path.join(n.BASE, "n.epub")
        with open(portada, "wb") as f:
            f.write(b"x")
        for tapa in (portada, None):
            n.escribir_epub(ruta, "N", "", "", tapa, 1, [(1, fuente("Capítulo 1")[1], "a")], 1, 1)
            with zipfile.ZipFile(ruta) as z:
                indice = z.read("OEBPS/content.opf").decode()
                self.assertEqual([bool(tapa)] * 3, ['<meta name="cover"' in indice, 'id="cover"' in indice, "OEBPS/cover.jpg" in z.namelist()])


class Quitar(unittest.TestCase):
    def test_solo_se_borra_con_el_titulo_exacto(self):
        n.guardar_estado({"novelas": [{"titulo": t, "fuentes": []} for t in ("El viaje", "El viaje: Segunda parte")]})
        for _ in range(2):                                              # a la segunda ya no está, y la otra la contiene
            with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit):
                n.quitar(n.leer_estado(), "El viaje", True)
        self.assertEqual(["El viaje: Segunda parte"], [x["titulo"] for x in n.leer_estado()["novelas"]])


if __name__ == "__main__":
    unittest.main()
