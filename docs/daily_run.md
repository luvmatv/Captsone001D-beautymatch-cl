# Corrida diaria de precios

`python -m src.daily_run` hace la corrida completa:

1. scrapers de Preunic, Maicao, Salcobrand, dperfumes, Dreams Parfums y Beauty Perfumes, en ese
   orden (Beauty Perfumes al final y con 10 s entre páginas: a las ~09:14 respondía `429`);
2. carga a `raw_listings` y `price_history`;
3. embeddings de las publicaciones nuevas o renombradas;
4. pipeline de matching entre las seis tiendas (`MATCHING_STORES` en
   `src/matching/pipeline.py`).

Una tienda que se scrapea pero no está en `MATCHING_STORES` acumula historial
de precios, pero sus publicaciones quedan `pending`, sin producto, y la API
no las muestra. Así entró Salcobrand hasta que se validó su matching.

Está pensada para correr una vez al día desde el Programador de tareas de Windows.

## Programarla (una vez)

1. Dejar Docker arrancando solo. Con la base en Neon (producción, desde el
   2026-10-27) Docker ya no es la base: su contenedor `bm-pg` solo presta el
   `pg_dump` 17 para el respaldo de cada corrida. Con la base local, también es la base.
   - Docker Desktop → Settings → General → **Start Docker Desktop when you sign in**.
   - `docker update --restart unless-stopped bm-pg`
2. Descargar el modelo de embeddings (~1 GB, con internet). Si ya corriste
   `python -m src.matching.embeddings` alguna vez, ya está descargado:

   ```powershell
   python -m src.matching.embeddings --download-model
   ```
3. Registrar la tarea (desde la raíz del proyecto; no requiere administrador):

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1              # 09:00
   powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -Time 21:30  # otra hora
   ```

   Agrega `-WakeToRun` para que despierte el equipo si está suspendido.

Para correrla en el momento: `Start-ScheduledTask -TaskName "BeautyMatch - corrida diaria"`.
Para quitarla: `Unregister-ScheduledTask -TaskName "BeautyMatch - corrida diaria"`.

### Horario

| Hora | Tarea | Qué hace |
|---|---|---|
| 09:00 | `BeautyMatch - corrida diaria` (`-m src.daily_run`) | La corrida completa: las seis tiendas, Beauty Perfumes al final (~09:20), carga, embeddings, matching y respaldo. Con la base en Neon dura ~45 min |
| 12:00 | `BeautyMatch - reintento 429` (`-m src.daily_run --retry-rate-limited`) | Solo si hoy (hora de Chile) el **único** scrape de Beauty Perfumes terminó por `429 Too Many Requests` (`failed` si fue en la primera página, `partial` si fue después): lo scrapea una vez más y carga solo los listados sin precio hoy. **No respalda** (el respaldo del día es el de las 09:00) y **solo calcula embeddings y empareja si la carga cambió algún listado** (uno nuevo, reactivado o renombrado); si solo agregó precios, `summary.log` lo dice con "sin emparejar: solo precios". En `summary.log` la línea dice "reintento tras 429". Si no hay nada que reintentar no hace nada: no contacta la tienda, no toma el candado y no escribe ni en la base ni en `summary.log` |

El reintento es una sola vez al día: si a las 12:00 también recibe 429, la
tienda queda sin precios ese día (los anteriores se mantienen, nada se
desactiva). Nunca se reintenta otro tipo de falla ni otra tienda. Un fallo por
429 queda con `stop_reason = rate_limited` en `scrape_run_stores` (antes,
`exit_code_1`).

Un listado tiene un precio por día. En toda corrida, también en una manual,
los listados que ya tienen precio hoy (hora de Chile) quedan tal como estaban
aunque se vuelvan a leer: ni precio nuevo, ni datos actualizados, ni
desactivación; la nota del `scrape_run_stores` dice cuántos fueron. Si el
reintento solo lee páginas que la mañana ya trajo, no agrega precios y queda
`failed`, y su archivo tampoco se carga al día siguiente, porque ya quedó
registrado como cargado.

Para corregir a propósito una lectura mala de hoy, una corrida manual con
`--replace-today` (`python -m src.daily_run --stores maicao --replace-today`)
vuelve a scrapear y el precio nuevo **reemplaza** al de hoy de cada listado que
lea con precio; el resto queda como estaba. `summary.log` lo marca con
"reemplaza los precios de hoy". No se combina con `--skip-scrape` ni con
`--retry-rate-limited`. El precio reemplazado no se puede recuperar salvo desde
el respaldo. `python -m src.loader.raw_listings` sigue la misma regla y acepta
la misma opción.

Registrar el reintento (una vez, desde `C:\BeautyMatch\prod`):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -Time 12:00 -WakeToRun `
    -TaskName "BeautyMatch - reintento 429" -Arguments "-m src.daily_run --retry-rate-limited"
