# Fuera de Neiva — utilidad y transporte (metodología v2.1)

**Generado:** 2026-11-28T17:34:28.512001+00:00
**Periodo:** 2025, 2026 (2026 = YTD; no comparar implícito YoY como tendencia de flete)
**Exclusiones documento:** `XY, AS, TS, YX, ISC`
**Metodología:** `v2.1`

## Cambios de metodología (v2 → v2.1)

- **Exceso bruto + y neto:** se publican `excess_positive`, `excess_negative` y `excess_net` (ya no se llama “transporte” solo a la cola positiva truncada).
- **Placebo Neiva:** mismo proxy de precio en clientes `ciudad LIKE '%NEIVA%'`; lo geo-atribuible es `outside_rate − neiva_rate` × ventas producto fuera.
- **Defaults:** `AdmPrecios` sigue siendo tarifa **actual** (sin as-of). Fallback `ArticulosVenta` usa `HistoriaAdmArticulos` cuando la Fecha parsea. **No** se afirman tendencias YoY de transporte implícito.
- **Pareado SKU×tarifa×mes:** mediana unitaria FUERA vs NEIVA (independiente del catálogo).
- **Flete explícito** se reporta aparte; utilidad ≈ ventas es esperable si `ValorCosto≈0` (no es margen económico real — falta costo de transportadora).
- Vendedores 035/095/116/163 se reevalúan con métricas corregidas; no se afirma flete embebido masivo sin Δ placebo.
- **v2.1:** deep-dive Felipe (corredor cercano, sin Pereira, buckets >30%); sensibilidad filtros manager-report; placebo de vendedores no-externos; margen producto sin flete explícito; `PreciosIncremento` declarado.

## Definición geográfica

Fuera de Neiva = `UPPER(ciudad)` **no** contiene `NEIVA` (maestro del cliente en `banco_datos`, no bodega ni dirección de entrega). Huila cercano (Palermo, Rivera, etc.) cuenta como fuera y diluye el proxy de distancia.

## Metodología — métricas

1. **Flete explícito:** SKU prefijo `008050` / `011001`, o nombre con `TRANSPORTE` / `FLETE`.
2. **Dispersión vs default (no = flete):** unitario = `TotalSinIva/Cantidad`; default = `AdmPrecios` actual de la tarifa del tercero (`Cantidad=0`, excl. `006 AL COSTO`), else `ArticulosVenta` as-of/current. `excess_positive` = Σ (unit−default)×qty **cuando unit>default** (qty negativo revierte); `excess_negative` = lo mismo cuando unit<default; `excess_net` = suma firmada.
3. **Placebo-ajustado:** diferencial de tasas FUERA−NEIVA × ventas producto fuera. Techo de señal geográfica de precio, no ingreso de flete.
4. **Pareado:** celdas (SKU, TarifasID|0, año, mes) con ≥2 observaciones en ambas zonas.

Cobertura default (fuera): tarifa actual 84.24% · ArticulosVenta as-of 15.49% · ArticulosVenta actual 0.27% · sin precio 0.0%.

## Cifra defendible hoy

**Flete explícito facturado fuera de Neiva = $583.365.290 de ingreso**, con costo de transportadora desconocido. Utilidad contable del SKU de flete $583.158.122 (margen 99.96%) ≈ ventas porque `ValorCosto`≈0 en `banco_datos` — **no** es utilidad económica de transporte.

También se facturó flete explícito a clientes Neiva: $81.141.120 (debilitando “flete = solo fuera”).

## Hallazgos — fuera de Neiva (corregido)

| Métrica | Valor |
|---|---:|
| Líneas | 263.815 |
| Ventas (sin IVA) | $86.854.184.263 |
| Utilidad (producto+flete, sin costo transportadora) | $11.494.344.497 |
| Margen bruto contable | 13.23% |
| Ventas producto | $86.270.818.973 |
| Flete explícito (ventas) | $583.365.290 |
| Flete explícito (utilidad contable) | $583.158.122 |
| Exceso **positivo** vs default (cola +) | $1.296.060.979 (1.5% prod.) |
| Exceso **negativo** vs default | -$3.400.145.468 |
| Exceso **neto** vs default | -$2.104.084.489 (-2.44% prod.) |
| Placebo-ajustado (positivo, FUERA−NEIVA) | $417.675.622 (Δ 0.4841 pp) |
| Placebo-ajustado (neto) | $616.665.857 (Δ 0.7148 pp) |
| Pareado mediana SKU×tarifa×mes × qty fuera | -$43.675.235 (27705 celdas) |

### Placebo Neiva (mismo método)

| Zona | Ventas producto | Exceso + | Tasa + | Exceso neto | Tasa neta |
|---|---:|---:|---:|---:|---:|
| FUERA | $86.270.818.973 | $1.296.060.979 | 1.5023% | -$2.104.084.489 | -2.4389% |
| NEIVA | $82.048.169.573 | $835.391.521 | 1.0182% | -$2.587.579.304 | -3.1537% |

