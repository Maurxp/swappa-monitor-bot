# Swappa Monitor 2.0 💚

Bot de Telegram que revisa Swappa con tus filtros y **solo te avisa de anuncios nuevos o que bajan de precio**.
Es la modernización del antiguo `swappa-monitor-bot` (Heroku + undetected-chromedriver).

## Qué cambió respecto al bot anterior

| Antes | Ahora |
|---|---|
| Selectores fijos (`xui_card_listing`, `div.attrs`, `span.color_battery`). Se rompieron con el rediseño de Swappa en tarjetas | Localiza cada anuncio por su **código** (`LABJ77478`) y lee el texto de la tarjeta. Además intercepta el JSON que carga la página y el JSON-LD. No depende de nombres de clases |
| Abría un Chrome nuevo en cada revisión, con la versión fija a 145 | **Playwright** con un navegador persistente reutilizado y perfil con cookies. Si instalas `patchright`, lo usa automáticamente |
| Reenviaba todos los resultados en cada revisión | Recuerda lo ya visto (SQLite): avisa **solo de lo nuevo** y de **bajadas de precio** |
| Si el parser fallaba, simplemente no llegaban mensajes | **Alerta de salud**: te avisa si Swappa dice que hay anuncios y no se lee ninguno, o tras N revisiones vacías. `/debug` te manda una captura y el JSON extraído |
| Heroku Scheduler externo + Chrome nuevo en cada revisión | Scheduler interno en el worker. PostgreSQL en Heroku (`DATABASE_URL`) o SQLite en un VPS, Raspberry Pi o PC con Docker |
| Cualquiera podía usar el bot | `ALLOWED_CHAT_IDS` |
| HTML sin escapar, mensajes truncados a 15 resultados | HTML escapado y mensajes troceados bajo el límite de Telegram |
| Filtros: precio, condición, batería | También: precio mínimo, varias condiciones, almacenamiento, operador, color, palabras a incluir o excluir, vendedores a excluir y número de páginas |

**Lo que se conserva del bot anterior:** los comandos `/remind`, `/myreminders` y `/stopreminder` (siguen funcionando como alias), el formato `/remind URL 700 Good 90 2h`, el filtro de batería "estricto" (sin dato = descartado), la paginación con `?page=N`, la búsqueda inmediata al crear la alerta y el estilo de los mensajes. Con `migrate-legacy` puedes importar las alertas que tenías en Postgres.

## Puesta en marcha