```

Si la corrida de las 09:00 parte tarde (el computador estaba suspendido) y
sigue en curso a las 12:00, el reintento no encuentra todavía el fallo, o se
topa con esa corrida (`SKIPPED`), y ese día no reintenta.

**Qué tiene que estar encendido:** el computador con tu sesión iniciada (puede
estar bloqueado) e internet, para los scrapers y para Neon. Docker Desktop
solo hace falta para el respaldo del final: si `bm-pg` está apagado, la
corrida lo levanta en ese momento; si no puede, la corrida sigue y
`summary.log` termina en `respaldo falló`. Con la base local, la corrida lo
levanta al empezar y espera hasta 3 minutos. Si el
computador estaba apagado a la hora programada, la tarea corre apenas se encienda.

**Modelo de embeddings sin conexión:** la corrida carga el modelo desde el disco
(`HF_HUB_OFFLINE=1`, solo archivos locales en `%USERPROFILE%\.cache\huggingface\hub`)
y no consulta a Hugging Face. Si el modelo no está descargado, el paso de
embeddings falla con este mensaje (los precios de la corrida quedan cargados
igual y la corrida queda `partial`):

```
embedding model intfloat/multilingual-e5-base is not downloaded (cache: ...).
Download it once, with internet: python -m src.matching.embeddings --download-model
```

## Revisar cómo salió

- **`artifacts/runs/summary.log`**: una línea por corrida, para leer sin terminal:

  ```
  2026-09-28 09:11  OK       preunic ok 500 prod +500 precios | maicao ok 305 prod +305 precios | embeddings +3 | errores 0 | run_20260928T120000Z.log
  2026-09-29 09:40  PARTIAL  preunic failed [timeout] | maicao ok 305 prod +305 precios | embeddings +0 | errores 1 | run_20260929T120000Z.log
  ```

  Si el matching movió un `product_id` a un producto que no tiene ninguna de
  sus publicaciones anteriores, la línea termina en
  `| product_id intercambiados N: revisar`. Por construcción debería ser 0
  (ver [known_data_issues.md](known_data_issues.md#un-product_id-pasó-a-nombrar-otro-producto-shakira-dance-1510)).
  Los conteos de cada corrida (fusiones, divisiones, intercambios, filas que
  cambiaron de clave, ids nuevos) quedan en `scrape_runs.pipeline_stats`, bajo
  `product_ids`.

- **`artifacts/runs/run_<fecha>.log`**: el detalle de esa corrida (cada paso, errores con traza).
- **`python -m src.daily_run --status`**: las últimas corridas desde la base, con notas y errores por tienda.
- **Programador de tareas → "Resultado de la última ejecución"**: `0x0` si salió `ok`;
  `0x1` si salió `partial` o `failed`; `0x2` si la corrida se cayó; `0x3` si no
  corrió porque ya había otra en curso, otro proceso escribiendo en la base o
  no había red (`summary.log` dice cuál).

**Una corrida a la vez.** Si se inicia una corrida mientras otra sigue en curso
(por ejemplo, la tarea programada y un `python -m src.daily_run` a mano), la
segunda no hace nada y deja una línea en `summary.log`:

```
2026-09-30 09:00  SKIPPED  another daily run is in progress (pid 6064 since 2026-09-30 08:58:12)
```

El bloqueo lo libera el sistema operativo cuando termina la corrida que lo
tiene, aunque se caiga o se cierre a la fuerza: nunca queda trabado.

**Un proceso escribiendo en la base a la vez.** El bloqueo anterior es por
carpeta: no ve una corrida que parte desde otra copia del proyecto (por
ejemplo, `C:\BeautyMatch\prod` y la carpeta de desarrollo). Por eso la
corrida diaria, el loader a mano (`python -m src.loader.raw_listings`) y el
matching a mano (`python -m src.matching.pipeline`, salvo `--dry-run`) toman
además un candado en la propia base antes de escribir. Si otro proceso lo
tiene, no escriben nada: la corrida queda `SKIPPED` (código `0x3`) y el
loader o el matching terminan con un mensaje que dice quién lo tiene:

```
2026-10-07 09:00  SKIPPED  another process is writing to the database: daily_run C:\BeautyMatch\prod (pid 4120, connected since 2026-10-07 08:59:58, active)
```

El candado va con la conexión: si el proceso se cae o se corta la conexión,
la base lo suelta sola. Esa conexión pasa 15-20 minutos sin uso mientras
corren los scrapers; tiene keepalives de TCP (un paquete por minuto) para
que Docker o la red no la corten por inactividad. Antes de cada paso que escribe (cargar una tienda,
embeddings, matching) la corrida comprueba que su conexión sigue viva y que
el candado sigue siendo suyo; si no, se detiene sin escribir más, queda
`failed` y la nota empieza con `lock:`.

`python -m src.daily_run --status` muestra en su primera línea quién tiene el
candado ahora, o `free (nothing is writing now)`. **Antes de aplicar una
migración a mano, mirar `--status`** y aplicarla solo si dice `free`: una
migración no toma el candado y no debe correr junto a una carga.

**Sin red, la corrida no parte.** Antes de scrapear, la corrida comprueba
que los dominios de las tiendas se resuelven (DNS; no se le pide nada a la
tienda). Tiene que resolverse al menos uno, dos veces seguidas con 30 s de
diferencia, así que una corrida normal parte 30 s después de iniciarse. Si
no lo logra, reintenta cada 30 s hasta 10 minutos; si la red no vuelve, la
corrida queda `SKIPPED` (código `0x3`) sin conectarse a la base, sin tomar el
candado y sin fila en `--status`:

```
2026-10-07 09:00  SKIPPED  sin tiendas cargadas | embeddings +0 | errores 1 | run_20261007T120004Z.log | sin red: ningún dominio de tienda resolvió 2 veces seguidas en 10 min (preunic.cl, www.maicao.cl, salcobrand.cl, beautyperfumes.cl)
```

Pedir dos resoluciones seguidas evita partir con una conexión que dura un
minuto, como el 7 de octubre de 2026, cuando el Wi-Fi se conectó y desconectó
32 veces en la mañana. Si la red se corta con la corrida ya empezada, las
tiendas que no alcanzaron a scrapearse quedan `failed` como antes. Que
falle el dominio de una sola tienda no cuenta como falta de red: la corrida
parte y esa tienda falla sola. Con `--skip-scrape` no se comprueba la red.

## Estados

| Estado | Tienda | Corrida |
|---|---|---|
| `ok` | Scrape completo y cargado | Todo salió bien |
| `partial` | Se cargaron precios, pero el scrape no terminó limpio o no trae el catálogo completo (ver abajo) | Algo falló, pero hubo precios nuevos |
| `failed` | No se cargó nada | No se cargó ningún precio |

Un scrape **terminó limpio** cuando recorrió todo el catálogo: en Preunic
desaparece el botón "cargar más" (`catalog_exhausted`); en Maicao, la última
página trae menos productos que el tamaño de página (`short_page`). Si el
catálogo de Maicao es múltiplo exacto de 12 no hay página corta: la que sigue
a la última llena viene vacía (`empty_page`). Eso cuenta como fin limpio solo
si todas las páginas leídas vinieron llenas y lo leído es exactamente el total
que declara la API de búsqueda (`site_total_reported`); si no, `partial`.

Solo un scrape que terminó limpio **y** trae el catálogo completo desactiva
las publicaciones que ya no aparecen. "Catálogo completo" depende de la tienda:

- **Preunic:** la categoría muestra su total ("497 productos") y el scraper lo
  guarda en `pagination.site_total`. Las publicaciones leídas tienen que ser
  **exactamente** ese número. Si no coinciden, o la página no mostró el total,
  se cargan los precios, no se desactiva nada y la tienda queda `partial` con
  una nota ("read 496 listings, the store reports 497"). Cuando las
  publicaciones distintas no cuadran, el scraper lee el listado una segunda vez
  (ver "Orden con empates" en [known_data_issues.md](known_data_issues.md)); si
  la unión de las dos pasadas no es confiable, marca `listing_complete: false`
  y la tienda queda `partial` aunque los números cuadren ("listing not
  complete (…)"). Desde el 14/10 Preunic tiene **varias categorías**
  (`config/scraping.json`): cada una se compara con su propio total y la
  tienda está completa solo si todas cuadran. Además, una **alerta** deja la
  tienda `partial` sin desactivar nada (pero cargando los precios) si el total
  de la tienda baja más de un 10 % respecto del último listado completo (una
  categoría que baja con la tienda estable es una reorganización y no
  alerta), o si más del 10 %
  de las publicaciones leídas son nuevas (ver "Catálogo dividido en dos
  categorías" en [known_data_issues.md](known_data_issues.md)).
- **Maicao:** la página no muestra el total, pero cada página del listado lo
  pide a la API de búsqueda de la tienda (`total` en la respuesta). El
  scraper escucha esas respuestas, sin hacer consultas propias, y guarda el
  último total en `pagination.site_total`. Se aplica la misma regla exacta que
  en Preunic. Si el scraper no logró leer el total (la respuesta cambió o no
  llegó), vuelve a la regla anterior, al menos el 80 % de las publicaciones
  activas de la tienda, y lo deja anotado: "store total not captured: used
  the 80% coverage rule".

Un scrape cortado (tiempo máximo de 30 min, error) solo agrega precios de
publicaciones ya conocidas y no desactiva nada.

### Límite de desactivación (todas las tiendas)

Aunque un scrape esté completo según las reglas de arriba, si fuera a
desactivar **más del 25 %** de las publicaciones activas de la tienda, no
desactiva ninguna: carga los precios y deja la tienda `partial` con una nota
como esta:

```
would deactivate 236 of 419 active listings (56% > 25%): nothing deactivated
```

Es una defensa contra un listado incompleto que cuadra con su propio total,
como el de Salcobrand filtrado por "Ofertas Cyber" en octubre de 2026 (ver
[known_data_issues.md](known_data_issues.md)). Un cambio real del catálogo
suele ser mucho menor (Preunic, fines de septiembre: ~36 de ~500).

Qué hacer cuando aparece esa nota:

1. **Revisar si el cambio es real.** Abrir la categoría de la tienda en el
   navegador y comparar su total con el último scrape completo (el número de
   publicaciones activas de la tienda en la base). Mirar si hay filtros
   aplicados por defecto (un evento de ofertas, una ubicación) o una
   categoría reorganizada. Revisar en el JSON del scrape
   (`artifacts/raw/<tienda>_<fecha>.json`) qué productos faltan.
2. **Si no es real** (listado filtrado, página rota): no hacer nada. Las
   publicaciones siguen activas y la corrida siguiente vuelve a intentarlo.
   Si el problema persiste, corregir el scraper.
3. **Si es real** (la tienda de verdad dejó de vender esos productos): hacer
   un respaldo de la base (ver abajo) y cargar ese mismo archivo a mano,
   subiendo el límite solo para esa carga:

   ```powershell
   python -m src.loader.raw_listings --deactivate-missing --max-deactivation-share 0.6 artifacts\raw\<tienda>_<fecha>.json
   ```

   El límite elegido tiene que cubrir la proporción de la nota (56 % → 0.6).
   La carga es idempotente: los precios de ese archivo ya están y no se
   duplican; solo se desactivan las publicaciones que faltan.

## Si algo falla

| Falla | Qué pasa |
|---|---|
| Un scraper se cae o se pasa de tiempo | Las otras tiendas se scrapean y cargan igual |
| Beauty Perfumes responde `429 Too Many Requests` | Se scrapea al final de la corrida, con 10 s entre páginas (desde el 2026-10-30, tras 429 a las ~09:14). Si igual llega un 429, espera lo que pide `Retry-After`, entre 30 y 60 s (sin el encabezado, 30 s y luego 60 s) y reintenta la página, 3 intentos en total; si sigue en 429, la tienda queda `partial` (solo precios de lo leído, sin desactivar) o, si no alcanzó a leer nada, `failed`; en ambos casos con `stop_reason = rate_limited`, y a las 12:00 se reintenta una sola vez (ver *Horario*) |
| No hay red al iniciar | Espera hasta 10 min a que los dominios de las tiendas resuelvan dos veces seguidas; si no, `SKIPPED` "sin red" sin tocar la base |
| La base está caída todo el día | Los scrapers corren igual; la corrida siguiente carga esos archivos (`backfill`) |
| Embeddings o matching fallan | Los precios ya quedaron guardados; se reintenta al día siguiente |
| El modelo de embeddings no está descargado | El paso de embeddings falla con el mensaje de arriba; descargarlo con `--download-model` |
| El computador se apaga a mitad | La corrida queda `RUNNING` sin hora de término; la siguiente la cierra como `failed` ("abandonada", con nota en `summary.log`) y carga lo pendiente |
| A la base le falta una migración | La corrida se detiene antes de scrapear o escribir nada (ver abajo) |
| La base remota (Neon) no responde al iniciar | Se reintenta ~2 min (6 intentos, 20 s entre ellos); si sigue sin responder, los scrapers corren igual y la siguiente carga los archivos |
| Se cae la red con la base remota a mitad de corrida | Se pierde la conexión y con ella el candado: la corrida para antes del siguiente paso que escribe. Cada archivo se carga en una transacción y el pipeline escribe en una sola, así que no queda nada a medias; los JSON quedan para la corrida siguiente |
| Neon suspende el cómputo a los 5 min sin consultas (plan gratis) | Mientras corren los scrapers (15-20 min), la conexión del candado hace `SELECT 1` cada 60 s para que Neon no la corte (la corrida 60, 2026-10-28, perdió el candado así). El log dice cuántos hizo. Si uno falla, los scrapers terminan igual y la corrida para antes de cargar (`failed`, "keeping the database connection awake failed"); la siguiente carga esos JSON |

### Migraciones pendientes

Al empezar, ya conectada a la base y con el candado de escritura tomado
(orden: red, conexión, candado, esquema), la corrida compara los archivos
`database/NNN_*.sql` del árbol desde el que corre con la tabla
`schema_migrations` de la base. Si falta alguno, o si la tabla no existe o no
se puede leer (una base anterior a la 005), **no scrapea ni escribe nada**,
queda `failed` y `summary.log` dice qué falta:

```
... FAILED   sin tiendas cargadas | ... | schema: the database is missing migrations: database/006_....sql. Back it up and apply them ...
```

Qué hacer: respaldar la base (ver abajo) y aplicar las migraciones que faltan,
en orden, con el comando del README. Cada migración se registra sola en
`schema_migrations`. La corrida siguiente vuelve a la normalidad. El loader y
el pipeline, corridos a mano, hacen el mismo chequeo.

Opciones útiles: `--stores maicao` (solo una tienda), `--skip-scrape` (solo cargar
pendientes, embeddings y matching), `--timeout 45` (minutos por scraper).

## Etiquetas en la copia de producción

La corrida diaria corre desde una copia aparte del repositorio,
`C:\BeautyMatch\prod`, que solo se actualiza con `git pull` desde `main` en
GitHub. El pipeline lee las etiquetas humanas de `data/labeled/*.csv` **de esa
copia**. Por eso una etiqueta solo cuenta cuando está:

1. **escrita** en el CSV, en la copia de trabajo (la de OneDrive);
2. **commiteada** en `main`;
3. **subida** a GitHub (desde GitHub Desktop);
4. **traída** a la copia de producción con `git pull`:

   ```powershell
   cd C:\BeautyMatch\prod
   git pull
   ```

Hasta el `git pull`, la corrida sigue usando las etiquetas anteriores: un CSV
etiquetado pero sin commitear, o commiteado pero no subido, no tiene efecto en
producción. Conviene hacer el `pull` fuera de la ventana de las 09:00 y,
después, revisar la corrida siguiente (`summary.log` y
`python -m src.matching.evaluate`).

El `pull` trae también cualquier cambio de código de `main`. Si trae una
migración nueva (`database/NNN_*.sql`), hay que respaldar la base y aplicarla
antes de la corrida siguiente (desde la migración 005, la corrida se detiene
sola si falta una). Si cambia `requirements.txt`, hay que reinstalar en el
entorno de la copia:

```powershell
cd C:\BeautyMatch\prod
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Base local o en la nube

La corrida, el loader, el pipeline y los embeddings escriben en `DATABASE_URL`;
si no está definida, en la base local de Docker. La leen del entorno o, si no,
del archivo `.env` de la carpeta desde donde corren (`src/db_config.py`): en
producción, `C:\BeautyMatch\prod\.env`. Ese archivo no se sube al repositorio
(lleva la contraseña).

Con una base gestionada (Neon):

- `DATABASE_URL` debe ser la conexión **directa** de Neon, la que no tiene
  `-pooler` en el host. El pooler de Neon trabaja por transacción y no guarda
  el candado de escritura de la sesión: la corrida, el loader y el pipeline
  rechazan esa URL antes de conectarse.
- Se exige SSL (`sslmode=require` si la URL no dice otra cosa).
- No se arranca Docker para conectarse; solo para el respaldo, porque el
  `pg_dump` del contenedor (PostgreSQL 17) es el cliente. El proyecto de Neon
  debe ser PostgreSQL 17: un `pg_dump` 17 no respalda un servidor más nuevo.
- Los logs muestran solo `host/base`, nunca la contraseña.

## Respaldar la base

El historial de precios no se puede reconstruir: un día que no quedó guardado
se pierde. Con Neon esto pesa más: su plan gratuito solo guarda 6 horas de
historial, así que estos respaldos son los de verdad.

**Respaldo automático.** Cada corrida que llegó a la base termina con un
respaldo (`src/backup.py`), tomado mientras sigue con el candado de
escritura, así que nadie escribe durante el respaldo:

- se guarda como `beautymatch_daily_<fecha>_<hora>_run<N>.dump` en `~/bm-backups`
  (la variable `BM_BACKUP_DIR` lo cambia);
- **sin los embeddings** (desde el 2026-11-16): el `.dump` lleva todas las
  tablas salvo los datos de `raw_listings` y `fragrances`, que van al lado, sin
  su columna `embedding`, en `beautymatch_daily_<...>_run<N>.tables.zip` (un
  CSV por tabla y un `manifest.json` con sus columnas y filas). Los dos
  archivos forman un respaldo: no se separan. Los embeddings se recuperan del
  caché local o se recalculan (ver "Restaurar un respaldo");
- antes de guardarlo se comprueba que `pg_restore --list` lea el `.dump` y que
  cada CSV tenga tantas filas como su tabla;
- se conservan los **últimos 14** (con su `.tables.zip`). Solo cuentan los
  `beautymatch_daily_*`: los respaldos hechos a mano (por ejemplo
  `beautymatch_<fecha>_pre-<cambio>.dump`) nunca se borran;
- si falla, la corrida no cambia de estado, pero `summary.log` termina en
  `| respaldo falló: <motivo>`;
- una corrida `SKIPPED` (sin red, otra corrida en curso) o con la base caída no
  respalda nada, y el reintento de las 12:00 tampoco;
- **se puede apagar** con `BM_DAILY_BACKUP=off` en el `.env` (o en el entorno);
  `summary.log` dice entonces "respaldo omitido (BM_DAILY_BACKUP=off)" en cada
  corrida. Se usa en un mes con poca transferencia de Neon (2026-11-23: 94 %):
  el respaldo lee ~22 MB al día. Mientras está apagado, los precios siguen a
  salvo con el último respaldo más los archivos de `artifacts/raw`, que una
  corrida carga sola en una base restaurada. Para volver a encenderlo, borrar
  la línea o poner `BM_DAILY_BACKUP=on`.

**A mano.** Antes de aplicar una migración o un cambio de riesgo conviene un
respaldo propio. Se hace con el mismo método que el automático, sobre la base
de `DATABASE_URL` (la de `.env`: en `C:\BeautyMatch\prod`, Neon). La URL no
se escribe en el comando ni aparece en la salida:

```powershell
cd C:\BeautyMatch\prod
.venv\Scripts\python.exe -m src.manual_backup --label pre-migracion-009
```

- `--label` dice para qué es (minúsculas, números y guiones). Quedan
  `beautymatch_<fecha>_<hora>_<label>.dump` y su `.tables.zip` en
  `~/bm-backups`. **No entran en la rotación** de los últimos 14: se borran a mano.
- Toma primero el candado de escritura: si una corrida o una carga está
  escribiendo, no hace nada y dice quién lo tiene (código 3). Así nadie
  escribe entre el `.dump` y el `.tables.zip`.
- Necesita Docker Desktop: el `pg_dump` 17 del contenedor `bm-pg` es el
  cliente (lo enciende si está apagado). Tarda unos 15 s y lee ~25 MB de la
  transferencia de Neon.
- Para comprobarlo, restaurarlo en una base local nueva (abajo). Probado el
  2026-11-21: las 8 tablas principales con las mismas filas que Neon.
- Los `*.dump` están en `.gitignore`: no se suben al repositorio por error.

## Restaurar un respaldo

Siempre en una base **nueva** del contenedor `bm-pg`, nunca encima de una en
uso (el script se niega si la base ya existe). Desde la raíz del proyecto:

```powershell
python -m src.restore_backup "$HOME\bm-backups\beautymatch_daily_20261116_0943_run94.dump" --into beautymatch_restore
```

- Un `.dump` completo (los anteriores al 2026-11-16) se restaura tal cual.
- Uno **sin embeddings** (con su `.tables.zip` al lado) se restaura en pasos:
  las tablas sin índices ni claves, los datos de todas menos `raw_listings` y
  `fragrances`, esas dos desde los CSV, y al final los índices y las claves
  foráneas, que se verifican contra todas las filas.
- Después llena `raw_listings.embedding` desde el **caché local de
  embeddings** (`~/bm-backups/embedding_cache.npz`, el mismo que usa el
  pipeline): son los mismos vectores, byte a byte. Con `--no-cache` quedan
  vacíos.
- Al final muestra cuántas publicaciones (activas e inactivas) siguen sin
  embedding y cuántas fragancias no tienen el suyo. El caché tiene los
  vectores que el pipeline leyó, es decir, los de las publicaciones activas:
  las inactivas (unas 200) se recalculan.

Lo que falte se completa con la base restaurada como destino:

```powershell
$env:DATABASE_URL = "postgresql://postgres:dev@localhost:5432/beautymatch_restore"
python -m src.matching.embeddings                 # recalcula los que el caché no tenía (modelo local)
python -m src.matching.pipeline --dry-run         # debe decir 0 en fusions, splits y swaps
python -m src.matching.pipeline                   # recalcula fragrances.embedding (promedio de sus publicaciones)
Remove-Item Env:DATABASE_URL
```

- **Del caché o recalculados.** Los del caché son idénticos. Los recalculados
  con el mismo modelo pueden diferir en los últimos decimales: por eso el
  `--dry-run` antes de escribir, que debe mostrar los mismos productos.
- `fragrances.embedding` (la búsqueda semántica) no se respalda: el pipeline
  lo vuelve a calcular a partir de las publicaciones. Las fragancias sin
  publicaciones activas quedan sin embedding (no están a la venta, la
  búsqueda no las muestra).

Ensayo del 2026-11-16, sobre una copia: el respaldo nuevo (4,6 MB + 0,7 MB)
restaurado en una base nueva quedó idéntico a la de origen en todas las tablas
y columnas, incluidos los embeddings de las 5.397 publicaciones activas (del
caché). El `--dry-run` dio los mismos 4.075 productos, 0 cambios de id, y el
pipeline recalculó igual los embeddings de las 3.320 fragancias del plan. De
las 215 publicaciones inactivas, 46 quedaron con un embedding recalculado que
difiere en los últimos decimales.
- Para volver a usar la base restaurada como la de la corrida (plan B si Neon
  se suspende): renombrar la base actual, restaurar con `--into beautymatch`
  y quitar `DATABASE_URL` del `.env` de prod (sin ella se usa la local).

Para el frontend, la opción A de [api.md](api.md#opción-a-restaurar-un-respaldo-recomendada-para-el-frontend) sigue sirviendo con un respaldo completo.

## Transferencia de red en Neon

El plan gratuito de Neon trae **5 GB al mes** de transferencia de red: lo que
la base envía hacia afuera. Si se acaba, suspende la base hasta el ciclo
siguiente. Medido el 2026-11-16 con un contador de bytes sobre una copia local:

| Proceso | Antes | Ahora |
|---|---|---|
| Carga de precios (5 tiendas) | 0,6 MB | igual |
| Embeddings nuevos | ~0 | igual |
| Emparejamiento | 46 MB (todos los vectores como texto) | solo el `md5` de cada vector y los vectores nuevos o cambiados, desde el caché local |
| Respaldo `pg_dump` | 92 MB (69 MB eran embeddings) | sin embeddings |
| Reintento de las 12:00 | ~139 MB (emparejaba y respaldaba aunque fallara) | sin respaldo, y sin emparejar si solo agrega precios |
| API, `/offers` con el caché vacío | 7 MB por arranque en frío (10 MB el 2026-11-23, con Beauty Perfumes completo) | 0,73 MB desde el 2026-11-23: la base resume la ventana de cada oferta y solo envía los detalles de las que pasan el chequeo (mismo resultado, comparado sobre una copia) |

**Caché de embeddings** (`src/matching/embedding_cache.py`): guarda cada
vector leído, con el `md5` de su texto. Un vector del caché se usa solo si su
`md5` es el que la base tiene ahora, así que nunca entra uno viejo. Borrar el
archivo es seguro: la corrida siguiente vuelve a leerlos todos (46 MB, una
vez). `python -m src.matching.pipeline --no-embedding-cache` lee todo de la base.
