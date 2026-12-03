# Evidencias de sistema: base de datos

- `DER BeautyMatch (tablas reales).png`: modelo entidad-relación hecho desde las migraciones de [database/](../../../../database/) (PostgreSQL 17 con pgvector, en Neon).
- `2026-10-08 Etiquetas humanas y migraciones SQL.png`: pares revisados a mano (`data/labeled`) y migraciones versionadas.

## Cómo está armado el modelo

- Una tienda (`stores`) tiene muchas publicaciones (`raw_listings`); varias publicaciones de distintas tiendas apuntan al mismo producto (`products`), y cada producto es una presentación (concentración, volumen y presentación) de una fragancia (`fragrances`).
- `price_history` guarda un precio por publicación y día de Chile (lo controla la carga), y la vista `current_prices` entrega el precio vigente de cada publicación.
- Integridad: claves foráneas, CHECK (precio mayor o igual a 0, volumen mayor que 0), UNIQUE (tienda, URL) para cargar sin duplicar y una identidad única por producto.
- Búsqueda por significado con pgvector: embeddings de 768 dimensiones con índices HNSW.
- `scrape_runs` y `scrape_run_stores` registran cada corrida diaria; `retired_products` guarda los productos fusionados o sin publicaciones.
- Las migraciones están numeradas y quedan registradas en `schema_migrations`; la base se respalda con pg_dump y el respaldo se probó restaurándolo en otra base.
