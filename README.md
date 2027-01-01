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

Los dos primeros son de otras personas. El buscador y el registro son propios, en Python: el registro solo usa su biblioteca estándar, y el buscador, además, [Tesseract](https://github.com/tesseract-ocr/tesseract), Pillow y numpy para revisar los capítulos.

**No incluye fuentes, extensiones ni contenido.** Suwayomi viene vacío: tú eliges de dónde descarga, y te toca respetar los derechos de autor y las condiciones de cada sitio.

## Cómo encaja

```
Hondana ──► Buscador ──► Suwayomi ──► biblioteca/ ──► Kavita ──► Hondana
   └──────► Registro de lectura
```

1. Buscas una serie en la app y dices cuál es. Vale el título en romaji, en inglés o en español, a medias o con alguna errata: en un par de segundos salen las obras que se llaman así.
2. El buscador la encuentra en tus fuentes en español y [escoge las mejores](#qué-obra-es-y-de-dónde-sale). Las que marques como de España van primero, y las demás rellenan los huecos.
3. Suwayomi descarga los capítulos en `biblioteca/`, y [se revisan](#la-revisión-de-los-capítulos) antes de enseñarlos.
4. Kavita los encuentra y la app los enseña, juntos en una sola serie aunque cada fuente la llame de una forma.
5. Cada 6 horas se buscan capítulos nuevos y se mira si alguna de tus series ha terminado. Cada noche, si alguna ha salido ya en una fuente de España.

## Requisitos

- Un servidor Linux con Docker y Docker Compose. Para revisar los capítulos hace falta 1 GB de memoria libre.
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

**5. Prepara Kavita**, en `http://TU-SERVIDOR:5000`. La primera vez tarda un minuto en contestar. Crea tu usuario y dos bibliotecas, en este orden: una de tipo manga con la carpeta `/manga` y otra de novela ligera con `/novelas`. En las dos, pon *Folder Watching* en *Off*: si no, Kavita enseña los capítulos nuevos antes de que [se revisen](#la-revisión-de-los-capítulos). Copia la clave *OPDS*, de *Settings → Auth Keys / OPDS*, a `KAVITA_API_KEY` en `.env`, y aplícalo:

```sh
docker compose up -d                      # sin Komf
docker compose --profile fichas up -d     # con Komf
```

Komf completa lo que vaya llegando y, poco a poco, lo que ya estuviera en Kavita: unas veinte series cada diez minutos.

- **El estado, el año y las etiquetas** son los suyos, y se conservan tras cada escaneo.
- **La sinopsis, los autores y los géneros** son los de la fuente, que están en español. Las novelas no traen géneros, y llevan los de Komf.
- **La portada** de Komf llega unos minutos después, y solo a las series que no tengan otra. La que elijas en Kavita se queda, y si quitas la suya no se vuelve a poner.

**6. Elige las fuentes que van primero**, si quieres. Esto enseña el número de cada una; las que pongas en `FUENTES_ESPANA` tienen prioridad:

```sh
docker compose exec buscador manga-add --fuentes
```

## Conectar la app

En Hondana, **Más → Ajustes → Servidores y seguimiento**:

| En la app | Dirección | Con qué se entra |
|-----------|-----------|------------------|
| Kavita | `http://TU-SERVIDOR:5000` | La clave *OPDS* del paso 5 |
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

## Qué obra es y de dónde sale

En la app se elige la obra, no la fuente. Cada web la llama de una forma y numera a su manera, y la que parece más completa no siempre lo es.

**Qué obras hay** lo dicen tres catálogos públicos, sin cuenta ni clave. De ellos solo se leen las fichas, no los capítulos:

| Catálogo | Qué se le pregunta |
|----------|--------------------|
| AniList | Qué obras se llaman así, con su portada, autor, año y estado |
| MangaUpdates | Lo mismo, para lo que no tiene AniList, los títulos en español y las erratas. También por qué capítulo van |
| MangaDex | Cómo se llama en español y en qué capítulo acaba |

Les llega lo que buscas y los títulos de tus series, desde tu servidor y no desde el móvil, que tampoco les pide las portadas. Si no responden, se puede buscar en las fuentes.

**De dónde sale** lo decide el buscador, que mira todas tus fuentes en español:

1. Las que marques como de España van primero.
2. Las demás rellenan lo que falte: se escogen las cinco más completas. Si se sabe en qué capítulo acaba la obra, los que pasan de ahí no cuentan.
3. Se descartan las que no se dejan descargar, las que publican la novela con el título del manga y las que no numeran como las demás. Hay webs que cuentan cada extra como un capítulo más: llegan más lejos que ninguna, pero cada número suyo es otro capítulo. Se descubre comparando las páginas de unos pocos.

- **Si ya tienes la serie**, se completa: no se duplica ni se vuelve a descargar lo que ya está.
- **Si una obra no sale**, al final de la lista se puede buscar en las fuentes y elegir una ficha. Tarda entre 20 y 70 segundos.
- **Con Hondana 0.14.4 o anterior** se sigue eligiendo la ficha de una fuente. Buscar por obra necesita la 0.14.5.

## La revisión de los capítulos

Las fuentes publican a veces el original sin traducir, repiten capítulos, los dejan a medias o los numeran distinto que las demás. Por eso cada capítulo nuevo se mira antes de que llegue a Kavita:

| Qué se mira | Qué pasa si está mal |
|-------------|----------------------|
| **El idioma**: se lee el texto de unas páginas | Se quita y se pide a otra fuente. Si ninguna lo tiene en español, se vuelve a probar a los días |
| **Si está entero**: que las páginas se abran y no sean muchas menos que en otras fuentes | Se pide a otra fuente, y el que había no se borra hasta tener el bueno |
| **Si es de esa serie**, cuando tiene muchas más páginas que en otras fuentes y el dibujo no coincide | Se quita y se pide a otra |
| **Si está repetido**, con otro número o dentro de otro capítulo | Se quita y no se vuelve a pedir |
| **Si las páginas van sueltas**: hay fuentes que las pegan en tiras larguísimas | Se cambia por el de una fuente que las tenga sueltas. Los webcómics se quedan como están |
| **La numeración**, al pasar de una fuente a otra | Se compara el dibujo, votan todas las fuentes y se corrige el número de la que se equivoca |

Si un archivo trae el capítulo entero dos veces seguidas, se queda una. Y cuando un capítulo sale en una fuente de España, el que tenías no se borra hasta que el nuevo está revisado.

- **Lo que se cambia** se avisa por Telegram, si lo has configurado, y se ve siempre con `docker compose logs tareas`.
- **Si no estás de acuerdo** con un descarte, recupéralo con `revisar-capitulos --aceptar` y el número que sale entre corchetes en el aviso.
- **Tarda** unos segundos por capítulo, así que lo recién bajado aparece en Kavita unos minutos después. La primera vez se repasa toda la biblioteca, por tandas: con miles de capítulos son horas, pero no impide leer ni añadir series.
- **Si la revisión fallara**, los capítulos se enseñan igual a las dos horas.

Lo que se decide para cada serie queda en `datos/buscador/series.json`. También se puede cambiar a mano, con `tareas` parado: los campos están explicados al principio de [`manga-add.py`](buscador/manga-add.py).

## Opcional

- **Novelas ligeras**: con `NOVELAS=si` y `docker compose up -d --build`, el buscador añade novelas con [lightnovel-crawler](https://github.com/dipu-bd/lightnovel-crawler), por enlace o, si pones `NOVELAS_FUENTES`, también por título. La imagen ocupa bastante más.
- **Avisos por Telegram** al terminar las descargas y cuando la revisión cambia algo: `TELEGRAM_TOKEN` y `TELEGRAM_CHAT`. Se prueban con `docker compose exec buscador manga-add --probar-aviso`.
- **Webcómics con imágenes de más**: hay fuentes que meten en cada capítulo anuncios o portadas de otros cómics. Pon sus números en `FUENTES_CON_SOBRAS` y se quitarán.
- **Cloudflare WARP** para las conexiones de Suwayomi: `docker compose -f docker-compose.yml -f docker-compose.warp.yml up -d`.

## Órdenes útiles

```sh
docker compose exec buscador manga-add --lista                       # tus series y de dónde sale cada una
docker compose exec buscador manga-add --obras "título"              # qué obras se llaman así, con su ID
docker compose exec buscador manga-add --obra ID --simular           # de qué fuentes saldría; sin --simular, la añade
docker compose exec buscador manga-add --sincronizar                 # buscar capítulos nuevos ahora
docker compose exec buscador manga-add --quitar "título"             # qué se borraría; con el título exacto y --confirmar, lo borra
docker compose exec buscador revisar-capitulos --informe "título"    # qué se cambiaría en una serie (menos el idioma), sin tocar nada
docker compose exec buscador revisar-capitulos --aceptar ID          # dar por bueno un capítulo descartado
docker compose exec buscador revisar-capitulos --espana "título"     # buscarla ahora en tus fuentes de España
docker compose exec buscador python3 kavita-escanear.py --forzar     # que Kavita lea otra vez toda la biblioteca
docker compose exec buscador python3 kavita-fichas.py --forzar       # que Komf complete ya todas las fichas que falten
docker compose logs -f tareas                                        # lo que se hace solo
```

## Copias y actualizaciones

- **Copia** las carpetas `datos/` y `biblioteca/` y el archivo `.env`. Para que las bases de datos queden bien, para antes los servicios con `docker compose stop`.
- **Actualiza** con `git pull && docker compose pull --ignore-buildable && docker compose up -d --build`. Haz antes una copia: Kavita y Suwayomi cambian a veces su base de datos y no se puede volver atrás.
- **Si tienes miles de capítulos**, usa Kavita 0.9.2 o posterior. En cada escaneo lee solo lo que ha cambiado, y una vez por semana lo repasa todo. Con los anteriores hay que leer cada vez la biblioteca entera.
- **Para empezar con un Kavita de cero**, páralo todo con `docker compose --profile fichas down`, borra `datos/kavita` y `datos/komf/database.sqlite`, y repite los pasos 3 y 5, con las bibliotecas en el mismo orden. Pon la clave nueva también en la app. Con Hondana 0.14.13 o posterior, cada serie sigue con lo leído y lo descargado; en el registro sigue con su historial, y Komf vuelve a completar las fichas. Se reconocen por el título.
- **Si ya usabas Komf**, copia otra vez su configuración con `cp komf/application.yml datos/komf/` y reinícialo con `docker compose restart komf`. Con la de antes, cada capítulo nuevo cambia la portada que hayas elegido y pone la sinopsis en inglés, las novelas llevan los datos de su manga y Kavita tiene que leer la biblioteca entera en cada escaneo. Si la habías modificado, vuelve a hacer tus cambios en la nueva.
- **Si vienes de una versión sin revisión de capítulos**, al actualizar se repasará lo que ya tenías y se irá cambiando lo que esté mal. Para verlo antes, para `tareas` y pide un informe con `revisar-capitulos --informe`.

## Para desarrollar

Las pruebas no necesitan red. Las del buscador se pasan dentro de su imagen, que ya lleva lo que hace falta; las del registro, con cualquier Python en Linux:

```sh
docker compose build buscador
docker run --rm -v "$PWD/buscador:/pruebas:ro" -w /pruebas hondana-buscador python3 -m unittest
(cd registro && python3 -m unittest)
```

Hondana lee las mismas páginas del buscador que se ven en el navegador. Si cambias sus clases o sus formularios, hay que cambiar también la app. Lo comprueban `ContratoPorObra` y, para las versiones anteriores de la app y lo que no está en los catálogos, `ContratoConHondana`, en `buscador/test_buscador.py`. Lo que la app envía al registro está en `registro/ejemplo.json`.

## Licencia

[Apache 2.0](LICENSE) para lo que hay en este repositorio. Kavita, Suwayomi, FlareSolverr, Komf, WARP, Tesseract, numpy, Pillow y lightnovel-crawler se descargan de sus propios sitios y tienen cada uno la suya. Este proyecto no tiene relación con ellos ni con los catálogos que consulta.
