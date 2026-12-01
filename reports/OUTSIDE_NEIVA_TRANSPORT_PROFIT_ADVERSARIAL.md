# Nota adversarial — fuera de Neiva / transporte y utilidad

**Fecha:** 2026-11-27
**Rama:** `research/outside-neiva-transport-profit`
**Objetos:** `scripts/analysis/run_outside_neiva_transport_profit.py`, `reports/OUTSIDE_NEIVA_TRANSPORT_PROFIT.md`, `reports/OUTSIDE_NEIVA_TRANSPORT_PROFIT.json`
**Cómo se corrió:** `HERDR_ENV` unset → Herdr omitido. T3 Code local (`claudeAgent` / `claude-opus-5-5`, effort=high).
**Thread:** `mcp:4b241665-0624-4a1e-980b-2796ef6950bd` — [abrir en T3](https://app.t3.codes/threads/a8b8958b-a35d-4d57-9042-2ff9914c870b/mcp%3A4b241665-0624-4a1e-980b-2796ef6950bd)
**Memo largo del agente T3:** `reports/OUTSIDE_NEIVA_TRANSPORT_PROFIT_ADVERSARIAL_REVIEW.md` (réplica MSSQL read-only del agente).
**Esta nota:** síntesis adversarial (grill-me) + verificación independiente de riesgos top contra script/reporte. Sin commit.

---

## Veredicto

**No decision-ready.** La cifra de **$1.960.961.942** de “transporte total atribuido” mezcla (a) flete facturado real (~$582 M) con (b) un proxy de markup truncado solo al alza (~$1.379 M). El patrón “Felipe = poco flete explícito / mucho implícito” **no se sostiene** como evidencia de flete embebido hasta pasar placebo Neiva, neto de desviaciones, y muestreo de despacho.

Única cifra defendible hoy: **flete explícito facturado fuera de Neiva ≈ $581,6 M de ingreso, con costo de transportadora desconocido.**

---

## Top challenges que sobreviven escrutinio

### 1. FATAL — Implícito = cola positiva truncada (confirmado en código)

En `run_outside_neiva_transport_profit.py` (aprox. L292–294):

```text
if excess_unit > 0:
    implied = excess_unit * qty
```

Solo se atribuye exceso **positivo** vs default. Cualquier dispersión alrededor de la tarifa genera E[max(0,X)] > 0 aunque el neto sea ≤ 0. Los caveats del MD admiten markup/negociación, pero **no publican** el exceso negativo ni el neto.

**Réplica T3 (MSSQL, misma base que el reporte, Δ implícito ≈ $121):**
exceso +$1.379 M · descartado −$3.652 M · **neto −$2.273 M**. En promedio, fuera de Neiva se vende **por debajo** del default actual. Llamar transporte a la cola superior es una elección de método, no un hallazgo.

**Verificación local:** estructura del truncamiento confirmada en el script; aritmética del reporte cuadra (`product_utilidad_ex_implied + implied + freight_utilidad ≈ utilidad`). El fallo no es doble conteo aritmético — es **mis-atribución**.

### 2. FATAL — Placebo Neiva / confusión markup vs flete (evidencia T3; lógica verificada)

Si “sobre default = flete”, clientes `ciudad LIKE '%NEIVA%'` deberían mostrar ≈0. Réplica T3 con el **mismo método**:

| Zona | Exceso positivo / ventas producto |
|---|---:|
| FUERA | 1,60% |
| NEIVA | 1,32% |

Máximo diferencial geográfico plausible tras controlar fuente de precio ≈ **$230 M**, no $1.379 M. En vendedores que **no** son 035/095/116/163 el Δ dentro/fuera ≈ 0 → el diferencial vive en el **estilo de precio** de esos cuatro, no en la distancia.

**Confirmado en artefactos sin DB:** Huila = 58% de ventas “fuera”; geografía = `ciudad` del maestro (SQL + caveats), no bodega ni entrega; el MD ya avisa que el exceso incluye markup no-flete.

### 3. HIGH — Default = tarifa/lista **actual**, no histórica (confirmado)

`load_price_refs()` lee `AdmPrecios` / `AdmArticulos` sin as-of date. Caveats del MD lo admiten. Réplica T3: match ±0,5% con tarifa actual 11,8% (2025) vs 45,3% (2026) → la serie anual del reporte ($935 M → $1.026 M) **no es comparable** como tendencia de transporte; mezcla drift de catálogo.

### 4. HIGH — Felipe (116): lectura del reporte no sobrevive placebo (parcialmente verificable sin DB)

Del JSON/MD original:

| Vendedor | Flete explícito / ventas | Líneas con implícito |
|---|---:|---:|
| 035 Óscar | 1,29% | 9.185 |
| 095 Daniel | 1,10% | 5.716 |
| **116 Felipe** | **0,19%** | **12.502** |
| 163 Betsy | 1,18% | 3.625 |

Felipe sí factura mucho menos flete explícito. T3: placebo Neiva 2,15% vs 2,59% fuera (Δ ≈ $46 M, no $243 M); ~76% de su “fuera” en Palermo/Campoalegre/Rivera/Santa María/Hobo con $0 flete explícito; ~18% del implícito en un cliente Pereira; 14% del exceso en líneas >30% sobre default (sospecha UoM/SKU).

**Alternativa más parsimoniosa:** clientes cercanos / recoge / entrega sin cobro + negociación entre tarifas, no “flete embebido masivo”.

### 5. HIGH — Utilidad de flete ≈ ingreso bruto; margen total inflado

JSON: `freight_utilidad / freight_ventas ≈ 0,9996`. T3: `0080500001` costo ≈ $7.574 sobre ~$565 M ventas. “Utilidad producto ex-implícito” asume margen 0 del transporte al restar el proxy. Sin gasto real de transportadora no hay “utilidad de transporte”.

---

## Otros hallazgos (MEDIUM / despejados)

| Hallazgo | Estado |
|---|---|
| Definición `NOT LIKE '%NEIVA%'` | Conservar con caveats; T3: 0 ciudades nulas; Huila cercano diluye “fuera” como proxy de flete. |
| Detección flete `008050`/`011001` + nombre | Bien acotada; `0130010001` impacto menor; familia 013001 no se usa por prefijo (correcto). |
| Exclusiones documento canónicas | Aplicadas (`XY, AS, TS, YX, ISC`). |
| Own-company / manager filters | Script **no** aplica `EXCLUDED_CUSTOMERS` ni `EXCLUDED_PRODUCT_KEYWORDS` de `manager_report/helpers.py` (cemento gris, bolsas, corte). T3: no vio propios fuera de Neiva; cemento/corte no cuantificados. |
| Devoluciones | Solo revierten implícito si el unitario de la NC también > default (asimétrico, coherente con F1). |
| Duplicados `AdmPrecios` | Dict overwrite no determinista; T3: efecto ~$121, inmaterial. |
| `PreciosIncremento` | No usado por el script; quote tool documenta que no se aplica; semántica POS no validada aquí. |
| Flete explícito también en Neiva | T3 ≈ $47 M a clientes Neiva — debilita “flete = fuera”. |

---

## Verificación local (esta pasada)

Hechas **sin** re-ejecutar el script contra MSSQL en esta sesión:

1. Truncamiento `excess_unit > 0` — leído en script.
2. Defaults actuales sin fecha — leído en `load_price_refs` + caveats MD.
3. SQL: exclusiones documento + filtro ciudad; **sin** filtros own-company / non-sellable.
4. Identidad aritmética utilidad vs product_ex + implied + freight_util — verificada en JSON.
5. Ratios Felipe vs peers y share Huila 58% — verificados en JSON.
6. Manager helpers: exclusiones de producto/cliente existen y el research no las usa.

**No re-corrí** el placebo Neiva ni el neto −$2,27 B aquí; esas cifras vienen de la réplica T3 (memo `*_ADVERSARIAL_REVIEW.md`). Son el ataque empírico más fuerte y son **falsables** re-ejecutando las mismas queries.

---

## Mínimo antes de actuar

1. Publicar en el reporte: exceso +, exceso −, neto, y placebo Neiva **por vendedor**.
2. Estimador pareado: mismo SKU × tarifa × mes, mediana unitario FUERA vs NEIVA.
3. Baseline point-in-time (`HistoriaAdmArticulos` u otra fuente as-of) o restringir a meses post-última actualización de tarifa.
4. Costo real de transportadoras desde contabilidad.
5. Felipe: muestrear ~20 facturas Palermo/Campoalegre/Rivera (`InvHistoricoEntregas` + operativo); recalcular sin Pereira; auditar líneas >30% sobre default.

Hasta (1)+(2)+(4): **no usar $1,96 B ni el “implícito” de Felipe para decisiones comerciales o de compensación.**