1. Crea el bot con [@BotFather](https://t.me/BotFather) y copia el token.
2. `cp .env.example .env` y pon `TELEGRAM_TOKEN`.
3. Arranca el bot, escríbele `/id` y pon ese número en `ALLOWED_CHAT_IDS`. Luego reinícialo.

### Con Docker (recomendado)
```bash
docker compose up -d --build
docker compose logs -f
```

### En Heroku (app `swappa-monitor-bot`)

Despliega solo al hacer push a `main` (integración con GitHub). Lo que necesita la app:

* **Dyno:** `worker: python -m swappa_monitor bot` (ver `Procfile`). El scheduler va dentro del worker: borra el job
  `python3 main.py run_scheduler_check` de Heroku Scheduler (ahora no hace nada, pero cada ejecución arranca un dyno).
* **Buildpacks:** `heroku/python` y `heroku-buildpack-chrome-for-testing`. El de `chromedriver` ya no hace falta.
  El Chrome del buildpack se detecta solo (`/app/.chrome-for-testing/chrome-linux64/chrome`); no se ejecuta `playwright install`.
* **Base de datos:** `heroku-postgresql`. Con `DATABASE_URL` definida se usa PostgreSQL en lugar de SQLite
  (el disco del dyno se borra en cada reinicio). Tablas nuevas: `watches`, `seen`, `meta`.
* **Alertas del bot anterior:** en el primer arranque se importan solas desde la tabla `reminders` de la misma base
  (las parejas Good/Mint de la misma búsqueda se unen en una alerta). `reminders` no se modifica.
  Para no importarlas: `IMPORT_LEGACY_REMINDERS=false`.
* **Variables:** `TELEGRAM_TOKEN` y `DATABASE_URL` (ya existen). Opcional: `ALLOWED_CHAT_IDS`.
* En Heroku (variable `DYNO`) Chrome arranca con menos procesos (`LOW_RESOURCES`), por el límite del dyno Basic.

```bash
heroku logs -a swappa-monitor-bot --tail
heroku releases:rollback -a swappa-monitor-bot     # volver a la versión anterior
```

### Sin Docker
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install --with-deps chromium
python -m swappa_monitor bot
```
En una Raspberry Pi (ARM64) funciona igual. Si Playwright no trae Chromium para tu sistema, instala `chromium` con apt y usa `CHROME_PATH=/usr/bin/chromium`.

## Uso en Telegram

```
/watch https://swappa.com/listings/apple-iphone-15-pro max=550 cond=mint,good bat=90 every=30m
/watch https://swappa.com/listings/google-pixel-8 max=350 storage=256 carrier=unlocked exclude=cracked,"for parts"
/remind https://swappa.com/listings/apple-iphone-15 700 Good 90 2h      ← formato antiguo
```

| Parámetro | Ejemplo | Nota |
|---|---|---|
| `max=` `min=` | `max=550` | USD |
| `cond=` | `cond=mint,good` | new, mint, good, fair |
| `bat=` | `bat=90` | Sin dato = se descarta. Con `bat_unknown=ok` se aceptan |
| `storage=` | `storage=256,512` | |
| `carrier=` | `carrier=unlocked` | |
| `color=` | `color=black` | |
| `include=` `exclude=` | `exclude=cracked,"for parts"` | Busca en el título y en el texto de la tarjeta |
| `seller_exclude=` | `seller_exclude=fulano` | |
| `every=` | `15m`, `2h`, `1d` | Mínimo `MIN_INTERVAL_MINUTES` (10 por defecto) |
| `pages=` | `pages=5` | Por defecto **automático**: con `max=`, ordena por precio y pasa páginas hasta superar el máximo (tope 10). Sin `max=`, 3 páginas. 50 anuncios por página |
| `drops=off` | | No avisar de bajadas de precio |
| `name=` | `name="iPhone barato"` | |

**Tip:** aplica primero en la web de Swappa todos los filtros que ofrece (operador, almacenamiento, condición, orden) y pega esa URL. Así se cargan menos páginas y el bot solo afina lo que la web no permite filtrar.

`/help` tiene secciones con botones (crear, filtros, gestionar, cómo funciona) y `/list` muestra botones por alerta para revisar, pausar o eliminar.

Otros comandos: `/list`, `/check N` (revisa ya y muestra todo lo que cumple), `/pause N`, `/resume N`, `/delete N`, `/debug N` e `/id`.

Sirve para cualquier categoría de Swappa (laptops, consolas, tablets…): en esos casos los filtros de texto (`include`/`exclude`) son los más útiles.

## Línea de comandos

```bash
python -m swappa_monitor scrape "https://swappa.com/listings/apple-iphone-15-pro" -f "max=550 cond=mint bat=90"
#   (ejemplo de salida)
#   ✅ LABJ77478  $  455.00  good  bat= 97  128GB  Verizon    Blue
#      LABG11053  $  389.00  fair  bat= 86  128GB  Verizon    Black   ← condición fair
python -m swappa_monitor debug "https://swappa.com/listings/apple-iphone-15-pro"   # HTML + captura + extract.json en data/debug/
python -m swappa_monitor check            # una sola pasada por las alertas pendientes (para cron, sin bot corriendo)
LEGACY_DATABASE_URL=postgres://... python -m swappa_monitor migrate-legacy   # requiere psycopg2-binary
```

## Si deja de funcionar

1. Te llegará el aviso 🛠️ o verás 0 resultados. Ejecuta `/debug N` o el comando `debug`.
2. Mira la captura: si es una verificación anti-bot, prueba `BROWSER_CHANNEL=chrome` (Chrome real), `pip install patchright && patchright install chromium`, `HEADLESS=false` (con `xvfb-run` en un servidor) o `PROXY_URL` con una IP residencial de EE. UU.
3. Si la página carga bien pero no se leen anuncios, el archivo `*-extract.json` muestra qué tarjetas encontró. El parser está en `swappa_monitor/parsing.py` y la extracción en el navegador en `EXTRACT_JS`, dentro de `scraper.py`.

## Buenas prácticas

Una sola navegación a la vez, pausas aleatorias entre páginas, imágenes bloqueadas para ahorrar ancho de banda e intervalo mínimo de 10 minutos. Es para uso personal: no bajes el intervalo de forma agresiva.

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q          # incluye pruebas en un Chrome real con HTML de ejemplo (rediseño en tarjetas y maquetación antigua)
```
