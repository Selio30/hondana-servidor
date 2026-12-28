# Servidor para Hondana

Lo que necesita [Hondana](https://github.com/Selio30/Hondana), una app de Android para leer manga y novela ligera, para funcionar entera con tu propio servidor. Todo va en Docker y se configura en un solo archivo.

| Servicio | Puerto | Para qué lo usa la app |
|----------|:------:|------------------------|
| [Kavita](https://www.kavitareader.com) | 5000 | Leer, descargar y guardar el progreso |
| [Suwayomi-server](https://github.com/Suwayomi/Suwayomi-Server) | 4567 | Descargar los capítulos y ver su cola |
| **Buscador** (`buscador/`) | 8091 | Buscar series por título y pedirlas desde el botón **+** |
| **Registro de lectura** (`registro/`) | 8092 | Guardar en tu servidor el historial de todo lo que lees |
| [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) | — | Lo usa Suwayomi con las fuentes que lo necesitan |
| [Komf](https://github.com/Snd-R/komf), opcional | — | Completar las fichas de Kavita |

Los dos primeros son de otras personas. El buscador y el registro son propios, solo con la biblioteca estándar de Python.

**No incluye fuentes, extensiones ni contenido.** Suwayomi viene vacío: tú eliges de dónde descarga, y te toca respetar los derechos de autor y las condiciones de cada sitio.

## Cómo encaja

```
Hondana ──► Buscador ──► Suwayomi ──► biblioteca/ ──► Kavita ──► Hondana
   └──────► Registro de lectura
```

1. Buscas una serie en la app y eliges una ficha. El buscador la pide en todas tus fuentes en español.
2. Por cada capítulo se queda con la mejor fuente que lo tenga y comprueba antes que las imágenes se descargan. Las que marques como de España van primero, y las demás rellenan los huecos.
3. Suwayomi descarga los capítulos en `biblioteca/`, Kavita los encuentra y la app los enseña.
4. Cada 6 horas se buscan capítulos nuevos.

## Requisitos

- Un servidor Linux con Docker y Docker Compose.
- Hondana, en un móvil con Android 16 o posterior.

## Instalarlo

**1. Descárgalo y crea las carpetas.** Suwayomi, el buscador y el registro usan el usuario 1000.

```sh
git clone https://github.com/Selio30/hondana-servidor.git
cd hondana-servidor
mkdir -p datos/{kavita/covers,suwayomi,buscador,registro,komf} biblioteca/{mangas,novelas}
cp komf/application.yml datos/komf/
sudo chown -R 1000:1000 datos/{suwayomi,buscador,registro} biblioteca
```

**2. Pon tus contraseñas.** Solo son obligatorias las cuatro primeras líneas en blanco de `.env`.

```sh
cp .env.ejemplo .env
chmod 600 .env
nano .env
```

**3. Arráncalo.**

```sh
docker compose up -d
```

**4. Prepara Suwayomi**, en `http://TU-SERVIDOR:4567`. Añade en sus ajustes el repositorio de extensiones que quieras usar e instala las fuentes en español.

**5. Prepara Kavita**, en `http://TU-SERVIDOR:5000`. Crea tu usuario y dos bibliotecas, en este orden: una de tipo manga con la carpeta `/manga` y otra de novela ligera con `/novelas`. Copia tu API key, de los ajustes de tu usuario, a `KAVITA_API_KEY` en `.env`, y aplícalo:

```sh
docker compose up -d                      # sin Komf
docker compose --profile fichas up -d     # con Komf
```

**6. Elige las fuentes que van primero**, si quieres. Esto enseña el número de cada una; las que pongas en `FUENTES_ESPANA` tienen prioridad:

```sh
docker compose exec buscador manga-add --fuentes
```

## Conectar la app

En Hondana, **Más → Ajustes → Servidores y seguimiento**:

| En la app | Dirección | Con qué se entra |
|-----------|-----------|------------------|
| Kavita | `http://TU-SERVIDOR:5000` | La API key de Kavita |
| Suwayomi-server | `http://TU-SERVIDOR:4567` | `SUWAYOMI_USUARIO` y `SUWAYOMI_CLAVE` |
| Buscador de mangas | `http://TU-SERVIDOR:8091` | `BUSCADOR_USUARIO` y `BUSCADOR_CLAVE` |
| Registro de lectura | `http://TU-SERVIDOR:8092` | La clave que se crea sola la primera vez |

```sh
docker compose exec registro cat /datos/clave
```

El buscador y el registro también se pueden abrir en el navegador, en esas mismas direcciones.

## Desde fuera de casa

Hondana no envía nada por HTTP fuera de la red local. Tienes dos opciones:

- **Una VPN**, como Tailscale o WireGuard. No hay que cambiar nada.
- **HTTPS con un proxy inverso**, como Nginx Proxy Manager o Caddy, con un nombre para cada servicio. Pon en `PROXY_IP` la dirección desde la que llega el proxy: el buscador y el registro bloquean durante una hora a quien falle la contraseña cinco veces, y sin ella bloquearían a todos a la vez.

No abras los puertos directamente en el router.

## Opcional

- **Novelas ligeras**: con `NOVELAS=si` y `docker compose build`, el buscador añade novelas con [lightnovel-crawler](https://github.com/dipu-bd/lightnovel-crawler), por enlace o, si pones `NOVELAS_FUENTES`, también por título. La imagen ocupa bastante más.
- **Avisos por Telegram** al terminar las descargas: `TELEGRAM_TOKEN` y `TELEGRAM_CHAT`. Se prueban con `docker compose exec buscador manga-add --probar-aviso`.
- **Cloudflare WARP** para las conexiones de Suwayomi: `docker compose -f docker-compose.yml -f docker-compose.warp.yml up -d`.

## Órdenes útiles

```sh
docker compose exec buscador manga-add --lista                       # tus series y de dónde sale cada una
docker compose exec buscador manga-add --sincronizar                 # buscar capítulos nuevos ahora
docker compose exec buscador manga-add --quitar "título"             # qué se borraría; con --confirmar, lo borra
docker compose exec buscador python3 kavita-escanear.py --forzar     # que Kavita lo revise todo
docker compose logs -f tareas                                        # lo que se hace solo
```

## Copias y actualizaciones

- **Copia** las carpetas `datos/` y `biblioteca/` y el archivo `.env`. Para que las bases de datos queden bien, para antes los servicios con `docker compose stop`.
- **Actualiza** con `git pull && docker compose pull --ignore-buildable && docker compose up -d --build`. Haz antes una copia: Kavita y Suwayomi cambian a veces su base de datos y no se puede volver atrás.

## Para desarrollar

Las pruebas no necesitan red ni dependencias, pero sí Linux:

```sh
cd buscador && python3 -m unittest
cd registro && python3 -m unittest
```

Hondana lee las mismas páginas del buscador que se ven en el navegador. Si cambias sus clases o sus formularios, hay que cambiar también la app. Lo comprueba `ContratoConHondana`, en `buscador/test_buscador.py`. Lo que la app envía al registro está en `registro/ejemplo.json`.

## Licencia

[Apache 2.0](LICENSE) para lo que hay en este repositorio. Kavita, Suwayomi, FlareSolverr, Komf, WARP y lightnovel-crawler se descargan de sus propios sitios y tienen cada uno la suya. Este proyecto no tiene relación con ellos.
