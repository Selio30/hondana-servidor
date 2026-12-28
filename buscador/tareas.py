#!/usr/bin/env python3
"""Lo que se hace solo: capítulos nuevos cada 6 h, escaneo de Kavita si hay cambios y avisos de lo que ha terminado de descargarse."""
import os, subprocess, sys, time

APP = os.path.dirname(os.path.realpath(__file__))
MIN, HORA = 60, 3600
# nombre, orden, cuándo la primera vez, cada cuánto
TAREAS = [
    ("avisos", ["manga-add.py", "--comprobar-avisos"], 3 * MIN, 5 * MIN),
    ("escaneo de Kavita", ["kavita-escanear.py"], 5 * MIN, 10 * MIN),
    ("mangas", ["manga-add.py", "--sincronizar"], 15 * MIN, 6 * HORA),
    ("novelas", ["manga-novela.py", "--sincronizar"], 20 * MIN, 6 * HORA),
]


def main():
    siguiente = {nombre: time.monotonic() + primera for nombre, _, primera, _ in TAREAS}
    print("Tareas en marcha: " + ", ".join(siguiente), flush=True)
    while True:
        for nombre, orden, _, cada in TAREAS:
            if time.monotonic() < siguiente[nombre]:
                continue
            siguiente[nombre] = time.monotonic() + cada
            try:
                codigo = subprocess.run([sys.executable, os.path.join(APP, orden[0]), *orden[1:]], timeout=5 * HORA).returncode
                if codigo:
                    print(f"{nombre}: ha terminado con error ({codigo})", flush=True)
            except Exception as e:
                print(f"{nombre}: {e}", flush=True)
        time.sleep(15)


if __name__ == "__main__":
    main()