Diferencial de tasa positiva FUERA−NEIVA: **$417.675.622** (no $1.296.060.979 de cola truncada). El neto fuera es -$2.104.084.489: en promedio se vende **por debajo** del default actual. El estimador pareado SKU×tarifa×mes es **-$43.675.235** (mediana fuera < mediana Neiva en agregado) — no sostiene recargo geográfico sistemático. `placebo_adjusted_net` positivo solo refleja que Neiva está **más** por debajo del default; no es flete.

### Por año (solo flete explícito es comparable)

| Año | Zona | Ventas | Flete explícito | Exceso + | Exceso neto |
|---|---|---:|---:|---:|---:|
| 2025 | FUERA | $44.441.371.960 | $259.337.922 | $630.687.328 | -$1.973.801.565 |
| 2025 | NEIVA | $42.117.502.125 | $37.598.440 | $403.501.021 | -$2.024.534.741 |
| 2026 | FUERA | $42.412.812.303 | $324.027.368 | $665.373.650 | -$130.282.924 |
| 2026 | NEIVA | $40.011.808.568 | $43.542.679 | $431.890.501 | -$563.044.563 |

> **No interpretar** la serie de exceso +/neto por año como tendencia de transporte: el default de tarifa es el catálogo **actual**, no point-in-time.

### Top departamentos fuera (ventas)

| Departamento | Ventas | Flete explícito | Exceso + | Exceso neto |
|---|---:|---:|---:|---:|
| HUILA | $50.313.084.994 | $279.561.868 | $759.388.839 | -$1.275.452.427 |
| CAQUETÁ | $15.331.183.825 | $185.061.702 | $209.180.958 | -$451.879.015 |
| TOLIMA | $9.829.967.562 | $96.496.519 | $147.490.591 | -$283.814.324 |
| META | $3.244.299.686 | $1.118.065 | $80.244.673 | -$1.238.414 |
| BOGOTÁ D.C. | $2.060.842.633 | $5.893.489 | $21.564.179 | -$28.430.166 |
| CAUCA | $2.060.135.841 | $2.639.421 | $8.415.990 | -$8.912.268 |
| ANTIOQUIA | $1.170.168.008 | $4.005.503 | $8.033.636 | -$40.783.964 |
| NARIÑO | $876.314.150 | $171.221 | $2.286.408 | -$8.162.480 |
| RISARALDA | $672.858.374 | $106.684 | $45.713.102 | $27.436.720 |
| CUNDINAMARCA | $271.957.992 | $652.006 | $1.718.608 | -$7.728.575 |

### SKUs de flete explícito (todas las zonas en el extract)

| SKU | Nombre | Ventas | Costo | Utilidad | Margen | Fuera | Neiva |
|---|---|---:|---:|---:|---:|---:|---:|
| 0080500001 | TRANSPORTE DE MERCANCIA | $566.580.714 | $7.574 | $566.573.140 | 100.0% | $519.407.159 | $47.173.555 |
| 0110010001 | SERV DE TRANSPORTE DE MERCANCIA EXCLUIDO | $95.385.696 | $0 | $95.385.696 | 100.0% | $62.588.131 | $32.797.565 |
| 0130010001 | SERV DE TRANSPORTES | $2.540.000 | $400.000 | $2.140.000 | 84.25% | $1.370.000 | $1.170.000 |

## Sección — vendedores de fuera (corregido)

DANIEL (095), OSCAR IVÁN (035), FELIPE (116), BETSY (163). Placebo = tasa del mismo vendedor en clientes Neiva (si tiene volumen).

Bloque conjunto (fuera): ventas $48.914.880.197 (56.32% del fuera-Neiva) · flete explícito $482.232.687 · exceso + $852.357.621 · exceso neto -$1.204.512.762 · placebo-ajustado + $342.350.391 · placebo-ajustado neto $341.124.017.

| Código | Vendedor | Ventas fuera | Flete explícito | Exceso + | Exceso neto | Tasa + fuera | Tasa + Neiva | Placebo-adj + | Placebo-adj neto |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 035 | OSCAR IVAN POLANIA GARCIA | $17.050.186.239 | $220.045.602 | $240.551.058 | -$529.365.944 | 1.4293% | 1.1001% | $55.400.119 | -$484.205.720 |
| 095 | DANIEL ENRIQUE CAICEDO | $14.730.373.080 | $161.604.842 | $252.857.002 | -$334.097.525 | 1.7356% | 0.7742% | $140.066.540 | $383.508.397 |
| 116 | FELIPE RAMIREZ | $10.278.779.984 | $19.584.048 | $243.742.762 | -$135.950.651 | 2.3758% | 1.9414% | $44.571.437 | $144.778.684 |
| 163 | BETSY GUZMAN | $6.855.540.895 | $80.998.196 | $115.206.800 | -$205.098.642 | 1.7006% | 0.1903% | $102.312.296 | $297.042.656 |

