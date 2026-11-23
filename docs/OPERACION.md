# Operar BeautyMatch

Guía corta para el equipo: qué corre solo, qué revisar cada día y qué hacer
cuando algo falla. El detalle está en los documentos enlazados.

> **Respaldo diario apagado desde el 23-11 por el límite de transferencia de Neon;
> volver a encenderlo (quitar `BM_DAILY_BACKUP=off`) cuando se reinicie el ciclo.**
> La línea está en `C:\BeautyMatch\prod\.env`, con un comentario. La fecha de
> reinicio se ve en la consola de Neon (Billing). Mientras tanto, el último
> respaldo es el de la corrida 106 (`~\bm-backups`, 23-11).

## 1. Qué corre solo y dónde

| Pieza | Dónde | Cómo se mantiene |
|---|---|---|
| Corrida diaria (scrapers, carga, matching, respaldo) | PC del dueño, carpeta `C:\BeautyMatch\prod` | Programador de tareas de Windows: **09:00** `BeautyMatch - corrida diaria` (dura ~45 min) y **12:00** `BeautyMatch - reintento 429` (solo si Beauty Perfumes respondió 429). El PC tiene que estar **encendido o suspendido, con la sesión iniciada** (puede estar bloqueado) y con internet. Si estaba apagado, la tarea corre apenas se enciende. |
| Base de datos | Neon (PostgreSQL 17, plan gratis) | Se suspende sola sin uso y despierta con la primera consulta. |
| API | Azure Container Apps `beautymatch-api` (Brazil South) | Escala a 0 réplicas: tras unos minutos sin uso se apaga. |
| Match IA (el "sommelier" en el código) | Azure Container Apps `beautymatch-sommelier` | Igual que la API. Usa Gemini (plan gratis). |
| Sitio web | Vercel, proyecto `beautymatch-cl` (https://beautymatch-cl.vercel.app) | Se publica solo con cada push a `main` en GitHub. |

`C:\BeautyMatch\prod` **nunca se edita**: solo se actualiza con
`git -C C:\BeautyMatch\prod pull --ff-only` después de subir a `main` un
cambio aprobado y con la suite en verde, fuera de la ventana de 09:00 a 10:00
y de las 12:00 ([por qué](daily_run.md#etiquetas-en-la-copia-de-producción)).

## 2. Chequeo diario (2 minutos)

1. Abrir `C:\BeautyMatch\prod\artifacts\runs\summary.log` y leer las últimas
   líneas (una por corrida). Desde una terminal:

   ```powershell
   Get-Content C:\BeautyMatch\prod\artifacts\runs\summary.log -Tail 3
   ```
2. Abrir https://beautymatch-cl.vercel.app y una ficha. La primera carga
   puede tardar ~20 s mientras despierta la API.

**Normal (no hacer nada):**
- Mientras el respaldo esté apagado (ver la nota del inicio), cada línea termina en
  `respaldo omitido (BM_DAILY_BACKUP=off)`.
- `PARTIAL` porque Beauty Perfumes respondió `[rate_limited]` (429). A las
  12:00 se reintenta una vez; si vuelve a fallar, ese día queda sin sus precios.
- Dreams Parfums `partial [all_pages]` con 1 o 2 productos menos que el total de la tienda.
- `embeddings +N` con N bajo y `errores 1` cuando el único error es el 429.

**Raro (revisar):** `FAILED` o `SKIPPED`; una tienda `failed` 2 días
seguidos; una línea que termina en `respaldo falló` o en
`product_id intercambiados N: revisar`; ninguna línea nueva hoy. Qué
significa cada estado: [daily_run.md, "Revisar cómo salió"](daily_run.md#revisar-cómo-salió).

## 3. Qué hacer si...

**Una tienda falla varios días.** Abrir el log del día
(`artifacts\runs\run_<fecha>.log`) y buscar el nombre de la tienda. Comparar
con [known_data_issues.md](known_data_issues.md) y [scraping/](scraping/).
Probar solo esa tienda (sí contacta la tienda):

```powershell
cd C:\BeautyMatch\prod
.venv\Scripts\python.exe -m src.daily_run --stores dreamsparfums
```

Si hay que cambiar el scraper, se hace en una rama, nunca en `prod`. Los
precios anteriores se mantienen: nada se desactiva por una tienda caída
([límites de desactivación](daily_run.md#límite-de-desactivación-todas-las-tiendas)).

**La corrida no se ejecutó.** Programador de tareas → la tarea → "Resultado
de la última ejecución" (`0x3` = otra corrida o proceso en curso, o sin red).
Para correrla ahora (dura ~45 min y toma el candado de la base):

```powershell
Start-ScheduledTask -TaskName "BeautyMatch - corrida diaria"
```

Quién tiene el candado: `.venv\Scripts\python.exe -m src.daily_run --status`
(desde `C:\BeautyMatch\prod`).

**La API o Match IA no responde.** Primero esperar: tras unos minutos sin uso
están apagadas y la primera petición tarda **~20-40 s** (normal). Probar:

```powershell
Invoke-RestMethod https://beautymatch-api.happyrock-538a1151.brazilsouth.azurecontainerapps.io/healthz
Invoke-RestMethod https://beautymatch-sommelier.happyrock-538a1151.brazilsouth.azurecontainerapps.io/healthz
```

Si sigue fallando: portal de Azure → la Container App → **Revisiones y
réplicas** (¿la revisión activa está *Running*?) y **Secuencia de registro**
(*Log stream*). La secuencia de registro funciona sin Log Analytics, pero solo
muestra algo si hay una réplica corriendo: si la revisión no arranca, sale
vacía. Una revisión en "Error de activación" sin réplicas ni registros suele
ser un sondeo o un puerto mal puesto
([deploy_azure.md](deploy_azure.md#sondeos-en-el-puerto-80-problema-del-2026-11-20)).
Para reiniciar: **Revisiones y réplicas** → la revisión activa → **Reiniciar**.

**Vercel no publica.** En vercel.com → proyecto `beautymatch-cl` →
**Deployments**: abrir el último y leer el error de build. Reproducirlo en
local con `npm run build` dentro de `frontend/`. Configuración del proyecto:
[frontend/README.md, "Vercel"](../frontend/README.md#vercel-proyecto-beautymatch-cl).
Si la página carga pero sin datos, falta el dominio en `API_CORS_ORIGINS` de la API.

**Neon llega al límite.** Primero lo más barato: apagar el respaldo diario con
`BM_DAILY_BACKUP=off` en `C:\BeautyMatch\prod\.env` (~22 MB al día menos;
[detalle](daily_run.md#respaldar-la-base)). El plan gratis trae 5 GB de transferencia al mes y
100 horas de cómputo. Mirar el uso en console.neon.tech → el proyecto →
**Usage**. Si se agota, Neon suspende la base hasta el ciclo siguiente: la
API responde `503` y la corrida no carga, pero los scrapers guardan sus
archivos y la primera corrida con la base de vuelta los carga sola.
Qué gasta transferencia: [daily_run.md](daily_run.md#transferencia-de-red-en-neon).

**La key de Gemini deja de funcionar.** Match IA responde "no está
disponible" y `/healthz` igual dice `ok`. Crear una key nueva en
https://aistudio.google.com/apikey, y en el portal: `beautymatch-sommelier` →
**Configuración → Secretos** → `gemini-api-key` → pegarla → **Guardar**, y
después **Reiniciar** la revisión activa. Cambiarla también en el `.env` local
si se usa para desarrollo. Si el problema es la cuota diaria (429), se
recupera sola al día siguiente ([sommelier.md](sommelier.md#ponerlo-a-andar)).

## 4. Publicar cambios

Siempre: rama → suite completa en verde → merge a `main` → push desde GitHub Desktop.

- **Frontend:** el push a `main` publica en Vercel en 1-2 minutos. Nada más.
- **API o Match IA:** el push no las actualiza; hay que subir una imagen
  nueva. Paso a paso en [deploy_azure.md, "Procedimiento actual"](deploy_azure.md#procedimiento-actual-portal--token-del-registro).
  En resumen:
  1. Construir la imagen desde `main` limpio, con el commit corto como etiqueta
     (nunca `latest`): `Dockerfile` para la API, `Dockerfile.sommelier` para Match IA.
  2. En el portal, registro `bmapiregistry` → **Tokens**: crear un token
     temporal con el mapa `push-beautymatch-api` (cubre los repositorios
     `beautymatch-api` y `beautymatch-sommelier`).
  3. `docker login bmapiregistry.azurecr.io -u <token>` en tu propia terminal y `docker push`.
  4. Container App → **Contenedores → Editar e implementar** → nueva etiqueta → **Crear**.
     Revisar que el puerto de destino y los **tres sondeos** (inicio,
     preparación, ejecución) sean **8000** en la API y **8001** en Match IA.
  5. Verificar `/healthz` y una consulta real.
  6. **Borrar o deshabilitar el token.**
- **Migraciones de base** (`database/NNN_*.sql`): respaldo primero, `--status`
  en `free` y aplicar en orden ([daily_run.md](daily_run.md#migraciones-pendientes)).
  El respaldo usa el mismo método que el automático y respalda Neon
  ([detalle](daily_run.md#respaldar-la-base)):

  ```powershell
  cd C:\BeautyMatch\prod
  .venv\Scripts\python.exe -m src.manual_backup --label pre-migracion-009
  ```

## 5. Límites y costos

| Servicio | Plan | Qué vigilar |
|---|---|---|
| Azure for Students | Crédito anual, sin tarjeta | Si se acaba el crédito o vence la suscripción, **todo lo de Azure se apaga**. Revisar saldo en el portal (*Cost Management*) una vez al mes. |
| Container Apps | Cupo gratis mensual | Con escala a 0 alcanza de sobra. Una réplica siempre encendida no cabe: solo el día de la presentación ([cómo](deploy_azure.md#la-réplica-del-día-de-la-presentación-desde-el-portal)). |
| Registro `bmapiregistry` (Standard) | Gratis **12 meses** desde su creación (30-10-2026) | Después cuesta ~US$20 al mes del crédito. Antes de oct-2027: decidir si se mantiene. |
| Neon | Gratis: 5 GB/mes de transferencia, 100 h de cómputo, 0,5 GB de almacenamiento (verificar en la consola de Neon; los límites pueden cambiar) | Uso en la consola de Neon. La base pesa ~133 MB (nov-2026). Solo guarda 6 h de historial: los respaldos reales son los de `~\bm-backups` (los últimos 14 de las corridas, más los manuales). |
| Vercel | Hobby (gratis, no comercial) | Nada en el uso normal. |
| Gemini | Gratis (Google AI Studio) | Límite diario por modelo: si se agota, Match IA usa el siguiente de la lista. |

## 6. Dónde están las credenciales

Nunca se escriben en el repositorio, en un chat ni en un documento.

| Credencial | Dónde vive |
|---|---|
| Base de producción (URL directa de Neon) | `C:\BeautyMatch\prod\.env` (`DATABASE_URL`) |
| Base de la API (URL pooler de Neon) | Azure → `beautymatch-api` → Secretos → `database-url` |
| Key de Gemini | Azure → `beautymatch-sommelier` → Secretos → `gemini-api-key`; copia de desarrollo en el `.env` de la raíz del repositorio |
| Base local de desarrollo | `.env` de la raíz (`PG*`) |
| Subir imágenes al registro | Tokens temporales de `bmapiregistry`, creados y borrados en cada despliegue |
| URLs públicas del sitio | Vercel → Settings → Environment Variables (`VITE_API_URL`, `VITE_SOMMELIER_URL`): son URLs, no secretos |
| Cuentas (Azure, Neon, Vercel, Google AI Studio, GitHub) | Las tiene el dueño del proyecto |
