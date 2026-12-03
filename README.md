# BeautyMatch CL

**Comparador de precios de perfumería en tiendas chilenas.**

Proyecto Capstone — Ingeniería en Informática, Duoc UC.

**Sitio:** https://beautymatch-cl.vercel.app

**Estado:** en producción, con corrida diaria a las 09:00 en las 6 tiendas.

**Equipo**

| Integrante | Rol |
|---|---|
| Matías Hernández | Match IA |
| Lukas Rojas | Datos, base de datos y API |
| Tomás Vallejos | Frontend |

## Descripción

El mismo perfume se publica con nombres, formatos y descripciones distintas en
cada tienda online ("Blue Seduction Man EDT 200 mL", "ANTONIO BANDERAS BLUE
SEDUCTION FOR MEN 200ML EDT (H)"...), lo que impide comparar precios de forma
confiable. BeautyMatch CL extrae los catálogos de perfumería de varias tiendas,
reconoce cuáles publicaciones son el mismo producto (misma fragancia,
concentración, volumen y presentación) y guarda el historial de precios de cada
una, para mostrar dónde conviene comprar.

## Alcance

El proyecto se dedica a la **perfumería**: perfumes, colonias, body mists,
splashes y estuches. Es una categoría con atributos estructurados (marca,
concentración, volumen) que permiten decidir con precisión si dos
publicaciones son el mismo producto.

**Incluido**
- Extracción automatizada de los catálogos de perfumería de 6 tiendas chilenas
  (objetivo). Hoy están las 6: Preunic, Maicao, Salcobrand, Beauty Perfumes, dperfumes y Dreams Parfums
- Normalización y emparejamiento de productos equivalentes entre tiendas
- Historial de precios de cada publicación (implementado)
- Verificación de precios de lista contra el historial de cada publicación y
  entre tiendas (implementada). Solo da resultados cuando hay historial
  suficiente; mientras tanto responde "sin datos suficientes"
- Comparador web con ficha de producto consolidada

**Fuera del alcance**
- Compra o checkout dentro de la plataforma
- Aplicación móvil nativa
- Verificación de autenticidad del producto
- Otras categorías de belleza (maquillaje, skincare)

## Arquitectura

- **Scraping:** Python + Playwright (Beauty Perfumes, dperfumes y Dreams Parfums, sin navegador: leen el JSON de Shopify y de WooCommerce, y el HTML del listado de Jumpseller)
- **Normalización:** embeddings + reglas de negocio (marca, volumen, concentración, género, presentación)
- **Embeddings:** modelo `intfloat/multilingual-e5-base` (se usa en el matching y en la búsqueda por descripción)
- **Base de datos:** PostgreSQL 17 + pgvector
- **API:** FastAPI, en una imagen Docker ([docs/deploy_azure.md](docs/deploy_azure.md))
- **Match IA (módulo `src/sommelier`):** chat con Gemini que recomienda perfumes del catálogo usando la API como herramientas; `docker compose up` levanta la API (8000) y Match IA (8001) ([docs/sommelier.md](docs/sommelier.md))
- **Frontend:** React 18 + Vite + React Router + Recharts ([frontend/README.md](frontend/README.md))

### Dónde corre cada pieza

| Pieza | Dónde |
|---|---|
| Corrida diaria (scrapers, carga, matching) | PC del equipo, Programador de tareas de Windows, 09:00 |
| Base de datos | Neon (PostgreSQL 17 + pgvector) |
| API | Azure Container Apps (`beautymatch-api`, Brazil South) |
| Match IA | Azure Container Apps (`beautymatch-sommelier`) |
| Sitio web | Vercel (https://beautymatch-cl.vercel.app) |

Cómo se opera y qué revisar cada día: [docs/OPERACION.md](docs/OPERACION.md).

## Tiendas

| Tienda | Scraper | Notas |
|---|---|---|
| Preunic | `python -m src.cli` | categoría "Perfumes y Fragancias" |
| Maicao | `python -m src.maicao_cli` | |
| Salcobrand | `python -m src.salcobrand_cli` | |
| Beauty Perfumes | `python -m src.beautyperfumes_cli` | sin testers, decants ni productos que no son perfume |
| dperfumes | `python -m src.dperfumes_cli` | API de WooCommerce; sin testers, recargas, desodorantes ni jabones sueltos. El género lo declara aparte del nombre |
| Dreams Parfums | `python -m src.dreamsparfums_cli` | listado HTML de Jumpseller (sin API), 3 s entre páginas; sin testers, desodorantes ni body lotion sueltos. Solo lista lo que tiene en stock |

Cada scraper deja un JSON en `artifacts/raw/` (ignorado por Git). Los
problemas conocidos de los datos de cada tienda están en
[docs/known_data_issues.md](docs/known_data_issues.md).

## Puesta en marcha

Requisitos: Python 3.11 o superior y Docker Desktop.

```powershell
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Base de datos (Docker)

PostgreSQL 17 con pgvector, en un contenedor llamado `bm-pg`. Solo la primera vez:

```powershell
docker run -d --name bm-pg -e POSTGRES_PASSWORD=dev -p 5432:5432 -v bm-pg-data:/var/lib/postgresql/data pgvector/pgvector:pg17
docker exec bm-pg createdb -U postgres beautymatch
foreach ($f in "001_initial_schema", "002_raw_listing_parsed_attributes", "003_stable_product_ids", "004_scrape_runs", "005_schema_migrations") {
    docker cp "database/$f.sql" "bm-pg:/tmp/$f.sql"
    docker exec bm-pg psql -U postgres -d beautymatch -v ON_ERROR_STOP=1 -f "/tmp/$f.sql"
}
```

La base registra sus migraciones en `schema_migrations` (desde la 005). La
corrida diaria, el loader y el pipeline se detienen con un mensaje si falta
alguna de las de `database/`: hay que respaldar la base y aplicarla con el
mismo comando, solo con el archivo nuevo.

Las veces siguientes basta con `docker start bm-pg`. Los scripts se conectan a
`postgresql://postgres:dev@localhost:5432/beautymatch`; para otra base, define
`DATABASE_URL`. Para restaurar o generar un respaldo (`beautymatch.dump`), ver
[docs/api.md](docs/api.md) y [docs/daily_run.md](docs/daily_run.md).

### Cargar datos y emparejar

```powershell
python -m src.loader.raw_listings        # carga el último JSON completo de cada tienda
python -m src.matching.embeddings        # la primera vez descarga el modelo (~1 GB)
python -m src.matching.pipeline          # crea/actualiza productos; --dry-run muestra el plan sin escribir
```

### Corrida diaria

`python -m src.daily_run` hace todo en un solo comando: scrapea las seis
tiendas, carga los precios, calcula los embeddings nuevos y empareja. Cada
corrida queda registrada en la base y en `artifacts/runs/summary.log`. Cómo
programarla en el Programador de tareas de Windows, qué hacer si falla y cómo
respaldar la base: [docs/daily_run.md](docs/daily_run.md).

### API

```powershell
copy .env.example .env      # completar PGPASSWORD
uvicorn src.api.main:app --env-file .env --reload
```

Documentación interactiva en http://127.0.0.1:8000/docs. Guía para el
frontend (endpoints, CORS, errores): [docs/api.md](docs/api.md).

## Matching

Para cada publicación, los embeddings (modelo `intfloat/multilingual-e5-base`)
buscan candidatas parecidas de la misma marca en las otras tiendas. La
similitud solo ordena: deciden reglas de negocio explícitas, que vetan los
pares con distinto volumen, concentración, género, presentación (set o frasco)
o nombre de fragancia, y aceptan solo los que coinciden en todo. Lo dudoso va a
revisión.

La prioridad es la precisión: unir dos productos distintos es peor que perder
un match. Cada regla se mide contra las etiquetas humanas antes de aplicarse,
y la precisión de los matches automáticos se registra en
[docs/matching_evaluation.md](docs/matching_evaluation.md)
(`python -m src.matching.evaluate`).

### Revisión manual

Los pares dudosos se exportan a `artifacts/review/review_queue_<fecha>.csv`.
Una persona los etiqueta (`same`, `different` o `same_fragrance_unknown_size`)
y los guarda en `data/labeled/`. El pipeline lee esas etiquetas en cada
corrida: un par etiquetado `same` se acepta como match y uno `different` se
veta, aunque las reglas digan otra cosa.

## Tests

```powershell
python -m pytest
```

La suite tiene 961 pruebas (`python -m pytest --collect-only -q`). Los tests
de base de datos usan una base aparte, `beautymatch_test`, en el mismo
servidor (ver [docs/api.md](docs/api.md)); nunca tocan `beautymatch`.

**Precisión del matching**, medida contra etiquetas humanas:

| Tiendas | Resultado | Fuente |
|---|---|---|
| Preunic, Maicao, Salcobrand y Beauty Perfumes | 482/482 matches automáticos correctos | [docs/matching_evaluation.md](docs/matching_evaluation.md) |
| dperfumes | 99,2 % estimado (muestra de 78 pares) | [docs/known_data_issues.md](docs/known_data_issues.md#dperfumes) |
| Dreams Parfums | 76/76 con las 4 tiendas originales; 53/53 con dperfumes | [docs/known_data_issues.md](docs/known_data_issues.md#dreams-parfums) |

## Metodología

Desarrollo bajo Scrum, sprints de 2 semanas.

## Documentación

- [docs/OPERACION.md](docs/OPERACION.md): operar el sistema (qué corre solo, chequeo diario, qué hacer si algo falla)
- [docs/daily_run.md](docs/daily_run.md): corrida diaria, respaldos y migraciones
- [docs/api.md](docs/api.md): endpoints de la API, CORS y errores
- [docs/deploy_azure.md](docs/deploy_azure.md): despliegue de la API y Match IA en Azure Container Apps
- [docs/sommelier.md](docs/sommelier.md): Match IA (agente con Gemini)
- [docs/matching_evaluation.md](docs/matching_evaluation.md): evaluación de la precisión del matching
- [docs/known_data_issues.md](docs/known_data_issues.md): problemas conocidos en los datos de cada tienda
- [docs/scraping/maicao-poc.md](docs/scraping/maicao-poc.md): prueba de concepto del scraper de Maicao
- [docs/store_policies/README.md](docs/store_policies/README.md): políticas de las tiendas (términos y robots.txt), con copias de los de Beauty Perfumes ([términos](docs/store_policies/beautyperfumes_terminos_2026-11-02.txt), [robots.txt](docs/store_policies/beautyperfumes_robots_2026-11-02.txt))

## Evidencias del curso

- **Fase 1/Evidencias Individuales:** autoevaluación de competencias (1.1), diario de reflexión (1.2) y autoevaluación (1.3) de cada integrante
- **Fase 1/Evidencias Grupales:** presentación de la idea de proyecto, formativa 1.4 y guía 1.5 (definición del proyecto)
- **Fase 2/Evidencias Individuales:** diario de reflexión 2.1 de cada integrante
- **Fase 2/Evidencias Grupales:** guías 2.4 (desarrollo del proyecto) y 2.6 (informe final)
- **Fase 2/Evidencias Proyecto:** presentación del proyecto (PDF) y tres carpetas:
  - *Evidencias de documentación:* índice y captura de la evaluación del emparejamiento (393 de 393)
  - *Evidencias de sistema/Aplicación:* capturas de la corrida diaria, la API y el sitio
  - *Evidencias de sistema/Base de datos:* DER con las tablas reales, captura de etiquetas y migraciones, e índice
- **Fase 3/Evidencias Individuales:** diario de reflexión 3.1 de cada integrante
- **Fase 3/Evidencias Grupales:** tercera evaluación (PDF) y presentación final del proyecto
- **Fase 3/Evidencias Proyecto:** capturas del sitio publicado (ficha con historial de precios, búsqueda por descripción y vista móvil)