### Lectura por vendedor (sin sobreclaim)

- **035 OSCAR IVAN POLANIA GARCIA:** flete explícito $220.045.602 (1.29% ventas); exceso + fuera $240.551.058 (1.4293% prod.) vs Neiva $414.923 (1.1001%); Δ placebo + $55.400.119; exceso neto fuera -$529.365.944; placebo-adj neto -$484.205.720.
- **095 DANIEL ENRIQUE CAICEDO:** flete explícito $161.604.842 (1.1% ventas); exceso + fuera $252.857.002 (1.7356% prod.) vs Neiva $3.796.002 (0.7742%); Δ placebo + $140.066.540; exceso neto fuera -$334.097.525; placebo-adj neto $383.508.397.
- **116 FELIPE RAMIREZ:** flete explícito $19.584.048 (0.19% ventas); exceso + fuera $243.742.762 (2.3758% prod.) vs Neiva $28.229.590 (1.9414%); Δ placebo + $44.571.437; exceso neto fuera -$135.950.651; placebo-adj neto $144.778.684.
- **163 BETSY GUZMAN:** flete explícito $80.998.196 (1.18% ventas); exceso + fuera $115.206.800 (1.7006% prod.) vs Neiva $44.589 (0.1903%); Δ placebo + $102.312.296; exceso neto fuera -$205.098.642; placebo-adj neto $297.042.656.

### Felipe (116) — veredicto bajo método corregido

Flete explícito bajo sigue siendo cierto ($19.584.048, 0.19% de ventas). La narrativa de “mucho flete embebido” **no se sostiene**: su tasa + fuera (2.3758%) es similar a Neiva (1.9414%), Δ placebo + solo $44.571.437, y el exceso neto fuera es -$135.950.651.

- **Corredor cercano** (CAMPOALEGRE, HOBO, PALERMO, RIVERA, SANTA MARIA): $7.737.531.208 ventas (75.28% de su fuera) · flete explícito $0.
- **Pereira:** $529.773.972 ventas · exceso + $43.855.750 (17.99% de su exceso +) · 1 cliente(s).
- **Sin Pereira:** ventas $9.749.006.012 · exceso + $199.887.012 · exceso neto -$166.176.316.
- **Buckets exceso + vs default:** ≤2% $11.335.481 · 2–10% $139.772.645 · 10–30% $62.419.411 · >30% $40.248.124 (16.51% del exceso +; sospecha UoM/SKU).

## Sensibilidades (v2.1)

- **Filtros manager-report** (propios + cemento/bolsas/corte): fuera ventas $80.049.559.238 · flete $583.365.290 · exceso neto -$1.978.835.714 · placebo+ $374.318.756.
- **Vendedores no-externos** (≠ 035/095/116/163): tasa + fuera 1.4838% vs Neiva 1.3294% · Δ placebo+ $23.119.140 (si ≈0, el diferencial geo vive en el estilo de los 4 externos).
- **Margen producto sin flete explícito:** 12.65% (vs margen total 13.23% que incluye flete con costo≈0).
- **PreciosIncremento:** 62437 / 75982 filas Cantidad=0 con incremento ≠ 0 (82.17%). No se aplica aquí (alineado quote tool); semántica POS no validada.

## Caveats

- Exceso vs default incluye markup, negociación, redondeo y errores UoM/SKU — no es flete contable.
- AdmPrecios no tiene fecha: defaults de tarifa son del catálogo actual. Comparaciones YoY del exceso implícito NO son tendencias de transporte.
- HistoriaAdmArticulos solo cubre ArticulosVenta (fallback); la mayoría de líneas usa tarifa actual.
- Placebo-ajustado controla la tasa Neiva agregada (o por vendedor), no distancia real ni modalidad de entrega. Placebo por vendedor es ruidoso si el vendedor tiene poco volumen Neiva (p.ej. 035/163).
- placebo_adjusted_net > 0 puede deberse a que Neiva descuenta más vs default — no interpretar como flete embebido.
- Geografía = ciudad del maestro; Huila cercano diluye “fuera” como proxy de flete.
- Costo real de transportadoras no está en banco_datos; utilidad de flete explícito ≈ ingreso bruto.
- Sensibilidad manager-report (cemento/bolsas/corte/propios) se reporta en results.manager_filter_sensitivity; el bloque principal sigue sin excluirlos.
- PreciosIncremento no se aplica (alineado con quote tool); semántica POS no validada aquí — prevalencia en methodology.precios_incremento.
- Muestreo operativo de despachos (InvHistoricoEntregas) y costo contable de transportadoras siguen pendientes — no hay P&L económico de flete.
