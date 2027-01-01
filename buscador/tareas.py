#!/usr/bin/env python3
"""Lo que se hace solo: capítulos nuevos cada 6 h, revisión de lo recién bajado, ediciones de España cada noche, escaneo de Kavita
si hay cambios, fichas que le falten a Komf y avisos de lo que ha terminado de descargarse.

Cada tarea va por su cuenta y no hace esperar a las demás: la primera vez se revisa la biblioteca entera, y puede tardar horas. Si
dos coinciden, los programas se esperan entre ellos con sus candados."""
import os, subprocess, sys, threading, time

APP = os.path.dirname(os.path.realpath(__file__))
MIN, HORA = 60, 3600
# nombre, orden, cuándo la primera vez, cada cuánto (o a qué hora de cada día)
TAREAS = [
    ("avisos y reintentos", ["manga-add.py", "--comprobar-avisos"], 3 * MIN, 5 * MIN),
    ("revisión de capítulos", ["revisar-capitulos.py", "--nuevos"], 4 * MIN, 5 * MIN),
    ("escaneo de Kavita", ["kavita-escanear.py"], 5 * MIN, 10 * MIN),
    ("fichas que falten", ["kavita-fichas.py"], 8 * MIN, 10 * MIN),
    ("mangas", ["manga-add.py", "--sincronizar"], 15 * MIN, 6 * HORA),
    ("novelas", ["manga-novela.py", "--sincronizar"], 20 * MIN, 6 * HORA),
    ("ediciones de España", ["revisar-capitulos.py", "--espana", "10"], 2 * HORA, "04:40"),     # diez series por fuente cada vez
]


def hacer(nombre, orden):
    try:
        codigo = subprocess.run([sys.executable, os.path.join(APP, orden[0]), *orden[1:]], timeout=5 * HORA).returncode
        if codigo:
            print(f"{nombre}: ha terminado con error ({codigo})", flush=True)
    except Exception as e:
        print(f"{nombre}: {e}", flush=True)


def hasta(cada, llevo=0):
    """Segundos hasta la próxima vez, si la última empezó hace [llevo]."""
    if isinstance(cada, str):
        ya, (hora, minuto) = time.localtime(), map(int, cada.split(":"))
        return (hora * HORA + minuto * MIN - ya.tm_hour * HORA - ya.tm_min * MIN - ya.tm_sec) % (24 * HORA) or 24 * HORA
    return max(15, cada - llevo)


def repetir(nombre, orden, primera, cada):
    time.sleep(primera)
    while True:
        empieza = time.monotonic()
        hacer(nombre, orden)
        time.sleep(hasta(cada, time.monotonic() - empieza))


def main():
    print("Tareas en marcha: " + ", ".join(t[0] for t in TAREAS), flush=True)
    for t in TAREAS:
        threading.Thread(target=repetir, args=t, daemon=True).start()
    threading.Event().wait()


if __name__ == "__main__":
    main()
