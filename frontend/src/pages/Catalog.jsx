import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api.js";
import { SORTS, storeCount } from "../format.js";
import { useApi } from "../useApi.js";
import { apiFilters, useDebounced, useFilters } from "../useFilters.js";
import Filters from "../components/Filters.jsx";
import Pagination from "../components/Pagination.jsx";
import ProductCard from "../components/ProductCard.jsx";
import { Empty, ErrorMessage, Loading } from "../components/Status.jsx";

const LIMIT = 24;
// Ancho en el que los filtros dejan de ser una columna y pasan a un panel que sube desde abajo (styles.css)
const SHEET_QUERY = "(max-width: 1000px)";

function useMedia(query) {
  const [matches, setMatches] = useState(() => typeof window !== "undefined" && window.matchMedia(query).matches);
  useEffect(() => {
    const media = window.matchMedia(query);
    const update = () => setMatches(media.matches);
    update();
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, [query]);
  return matches;
}

export default function Catalog() {
  const { lists, values, toggle, change, clear, setOffset, params } = useFilters();
  const [query, setQuery] = useState(values.q);
  const [retry, setRetry] = useState(0);
  const [showFilters, setShowFilters] = useState(false);
  const sheet = useMedia(SHEET_QUERY);            // celular y tablet: los filtros en un panel inferior
  const sheetOpen = sheet && showFilters;
  const toggleRef = useRef(null);
  const closeRef = useRef(null);
  useEffect(() => setQuery(values.q), [values.q]);

  // Panel abierto: el foco entra al panel, Esc lo cierra, la página de atrás no se desplaza.
  // Al cerrar, el foco vuelve al botón "Filtros".
  const wasOpen = useRef(false);
  useEffect(() => {
    if (sheetOpen) {
      closeRef.current?.focus({ preventScroll: true });
      const onKey = (e) => { if (e.key === "Escape") setShowFilters(false); };
      document.addEventListener("keydown", onKey);
      document.documentElement.classList.add("sheet-lock");
      wasOpen.current = true;
      return () => {
        document.removeEventListener("keydown", onKey);
        document.documentElement.classList.remove("sheet-lock");
      };
    }
    if (wasOpen.current) { wasOpen.current = false; toggleRef.current?.focus({ preventScroll: true }); }
  }, [sheetOpen]);
  // Pasar a escritorio con el panel abierto: se cierra (la columna siempre está a la vista)
  useEffect(() => { if (!sheet) setShowFilters(false); }, [sheet]);

  const offset = Number(values.offset) || 0;
  // "Más relevantes" por defecto, con o sin búsqueda (la API, sin sort, ordenaría por nombre).
  const sort = values.sort || "relevance";
  const request = useDebounced(params.toString(), 350);

  const brands = useApi((opts) => api.brands(opts), []);
  const products = useApi(
    (opts) => api.products({ ...apiFilters(lists, values), q: values.q, sort, limit: LIMIT, offset }, opts),
    [request, retry]
  );
  // Cada respuesta nueva arma la grilla de cero: si React reusara las tarjetas de productos que están en las dos
  // listas, las movería de lugar ~1 s después del clic (un salto de layout); las tarjetas nuevas no cuentan como salto.
  const gridVersion = useRef(0);
  const gridKey = useMemo(() => (gridVersion.current += 1), [products.data]);
  const activeFilters = [...params.keys()].filter((k) => !["q", "sort", "offset"].includes(k)).length;
  // El total solo se muestra si es de los filtros actuales: entre que termina la espera (350 ms) y parte la
  // consulta hay un render con los datos anteriores y loading en false; settled dice de qué filtros es el total.
  const [settled, setSettled] = useState(null);
  useEffect(() => { if (!products.loading) setSettled(request); }, [products.loading, request]);
  const pending = products.loading || settled !== request || request !== params.toString();
  const total = products.data?.total;
  const resultsLabel = pending || total == null ? "Ver resultados"
    : total === 0 ? "Sin resultados" : `Ver ${total.toLocaleString("es-CL")} ${total === 1 ? "resultado" : "resultados"}`;

  return (
    <>
      <header className="page-head page-head-search">
        <div>
          <h1>Catálogo</h1>
          <p className="page-lead">Precios de {storeCount} tiendas chilenas, leídos cada mañana.</p>
        </div>
        <form className="search" role="search" onSubmit={(e) => { e.preventDefault(); change("q", query.trim()); }}>
          <label htmlFor="q" className="sr-only">Buscar perfume o marca</label>
          <input id="q" type="search" value={query} maxLength={100} autoComplete="off"
                 placeholder="Busca un perfume o una marca"
                 onChange={(e) => setQuery(e.target.value)} />
          <button type="submit" aria-label="Buscar">
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m15.5 15.5 5 5" /></svg>
          </button>
        </form>
      </header>

      <div className="catalog">
        {/* Celular y tablet: fondo y panel inferior. Escritorio: la columna de siempre (sin cabecera ni pie) */}
        <div className={`sheet-backdrop${sheetOpen ? " open" : ""}`} aria-hidden="true" onClick={() => setShowFilters(false)} />
        <aside className={`sidebar${sheetOpen ? " open" : ""}`} id="filtros"
               {...(sheet ? { role: "dialog", "aria-modal": "true", "aria-labelledby": "filtros-titulo" } : {})}>
          <div className="sheet-head">
            <h2 id="filtros-titulo">Filtros</h2>
            <button type="button" ref={closeRef} className="sheet-close" onClick={() => setShowFilters(false)}
                    aria-label="Cerrar filtros">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg>
            </button>
          </div>
          <div className="sheet-body">
            <Filters values={values} lists={lists} brands={brands.data?.items}
                     onToggle={toggle} onChange={change} onClear={clear} />
          </div>
          <div className="sheet-foot">
            <button type="button" className="btn-quiet" onClick={clear} disabled={!activeFilters}>Limpiar filtros</button>
            <button type="button" className="btn sheet-show" onClick={() => setShowFilters(false)}>
              {resultsLabel}
            </button>
          </div>
        </aside>

        <section className="results" aria-live="polite">
          <div className="results-bar">
            <p>
              {products.data ? <span className="results-count"><strong>{products.data.total.toLocaleString("es-CL")}</strong> productos</span> : " "}
              {values.q && <> para «{values.q}»</>}
            </p>
            <div className="results-tools">
              <button type="button" className="btn-quiet filters-toggle" aria-controls="filtros"
                      aria-expanded={sheetOpen} ref={toggleRef} onClick={() => setShowFilters((s) => !s)}>
                Filtros{activeFilters ? ` (${activeFilters})` : ""}
              </button>
              <label>
                <span className="sr-only">Ordenar por</span>
                <select value={sort} onChange={(e) => change("sort", e.target.value === "relevance" ? "" : e.target.value)}>
                  {Object.entries(SORTS).map(([k, label]) => (
                    <option key={k} value={k}>{label}</option>
                  ))}
                </select>
              </label>
            </div>
          </div>

          {products.error && <ErrorMessage error={products.error} onRetry={() => setRetry((n) => n + 1)} />}
          {products.loading && !products.data && <Loading />}
          {products.data && products.data.items.length === 0 && (
            <Empty>
              <p>No hay perfumes a la venta que cumplan todo esto.</p>
              <button type="button" className="btn-quiet" onClick={clear}>Quitar filtros</button>
            </Empty>
          )}
          {products.data && (
            <div key={gridKey} className={`grid${products.loading ? " is-loading" : ""}`}>
              {products.data.items.map((p) => <ProductCard key={p.product_id} product={p} />)}
            </div>
          )}
          {products.data && (
            <Pagination total={products.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          )}
        </section>
      </div>
    </>
  );
}
