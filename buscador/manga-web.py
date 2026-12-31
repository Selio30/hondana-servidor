#!/usr/bin/env python3
"""Pequeña web para usar manga-add desde el móvil (solo biblioteca estándar).

Es lo que usa Hondana para buscar y añadir series, y también se puede abrir en el navegador. Hondana lee estas mismas páginas:
si cambian sus clases o sus formularios hay que cambiarla a la vez (FinderPages, en MangaFinder.kt), y test_buscador.py lo comprueba.

Variables: BUSCADOR_USUARIO y BUSCADOR_CLAVE, obligatorias; BUSCADOR_PROXY, la IP del proxy inverso, si lo hay.
"""
import hmac, html, http.cookies, json, os, re, secrets, subprocess, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP = os.path.dirname(os.path.realpath(__file__))
BASE = os.environ.get("BUSCADOR_DATOS", "/datos")
MANGA_ADD = os.path.join(APP, "manga-add.py")
MANGA_NOVELA = os.path.join(APP, "manga-novela.py")
PUERTO = int(os.environ.get("BUSCADOR_PUERTO", "8091"))
CRED = {"WEB_USER": os.environ.get("BUSCADOR_USUARIO", ""), "WEB_PASS": os.environ.get("BUSCADOR_CLAVE", "")}
PROXY = os.environ.get("BUSCADOR_PROXY", "")   # solo se cree de qué dirección dice que viene cada petición si llega de él
SESIONES_F = os.path.join(BASE, ".sesiones.json")
DURACION = 30 * 86400                # la sesión dura 30 días
MAX_FALLOS, VENTANA, BLOQUEO = 5, 600, 3600

fallos = {}                          # ip -> [marcas de tiempo]
bloqueadas = {}                      # ip -> hasta cuándo


def cargar_sesiones():
    try:
        with open(SESIONES_F) as f:
            return {k: v for k, v in json.load(f).items() if v > time.time()}
    except Exception:
        return {}


sesiones = cargar_sesiones()
cerrojo_sesiones = threading.Lock()


def guardar_sesiones():
    tmp = SESIONES_F + ".tmp"
    with cerrojo_sesiones:              # la app entra a veces dos veces a la vez, y las dos escribirían en el mismo archivo
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(dict(sesiones), f)
        os.replace(tmp, SESIONES_F)

def _vacio():
    return {"proc": None, "titulo": "", "salida": "", "inicio": 0, "hecho": True, "tipo": "", "extra": {}, "codigo": None}


trabajo = _vacio()      # lo que cambia la biblioteca (añadir, quitar, sincronizar…), uno cada vez
consulta = _vacio()     # la última búsqueda: solo lee, así que va aparte y no espera a la cola
cola_trabajos = []      # trabajos esperando turno: {"args", "titulo", "prog"}
cerrojo = threading.Lock()
PORTADAS = os.path.join(BASE, "portadas")
MARCA_JSON = "@@CANDIDATOS@@ "       # línea con lo encontrado en JSON (manga-add --obras --json, y --candidatos --json)


def ocupado(t):
    return bool(t["proc"]) and not t["hecho"]


