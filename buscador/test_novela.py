"""Pruebas de manga-novela.py, sin red: qué capítulos lleva cada EPUB y qué se borra."""
import contextlib, glob, io, json, os, re, shutil, tempfile, unittest, zipfile
from unittest import mock

from test_manga_add import cargar


def setUpModule():
    global n
    datos = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(datos.cleanup)
    n = cargar("manga-novela.py", datos.name)


class Quitar(unittest.TestCase):
    def test_solo_se_borra_con_el_titulo_exacto(self):
        n.guardar_estado({"novelas": [{"titulo": t, "fuentes": []} for t in ("El viaje", "El viaje: Segunda parte")]})
        for _ in range(2):                                              # a la segunda ya no está, y la otra la contiene
            with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit):
                n.quitar(n.leer_estado(), "El viaje", True)
        self.assertEqual(["El viaje: Segunda parte"], [x["titulo"] for x in n.leer_estado()["novelas"]])


if __name__ == "__main__":
    unittest.main()