def _arrancar(t, args, titulo, prog=MANGA_ADD, tipo="", extra=None):
    """Lanza el proceso en el hueco t (con el cerrojo ya cogido)."""
    p = subprocess.Popen([sys.executable, prog] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    t.update(proc=p, titulo=titulo, salida="", inicio=time.time(), hecho=False, tipo=tipo, extra=extra or {}, codigo=None)

    def leer():
        for linea in p.stdout:
            if t["proc"] is p:
                t["salida"] += linea
        p.wait()
        with cerrojo:
            if t["proc"] is not p:      # era una búsqueda que ha dejado paso a otra
                return
            t["hecho"] = True      # ya se ha leído toda la salida (incluida la línea JSON)
            t["codigo"] = p.returncode
            if t is trabajo and cola_trabajos:
                _arrancar(trabajo, **cola_trabajos.pop(0))
    threading.Thread(target=leer, daemon=True).start()


def lanzar(args, titulo, prog=MANGA_ADD):
    """Si ya hay un trabajo en marcha, el nuevo espera en la cola. Devuelve "ya", "cola" o "repetido"."""
    with cerrojo:
        if not ocupado(trabajo):
            _arrancar(trabajo, args, titulo, prog)
            return "ya"
        if any(j["args"] == args and j["prog"] == prog for j in cola_trabajos) or \
                (trabajo["proc"].args == [sys.executable, prog] + args):
            return "repetido"
        cola_trabajos.append({"args": args, "titulo": titulo, "prog": prog})
        return "cola"


def consultar(args, titulo, extra):
    """Una búsqueda nueva. Si hay otra a medias, la nueva la sustituye: es la que se quiere ver."""
    with cerrojo:
        if ocupado(consulta):
            consulta["proc"].terminate()
        _arrancar(consulta, args, titulo, tipo="candidatos", extra=extra)


def encontrado():
    """Lo que ha encontrado la última búsqueda."""
    for l in consulta["salida"].splitlines():
        if l.startswith(MARCA_JSON):
            try:
                return json.loads(l[len(MARCA_JSON):])
            except ValueError:
                pass
    return []


def en_marcha():
    return ocupado(trabajo)


def lista_series(prog=MANGA_ADD):
    """[(título, fuentes)]. En JSON: hay títulos con dos puntos, y con medio título se borraría otra serie."""
    try:
        return json.loads(subprocess.run([sys.executable, prog, "--lista", "--json"], capture_output=True, text=True, timeout=60).stdout)
    except Exception:
        return []


CSS = """
:root{--bg:#0e1014;--panel:#161920;--panel2:#1d212a;--borde:#282d38;--texto:#e8eaf0;--suave:#98a1b2;
--acento:#6366f1;--acento-t:#fff;--es:#facc15;--ok:#22c55e;--mal:#ef4444;--r:14px;--sombra:0 1px 2px rgba(0,0,0,.3)}
@media (prefers-color-scheme:light){:root{--bg:#f3f4f8;--panel:#fff;--panel2:#f1f3f7;--borde:#e1e4eb;--texto:#151922;
--suave:#5d6675;--es:#a16207;--sombra:0 1px 3px rgba(20,25,40,.08)}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--texto)}
a{color:var(--acento);text-decoration:none} a:hover{text-decoration:underline}
.barra{position:sticky;top:0;z-index:10;background:color-mix(in srgb,var(--bg) 82%,transparent);
backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border-bottom:1px solid var(--borde)}
.barra .in{max-width:1180px;margin:auto;display:flex;align-items:center;gap:4px;padding:10px 16px}
.marca{font-weight:750;font-size:1.08rem;color:var(--texto);margin-right:auto;white-space:nowrap}
.marca:hover{text-decoration:none}
.nav{display:flex;gap:2px;overflow-x:auto;scrollbar-width:none}
.nav a{padding:7px 11px;border-radius:9px;color:var(--suave);font-size:.92em;white-space:nowrap;position:relative}
.nav a:hover{background:var(--panel2);text-decoration:none;color:var(--texto)}
.nav a.on{background:var(--panel2);color:var(--texto);font-weight:600}
.punto{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ok);margin-left:6px;vertical-align:middle;
animation:latido 1.4s ease-in-out infinite}
@keyframes latido{50%{opacity:.25}}
main{max-width:1180px;margin:auto;padding:22px 16px 70px}
.rejilla{display:grid;gap:16px;grid-template-columns:1fr;margin-bottom:16px}
@media(min-width:900px){.rejilla.dos{grid-template-columns:1fr 1fr}}
.tarjeta{background:var(--panel);border:1px solid var(--borde);border-radius:var(--r);padding:18px 18px 16px;box-shadow:var(--sombra);min-width:0}
h1{font-size:1.4rem;margin:0 0 14px;letter-spacing:-.01em}
h2{font-size:1.05rem;margin:0 0 12px;display:flex;align-items:center;gap:8px}
.cont{background:var(--panel2);color:var(--suave);font-size:.78em;font-weight:600;padding:1px 9px;border-radius:99px}
.pista{font-size:.84em;color:var(--suave);margin:10px 0 0}
form{margin:0}
.campos{display:flex;flex-direction:column;gap:12px}
input[type=text],input[type=password],input[type=search]{width:100%;padding:12px 14px;font-size:16px;border-radius:10px;
border:1px solid var(--borde);background:var(--panel2);color:var(--texto);outline:none;transition:border-color .15s,box-shadow .15s}
input:focus{border-color:var(--acento);box-shadow:0 0 0 3px color-mix(in srgb,var(--acento) 28%,transparent)}
button,.boton{display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:11px 16px;font:inherit;font-weight:600;
border:1px solid transparent;border-radius:10px;background:var(--acento);color:var(--acento-t);cursor:pointer;transition:filter .15s,transform .05s}
button:hover{filter:brightness(1.1)} button:active{transform:translateY(1px)}
button[disabled]{opacity:.6;cursor:progress}
button.sec,.boton.sec{background:var(--panel2);color:var(--texto);border-color:var(--borde)}
button.peligro{background:var(--mal);color:#fff}
.papelera{padding:6px 9px;border-radius:9px;opacity:.55;transition:opacity .15s,background .15s;line-height:1}
.papelera:hover,.papelera:focus-visible{opacity:1;background:color-mix(in srgb,var(--mal) 14%,transparent);text-decoration:none}
.acciones{display:flex;gap:8px;flex-wrap:wrap}
@media(max-width:560px){.acciones>button,.acciones>.boton{flex:1 1 100%}}
.casilla{display:inline-flex;align-items:center;gap:8px;cursor:pointer;font-size:.92em;color:var(--suave)}
.casilla input{width:18px;height:18px;accent-color:var(--acento)}
.chip{display:inline-block;padding:1px 9px;border-radius:99px;background:var(--panel2);border:1px solid var(--borde);
font-size:.76em;color:var(--suave);white-space:nowrap;line-height:1.7}
.chip.es{color:var(--es);border-color:color-mix(in srgb,var(--es) 40%,transparent);background:color-mix(in srgb,var(--es) 9%,transparent)}
.chip.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 40%,transparent);background:color-mix(in srgb,var(--ok) 9%,transparent)}
.flecha{color:var(--suave);font-size:.75em;margin:0 1px}
.lista{display:grid;grid-template-columns:1fr;column-gap:28px}
@media(min-width:900px){.lista.anchas{grid-template-columns:1fr 1fr}}
.fila{display:flex;gap:10px;align-items:flex-start;padding:11px 0;border-top:1px solid var(--borde);min-width:0}
.fila .cuerpo{flex:1;min-width:0}
.fila .tit{font-weight:600;overflow-wrap:anywhere}
.fila .chips{display:flex;flex-wrap:wrap;gap:4px;margin-top:5px;align-items:center}
.cabecera{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:6px}
.cabecera h2{margin:0;margin-right:auto}
.cabecera input{max-width:260px;padding:8px 12px;font-size:15px}
@media(max-width:560px){.cabecera input{max-width:none}}
.aviso{padding:11px 14px;border-radius:11px;background:var(--panel2);border:1px solid var(--borde);margin:0 0 14px;overflow-wrap:anywhere}
.aviso.ok{border-color:color-mix(in srgb,var(--ok) 45%,transparent);background:color-mix(in srgb,var(--ok) 10%,var(--panel))}
.aviso.mal{border-color:color-mix(in srgb,var(--mal) 45%,transparent);background:color-mix(in srgb,var(--mal) 10%,var(--panel))}
.aviso .acc{float:right;margin-left:10px}
pre{background:#0a0c10;color:#d6dae3;padding:14px;border-radius:11px;white-space:pre-wrap;word-break:break-word;
font:12.5px/1.55 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;max-height:65vh;overflow:auto;margin:0;border:1px solid var(--borde)}
.estado-t{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 14px}
.giro{width:16px;height:16px;border:2px solid var(--borde);border-top-color:var(--acento);border-radius:50%;animation:gira .8s linear infinite}
@keyframes gira{to{transform:rotate(360deg)}}
.cola li{display:flex;align-items:center;gap:10px;padding:8px 0;border-top:1px solid var(--borde)}
.cola{list-style:none;margin:0;padding:0} .cola li span{flex:1;min-width:0;overflow-wrap:anywhere}
.cands{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(148px,1fr))}
@media(min-width:700px){.cands{grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:14px}}
.obra{grid-column:1/-1;margin:18px 0 0;font-weight:700;font-size:1rem;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.obra:first-child{margin-top:0}
.cand{background:var(--panel);border:1px solid var(--borde);border-radius:12px;overflow:hidden;display:flex;flex-direction:column;box-shadow:var(--sombra)}
.cand.tienes{border-color:color-mix(in srgb,var(--ok) 50%,transparent)}
.portada{aspect-ratio:2/3;width:100%;object-fit:cover;background:var(--panel2);display:block}
.sinportada{aspect-ratio:2/3;display:flex;align-items:center;justify-content:center;background:var(--panel2);color:var(--suave);font-size:2rem}
.cand .info{padding:10px;display:flex;flex-direction:column;gap:5px;flex:1}
.cand .fuente{font-weight:650;font-size:.92em;overflow-wrap:anywhere}
.cand .sub,.cand .otro{font-size:.8em;color:var(--suave);overflow-wrap:anywhere}
.cand .chips{display:flex;gap:4px;flex-wrap:wrap}
.cand form{margin-top:auto;padding-top:6px} .cand button{width:100%;padding:9px}
.login{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:16px}
.login .tarjeta{width:100%;max-width:380px;padding:26px}
.centro{text-align:center}
@media(max-width:520px){
.barra .in{padding:8px 10px;gap:2px} .marca .txt{display:none} .marca{font-size:1.25rem}
.nav a{padding:6px 8px;font-size:.86em}
main{padding:14px 10px 60px} .tarjeta{padding:15px 14px 14px;border-radius:12px}
h1{font-size:1.18rem} .rejilla{gap:12px;margin-bottom:12px}
.cand .info{padding:8px} .cand .sub{display:none}
}
"""

JS = """
document.addEventListener('submit', e => {
  const b = e.submitter || e.target.querySelector('button[type=submit],button:not([type])');
  if (b && !e.target.dataset.sinespera) { setTimeout(() => { b.disabled = true; b.dataset.t = b.textContent;
    b.innerHTML = '<span class="giro"></span>' + (b.dataset.espera || 'Un momento…'); }, 0); }
});
for (const f of document.querySelectorAll('[data-filtro]')) {
  const objetivo = document.getElementById(f.dataset.filtro);
  f.addEventListener('input', () => { const q = f.value.toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g, '');
    for (const el of objetivo.children) el.hidden = q && !el.dataset.t.includes(q); });
}
addEventListener('pageshow', () => { for (const b of document.querySelectorAll('button[disabled]')) {
  b.disabled = false; if (b.dataset.t) b.textContent = b.dataset.t; } });
const pre = document.querySelector('pre[data-final]'); if (pre) pre.scrollTop = pre.scrollHeight;
"""


def pagina(cuerpo, refrescar=False, titulo="Manga", nav=True, activo=""):
    meta = '<meta http-equiv="refresh" content="4">' if refrescar else ""
    barra = ""
    if nav:
        vivo = '<span class="punto" title="En marcha"></span>' if ocupado(trabajo) else ""
        enlaces = [("/", "Inicio", ""), ("/trabajo", "Trabajo", vivo)]
        if consulta["titulo"]:
            enlaces.append(("/candidatos", "Búsqueda", '<span class="punto"></span>' if ocupado(consulta) else ""))
        enlaces.append(("/salir", "Salir", ""))
        barra = ('<header class="barra"><div class="in"><a class="marca" href="/">📚 <span class="txt">Manga</span></a><nav class="nav">'
                 + "".join(f'<a href="{u}" class="{"on" if u == activo else ""}">{t}{x}</a>' for u, t, x in enlaces)
                 + "</nav></div></header>")
        cuerpo = f"<main>{cuerpo}</main>"
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">{meta}
<meta name="color-scheme" content="dark light"><meta name="theme-color" content="#0e1014">
<title>{html.escape(titulo)} · Manga</title><style>{CSS}</style></head><body>{barra}{cuerpo}<script>{JS}</script></body></html>"""


def sin_tildes(t):
    import unicodedata
    return unicodedata.normalize("NFD", t.lower()).encode("ascii", "ignore").decode()


def chips_fuentes(texto):
    partes = []
    for x in texto.split(" → "):
        es = x.endswith(" ES") or "(España)" in x
        partes.append(f'<span class="chip{" es" if es else ""}">{html.escape(x)}</span>')
    return '<span class="flecha">›</span>'.join(partes)


class Manejador(BaseHTTPRequestHandler):
    server_version, timeout = "manga-web", 30       # segundos sin recibir nada hasta cortar

    def log_message(self, fmt, *args):
        pass

    def ip(self):
        ip = self.client_address[0]
        if PROXY and ip == PROXY:
            ip = self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For", ip).split(",")[0].strip()
        return ip

    def galleta(self, valor, duracion):
        """Con HTTPS, la sesión solo viaja cifrada. Con HTTP, en la red local, una cookie «Secure» no volvería nunca y no se podría entrar."""
        https = self.headers.get("X-Forwarded-Proto") == "https"
        self.send_header("Set-Cookie", f"sesion={valor}; Max-Age={duracion}; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if https else ""))

    def sesion(self):
        c = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
        return c["sesion"].value if "sesion" in c else ""

    def autorizado(self):
        t = self.sesion()
        if t and sesiones.get(t, 0) > time.time():
            return True
        if self.command == "GET":
            self.redirigir("/login")
        else:
            self.responder(pagina("<p>Sesión caducada. <a href='/login'>Entrar</a></p>"), 401)
        return False

    def vista_login(self, error=""):
        aviso = f'<div class="aviso mal">{html.escape(error)}</div>' if error else ""
        return pagina(f"""<div class="login"><div class="tarjeta"><h1 class="centro">📚 Manga</h1>{aviso}
<form method="post" action="/login" class="campos" data-sinespera="1">
<label>Usuario<input type="text" id="username" name="username" autocomplete="username" autocapitalize="none" required autofocus></label>
<label>Contraseña<input type="password" id="password" name="password" autocomplete="current-password" required></label>
<button type="submit">Entrar</button>
</form></div></div>""", titulo="Entrar", nav=False)

    def login(self, datos):
        ip, ahora = self.ip(), time.time()
        if bloqueadas.get(ip, 0) > ahora:
            return self.responder(self.vista_login("Demasiados intentos. Prueba más tarde."), 429)
        u = datos.get("username", [""])[0]
        p = datos.get("password", [""])[0]
        ok = hmac.compare_digest(u.encode(), CRED["WEB_USER"].encode()) & hmac.compare_digest(p.encode(), CRED["WEB_PASS"].encode())
        if not ok:
            lista = [t for t in fallos.get(ip, []) if t > ahora - VENTANA] + [ahora]
            fallos[ip] = lista
            print(f"login fallido desde {ip}", flush=True)
            if len(lista) >= MAX_FALLOS:
                bloqueadas[ip] = ahora + BLOQUEO
                fallos.pop(ip, None)
            return self.responder(self.vista_login("Usuario o contraseña incorrectos."), 401)
        fallos.pop(ip, None)
        t = secrets.token_urlsafe(32)
        sesiones[t] = ahora + DURACION
        guardar_sesiones()
        self.send_response(303)
        self.galleta(t, DURACION)
        self.send_header("Location", "/")
        self.end_headers()

    def salir(self):
        sesiones.pop(self.sesion(), None)
        guardar_sesiones()
        self.send_response(303)
        self.galleta("", 0)
        self.send_header("Location", "/login")
        self.end_headers()

    def responder(self, texto, codigo=200):
        datos = texto.encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(datos)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(datos)

    def redirigir(self, destino="/"):
        self.send_response(303)
        self.send_header("Location", destino)
        self.end_headers()

    def do_GET(self):
        ruta = urllib.parse.urlparse(self.path).path
        if ruta == "/login":
            return self.responder(self.vista_login())
        if not self.autorizado():
            return
        if ruta == "/salir":
            return self.salir()
        if ruta == "/quitar":
            t = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("t", [""])[0][:200]
            return self.responder(pagina(f"""<div class="tarjeta" style="max-width:560px;margin:auto"><h1>🗑️ Quitar manga</h1>
<div class="aviso mal">Se borrarán <b>{html.escape(t)}</b> y todos sus capítulos descargados.
Desaparecerá de Kavita y se perderá el progreso de lectura. No se puede deshacer
(aunque puedes volver a añadirla y se descargará de nuevo).</div>
<form method="post" action="/quitar" class="acciones"><input type="hidden" name="titulo" value="{html.escape(t, quote=True)}">
<button type="submit" class="peligro" data-espera="Quitando…">Sí, quitarla</button><a class="boton sec" href="/">Cancelar</a></form></div>""",
                titulo="Quitar manga"))
        if ruta == "/novela_quitar":
            t = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("t", [""])[0][:200]
            return self.responder(pagina(f"""<div class="tarjeta" style="max-width:560px;margin:auto"><h1>🗑️ Quitar novela</h1>
<div class="aviso mal">Se borrarán <b>{html.escape(t)}</b> y sus EPUB.
Desaparecerá de Kavita y se perderá el progreso de lectura. No se puede deshacer
(aunque puedes volver a añadirla).</div>
<form method="post" action="/novela_quitar" class="acciones"><input type="hidden" name="titulo" value="{html.escape(t, quote=True)}">
<button type="submit" class="peligro" data-espera="Quitando…">Sí, quitarla</button><a class="boton sec" href="/">Cancelar</a></form></div>""",
                titulo="Quitar novela"))
        if ruta == "/trabajo":
            return self.responder(self.vista_trabajo(), 200)
        if ruta == "/candidatos":
            return self.responder(self.vista_candidatos(), 200)
        if re.fullmatch(r"/portada/(al|mu)?\d+", ruta):
            return self.portada(ruta[9:])
        if ruta != "/":
            return self.responder(pagina("<p>No encontrado. <a href='/'>Volver</a></p>"), 404)
        self.responder(self.vista_inicio())

    def portada(self, ident):
        try:
            with open(os.path.join(PORTADAS, ident), "rb") as f:
                datos = f.read()
        except OSError:
            self.send_response(404)
            self.end_headers()
            return
        tipo = ("image/png" if datos[:4] == b"\x89PNG" else "image/webp" if datos[8:12] == b"WEBP"
                else "image/gif" if datos[:3] == b"GIF" else "image/jpeg")
        self.send_response(200)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(datos)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(datos)

    def do_POST(self):
        origen = self.headers.get("Origin") or self.headers.get("Referer") or ""
        if origen and urllib.parse.urlparse(origen).netloc != self.headers.get("Host", ""):
            return self.responder(pagina("<p>Origen no permitido.</p>"), 403)
        largo = self.headers.get("Content-Length") or "0"
        if not largo.isdigit():
            return self.responder(pagina("<p>Petición no válida.</p>"), 400)
        datos = urllib.parse.parse_qs(self.rfile.read(min(int(largo), 4096)).decode(errors="replace"))
        if urllib.parse.urlparse(self.path).path == "/login":
            return self.login(datos)
        if not self.autorizado():
            return
        titulo = (datos.get("titulo", [""])[0]).strip()[:200]
        accion = urllib.parse.urlparse(self.path).path
        if accion == "/cola_quitar":
            n = datos.get("n", [""])[0]
            with cerrojo:
                if n.isdigit() and int(n) < len(cola_trabajos):
                    cola_trabajos.pop(int(n))
            return self.redirigir("/trabajo")
        if accion == "/quitar" and titulo:
            lanzar([f"--quitar={titulo}", "--confirmar"], "Quitar: " + titulo)
        elif accion == "/novela_quitar" and titulo:
            lanzar([f"--quitar={titulo}", "--confirmar"], "Quitar novela: " + titulo, MANGA_NOVELA)
        elif accion in ("/novela_anadir", "/novela_simular") and titulo and not titulo.startswith("-"):
            args = [titulo] + (["--simular"] if accion == "/novela_simular" else [])
            lanzar(args, ("Buscar novela: " if accion == "/novela_simular" else "Añadir novela: ") + titulo, MANGA_NOVELA)
        elif accion == "/sincronizar":
            lanzar(["--sincronizar"], "Sincronización completa")
        elif accion == "/buscar" and titulo:                # qué obras hay con ese nombre
            solo = bool(datos.get("solo_espana"))
            consultar(["--obras", "--json", "--", titulo], "Obras: " + titulo, extra={"titulo": titulo, "solo_espana": solo, "obras": True})
            return self.redirigir("/candidatos")
        elif accion == "/anadir_obra":                      # y se añade una: las fuentes las escoge el programa
            obra, nombre = datos.get("obra", [""])[0], (datos.get("nombre", [""])[0]).strip()[:200]
            if not re.fullmatch(r"(al|mu)\d{1,15}", obra) or not nombre:
                return self.responder(pagina("<p>Obra no válida. <a href='/'>Volver</a></p>"), 400)
            lanzar([f"--obra={obra}"] + (["--solo-espana"] if datos.get("solo_espana") else []) + ["--", nombre], "Añadir: " + nombre)
        elif accion == "/elegir" and titulo and not titulo.startswith("-"):
            ident = datos.get("id", [""])[0]
            if not ident.isdigit():
                return self.responder(pagina("<p>Candidato no válido. <a href='/'>Volver</a></p>"), 400)
            nombre = (datos.get("nombre", [""])[0]).strip()[:200] or titulo
            args = [f"--elegir={ident}", titulo] + (["--solo-espana"] if datos.get("solo_espana") else [])
            lanzar(args, "Añadir (elegido): " + nombre)
        elif accion in ("/anadir", "/simular") and titulo and not titulo.startswith("-"):
            modo = "elegir" if datos.get("modo", [""])[0] == "elegir" else "auto"
            solo = bool(datos.get("solo_espana"))
            if accion == "/anadir" and modo == "elegir":
                consultar(["--candidatos", "--json", titulo], "Fuentes: " + titulo, extra={"titulo": titulo, "solo_espana": solo})
                return self.redirigir("/candidatos")
            args = [titulo]
            if accion == "/simular":
                args.append("--simular")
            if solo:
                args.append("--solo-espana")
            lanzar(args, ("Buscar: " if accion == "/simular" else "Añadir: ") + titulo)
        return self.redirigir("/trabajo")

    def vista_inicio(self):
        avisos = ""
        if trabajo["titulo"]:
            if en_marcha():
                txt = '<span class="giro" style="display:inline-block;vertical-align:-3px"></span> en marcha'
            else:
                txt = "terminado con error" if trabajo["codigo"] else "terminado"
            en_cola = f' · <span class="chip">{len(cola_trabajos)} en cola</span>' if cola_trabajos else ""
            avisos += (f'<div class="aviso"><a class="acc" href="/trabajo">Ver</a>Último trabajo: <b>{html.escape(trabajo["titulo"])}</b>'
                       f' — {txt}{en_cola}</div>')
        if consulta["titulo"]:
            txt = "buscando…" if ocupado(consulta) else "lista para elegir"
            avisos += (f'<div class="aviso"><a class="acc" href="/candidatos">Ver</a>Búsqueda: '
                       f'<b>{html.escape(consulta["extra"].get("titulo", ""))}</b> — {txt}</div>')
        series = lista_series()
        filas = "".join(
            f'<div class="fila" data-t="{html.escape(sin_tildes(t + " " + f), quote=True)}"><div class="cuerpo">'
            f'<div class="tit">{html.escape(t)}</div><div class="chips">{chips_fuentes(f)}</div></div>'
            f'<a class="papelera" href="/quitar?t={urllib.parse.quote(t)}" title="Quitar «{html.escape(t, quote=True)}»" '
            f'aria-label="Quitar «{html.escape(t, quote=True)}»">🗑️</a></div>' for t, f in sorted(series, key=lambda x: sin_tildes(x[0])))
        novelas = lista_series(MANGA_NOVELA)
        filas_n = "".join(
            f'<div class="fila"><div class="cuerpo"><div class="tit">{html.escape(t)}</div>'
            f'<div class="chips">{chips_fuentes(f)}</div></div>'
            f'<a class="papelera" href="/novela_quitar?t={urllib.parse.quote(t)}" title="Quitar" aria-label="Quitar">🗑️</a></div>'
            for t, f in novelas) or '<p class="pista">Aún no tienes novelas.</p>'
        filtro = ('<input type="search" placeholder="Filtrar…" data-filtro="lista-series" aria-label="Filtrar series">'
                  if len(series) > 6 else "")
        return pagina(f"""{avisos}
<div class="rejilla dos">
<section class="tarjeta"><h2>➕ Añadir manga</h2>
<form method="post" action="/buscar" class="campos">
<input type="text" name="titulo" placeholder="Título: romaji, inglés o español" required autocomplete="off" enterkeyhint="search">
<label class="casilla"><input type="checkbox" name="solo_espana"> Solo España, sin rellenar con lo latinoamericano</label>
<div class="acciones"><button type="submit" data-espera="Buscando…">Buscar</button></div>
</form>
<p class="pista">Escríbelo como lo conozcas y di cuál es. De las fuentes se encarga el programa: coge las de España y completa con
las latinoamericanas que numeren igual. Si ya la tienes, se completa en vez de duplicarla. Cuando se pueda leer te llega un aviso por
Telegram, si lo has configurado.</p>
</section>
<section class="tarjeta"><h2>📖 Añadir novela ligera</h2>
<form method="post" action="/novela_anadir" class="campos">
<input type="text" name="titulo" placeholder="Título de la novela o enlace" required autocomplete="off">
<div class="acciones"><button type="submit" data-espera="Buscando…">Añadir</button>
<button type="submit" class="sec" formaction="/novela_simular" data-espera="Buscando…">Solo buscar</button></div>
</form>
<p class="pista">Pega el enlace de la novela, o busca por título si has puesto fuentes en NOVELAS_FUENTES. Primero la traducción de
España y luego la latinoamericana. Se lee en Kavita.</p>
<form method="post" action="/sincronizar" style="margin-top:16px;padding-top:14px;border-top:1px solid var(--borde)">
<button class="sec" type="submit" data-espera="Lanzando…">🔄 Buscar novedades ahora</button></form>
</section>
</div>
<section class="tarjeta" style="margin-bottom:16px">
<div class="cabecera"><h2>📚 Tus series <span class="cont">{len(series)}</span></h2>{filtro}</div>
<p class="pista" style="margin:0 0 4px">Fuentes por orden de prioridad; en <span class="chip es">amarillo</span>, las de España.</p>
<div class="lista anchas" id="lista-series">{filas}</div>
</section>
<section class="tarjeta">
<h2>📖 Tus novelas <span class="cont">{len(novelas)}</span></h2>
<div class="lista anchas">{filas_n}</div>
</section>""", titulo="Inicio", activo="/")

    def vista_trabajo(self):
        if not trabajo["titulo"]:
            return pagina('<div class="tarjeta">No hay ningún trabajo todavía. <a href="/">Volver</a></div>', titulo="Trabajo", activo="/trabajo")
        vivo = en_marcha()
        seg = int(time.time() - trabajo["inicio"])
        if vivo:
            estado = f'<span class="giro"></span> <b>En marcha</b> <span class="chip">{seg // 60} min {seg % 60} s</span>'
        elif trabajo["codigo"]:
            estado = '<span class="chip" style="color:var(--mal)">✗ Terminado con error</span>'
        else:
            estado = '<span class="chip ok">✓ Terminado</span>'
        salida = "\n".join(l for l in trabajo["salida"].splitlines() if not l.startswith(MARCA_JSON))
        with cerrojo:
            esperando = list(cola_trabajos)
        cola_html = ""
        if esperando:
            cola_html = ('<section class="tarjeta" style="margin-bottom:16px"><h2>⏳ En cola <span class="cont">'
                         f'{len(esperando)}</span></h2><ul class="cola">' + "".join(
                f'<li><span>{i + 1}. {html.escape(j["titulo"])}</span>'
                f'<form method="post" action="/cola_quitar" data-sinespera="1"><input type="hidden" name="n" value="{i}">'
                f'<button type="submit" class="sec" style="padding:6px 10px">Quitar</button></form></li>'
                for i, j in enumerate(esperando)) + "</ul></section>")
        return pagina(f"""{cola_html}<section class="tarjeta"><h1>{html.escape(trabajo['titulo'])}</h1>
<div class="estado-t">{estado}<a href="/" style="margin-left:auto">← Volver</a></div>
<pre data-final>{html.escape(salida) or 'Empezando…'}</pre></section>""", refrescar=vivo, titulo="Trabajo", activo="/trabajo")

    def vista_candidatos(self):
        if not consulta["titulo"]:
            return pagina('<div class="tarjeta">No hay ninguna búsqueda. <a href="/">Volver</a></div>', titulo="Candidatos", activo="/candidatos")
        titulo = consulta["extra"].get("titulo", "")
        solo = consulta["extra"].get("solo_espana")
        if consulta["extra"].get("obras"):
            return self.vista_obras(titulo, solo)
        if ocupado(consulta):
            seg = int(time.time() - consulta["inicio"])
            return pagina(f"""<section class="tarjeta"><h1>🔎 Buscando «{html.escape(titulo)}»</h1>
<div class="estado-t"><span class="giro"></span> <b>Preguntando a las fuentes…</b> <span class="chip">{seg} s</span>
<span class="pista" style="margin:0">suele tardar entre 20 y 70 s</span></div>
<pre data-final>{html.escape(consulta["salida"]) or 'Empezando…'}</pre></section>""", refrescar=True, titulo="Buscando", activo="/candidatos")
        lista = encontrado()
        ocultos = (f'<input type="hidden" name="titulo" value="{html.escape(titulo, quote=True)}">'
                   + ('<input type="hidden" name="solo_espana" value="1">' if solo else ""))
        tarjetas, anterior = [], None
        for x in lista:
            obra = (x.get("obra") or x["titulo"]).strip()
            if obra.lower() != anterior:   # separador entre obras distintas
                tarjetas.append(f'<div class="obra">{html.escape(obra)}'
                                + ('<span class="chip ok">📚 ya la tienes</span>' if x.get("tienes") else "") + "</div>")
                anterior = obra.lower()
            ident = int(x["id"])
            # Si no tiene ningún entero, van por partes (1.1, 1.2…) o es uno sin número: esos son sus capítulos
            sueltos = x["capitulos"] - (x.get("enteros") or x["capitulos"])
            img = (f'<img class="portada" src="/portada/{ident}" loading="lazy" alt="">' if x.get("portada")
                   else '<div class="sinportada">📕</div>')
            chips = (f'<span class="chip es">España</span>' if x["espana"] else '<span class="chip">Latinoamérica</span>')
            tarjetas.append(
                f'<div class="cand{" tienes" if x.get("tienes") else ""}">{img}<div class="info">'
                f'<div class="fuente">{html.escape(x["fuente"])}</div>'
                f'<div style="display:flex;gap:4px;flex-wrap:wrap">{chips}<span class="chip">{x["capitulos"] - sueltos} cap.{f" + {sueltos} extra" if sueltos else ""}</span></div>'
                f'<div class="sub">{html.escape(x["titulo"])}</div>'
                f'<form method="post" action="/elegir">{ocultos}<input type="hidden" name="id" value="{ident}">'
                f'<input type="hidden" name="nombre" value="{html.escape(x["titulo"], quote=True)}">'
                f'<button type="submit" data-espera="Añadiendo…">Elegir</button></form></div></div>')
        if not lista:
            cuerpo = (f'<div class="aviso mal">No se ha encontrado nada con capítulos disponibles. Prueba con otro título '
                      f'(romaji, inglés o español).</div><pre data-final>{html.escape(consulta["salida"][-3000:])}</pre>')
        else:
            tienes = sorted({x["tienes"] for x in lista if x.get("tienes")})
            aviso = (f'<div class="aviso ok">📚 Ya tienes {", ".join(f"«{html.escape(t)}»" for t in tienes)}. '
                     "Si eliges una ficha de esa obra, se añade como fuente más: no se duplica ni se vuelve a descargar.</div>"
                     if tienes else "")
            cuerpo = f"""{aviso}<p class="pista" style="margin:0 0 14px">Pulsa «Elegir» en una ficha de la obra que quieras, sin
mirar cuántos capítulos tiene: se busca en todas las fuentes y el programa se queda con las mejores, las de
<span class="chip es">España</span> primero. La tuya va la primera de su grupo, si numera como las demás.</p>
<div class="cands">{''.join(tarjetas)}</div>
<form method="post" action="/anadir" style="margin-top:20px">{ocultos}<input type="hidden" name="modo" value="auto">
<button type="submit" class="sec" data-espera="Añadiendo…">Ninguna me convence: elegir automáticamente</button></form>"""
        return pagina(f"""<section class="tarjeta"><h1>🔎 En las fuentes: «{html.escape(titulo)}» <span class="cont">{len(lista)}</span></h1>
{cuerpo}</section>""", titulo="Búsqueda", activo="/candidatos")

    def vista_obras(self, titulo, solo):
        """Qué obras hay con ese nombre. La app sabe que son obras por «data-busqueda» y lee el título, el «.giro» mientras busca,
        el aviso si no hay ninguna y, de cada una, «data-obra» y su portada."""
        for _ in range(40):                 # tarda un par de segundos: se espera, en vez de enseñar que se está buscando
            if not ocupado(consulta):
                break
            time.sleep(0.1)
        if ocupado(consulta):
            return pagina(f"""<section class="tarjeta" data-busqueda="obras"><h1>🔎 Buscando «{html.escape(titulo)}»</h1>
<div class="estado-t"><span class="giro"></span> <b>Mirando qué obras hay…</b> <span class="chip">{int(time.time() - consulta["inicio"])} s</span></div>
<pre data-final>{html.escape(consulta["salida"]) or 'Empezando…'}</pre></section>""", refrescar=True, titulo="Buscando", activo="/candidatos")
        solo_campo = '<input type="hidden" name="solo_espana" value="1">' if solo else ""
        tarjetas = []
        for x in encontrado():
            img = (f'<img class="portada" src="/portada/{html.escape(x["id"])}" loading="lazy" alt="">' if x["portada"] else '<div class="sinportada">📕</div>')
            van = "" if not x["capitulos"] else f'{x["capitulos"]} cap.' if x["estado"] == "terminada" else f'va por el {x["capitulos"]}'
            chips = "".join(f'<span class="chip">{html.escape(str(t))}</span>' for t in (x["tipo"], x["año"], x["estado"], van, "+18" if x["adultos"] else "") if t)
            datos = html.escape(json.dumps(x, ensure_ascii=False), quote=True)
            tuya = '<span class="chip ok">📚 ya la tienes</span>' if x["tienes"] else ""
            tarjetas.append(
                f'<div class="cand{" tienes" if x["tienes"] else ""}" data-obra="{datos}">{img}<div class="info"><div class="fuente">{html.escape(x["titulo"])}</div>'
                + (f'<div class="otro">{html.escape(x["otro"])}</div>' if x["otro"] else "")
                + f'<div class="chips">{chips}{tuya}</div><div class="sub">{html.escape(x["autor"])}</div>'
                f'<form method="post" action="/anadir_obra">{solo_campo}<input type="hidden" name="obra" value="{html.escape(x["id"])}">'
                f'<input type="hidden" name="nombre" value="{html.escape(x["titulo"], quote=True)}">'
                f'<button type="submit" data-espera="Añadiendo…">{"Completar" if x["tienes"] else "Añadir"}</button></form></div></div>')
        en_fuentes = f"""<form method="post" action="/anadir" style="margin-top:20px"><input type="hidden" name="titulo" value="{html.escape(titulo, quote=True)}">
{solo_campo}<input type="hidden" name="modo" value="elegir"><button type="submit" class="sec" data-espera="Buscando…">¿No está? Buscar en las fuentes, que tarda más</button></form>"""
        cuerpo = (f"""<p class="pista" style="margin:0 0 14px">Di cuál es y el programa busca sus capítulos: los de España primero y, los que falten,
en español latinoamericano.</p><div class="cands">{''.join(tarjetas)}</div>""" if tarjetas else
                  '<div class="aviso mal">Los catálogos no responden ahora mismo. Prueba dentro de un rato, o busca en las fuentes.</div>' if "no responde" in consulta["salida"] else
                  '<div class="aviso mal">No se conoce ninguna obra que se llame así. Prueba con otro título, en romaji, inglés o español.</div>')
        return pagina(f"""<section class="tarjeta" data-busqueda="obras"><h1>🔎 «{html.escape(titulo)}» <span class="cont">{len(tarjetas)}</span></h1>
{cuerpo}{en_fuentes}</section>""", titulo="Búsqueda", activo="/candidatos")


if __name__ == "__main__":
    if not CRED["WEB_USER"] or len(CRED["WEB_PASS"]) < 8:
        sys.exit("Faltan BUSCADOR_USUARIO y BUSCADOR_CLAVE (de 8 caracteres o más) en el archivo .env")
    os.makedirs(PORTADAS, exist_ok=True)
    ThreadingHTTPServer(("0.0.0.0", PUERTO), Manejador).serve_forever()
