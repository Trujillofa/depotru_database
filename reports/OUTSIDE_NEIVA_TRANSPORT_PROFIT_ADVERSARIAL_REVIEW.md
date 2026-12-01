# Revisión adversarial: transporte y utilidad fuera de Neiva

**Fecha:** 2026-11-27 · **Objeto:** `scripts/analysis/run_outside_neiva_transport_profit.py`, `reports/OUTSIDE_NEIVA_TRANSPORT_PROFIT.{md,json}`
**Método de revisión:** lectura del código + réplica read-only en MSSQL (SmartBusiness + J3System). La réplica reproduce el implícito fuera de Neiva del reporte con una diferencia de $121 sobre $1.379.347.679, así que las cifras de abajo están en la misma base que el reporte.

## VEREDICTO

**No está listo para tomar decisiones.** La cifra de $1,96 mil millones no mide transporte. $1,38 mil millones de ella son solo la cola positiva de una distribución de desviaciones de precio cuyo neto es **−$2,27 mil millones**, y los clientes de Neiva, que no llevan flete, muestran la misma señal "implícita" (1,32% frente a 1,60%). El patrón de Felipe no pasa el placebo: su sobreprecio en Neiva es 2,15%, contra 2,59% fuera.

---

## FATAL / HIGH

### F1 — El "transporte implícito" es un artefacto de truncamiento: solo se suman las desviaciones positivas (FATAL)

`run_outside_neiva_transport_profit.py:293` — `if excess_unit > 0: implied = excess_unit * qty`. Las líneas vendidas por debajo del default se descartan. Con cualquier línea base ruidosa, E[max(0, X)] > 0 aunque la media de X sea cero, así que el método **siempre** encuentra "transporte".

Réplica, líneas de producto fuera de Neiva (2025+2026):

| Componente | Valor |
|---|---:|
| Exceso positivo (lo que el reporte llama implícito) | **+$1.379,3 M** |
| Exceso negativo (descartado) | −$3.652,2 M |
| **Neto** | **−$2.272,8 M** |

En promedio, los clientes de fuera pagan **por debajo** del default actual. Llamar "transporte embebido" a la cola superior, y no "dispersión de precio", es una elección hecha por fe, sin evidencia.

### F2 — El placebo Neiva destruye la atribución geográfica (FATAL)

Mismo método aplicado a clientes con `ciudad LIKE '%NEIVA%'`, que es donde el transporte debería ser ≈0:

| Zona | Ventas producto | Exceso positivo | % |
|---|---:|---:|---:|
| FUERA | $86.046,6 M | $1.379,3 M | **1,60%** |
| NEIVA | $81.929,0 M | $1.084,7 M | **1,32%** |

Con la mezcla de fuente de precio controlada (tarifa cliente frente a `ArticulosVenta`):
- Tarifa cliente: FUERA 1,65%, NEIVA 1,35%. El diferencial de 0,31 pp × $76,6 mil M da **≈ $236 M**.
- Fallback `ArticulosVenta`: FUERA 1,18%, NEIVA 1,27%. Fuera queda **por debajo** de Neiva.

**El máximo atribuible a geografía es ≈ $230 M, no $1.379 M (~17%).** Y ni siquiera eso es transporte: para los vendedores que **no** son de fuera, la tasa es igual dentro y fuera (FUERA 1,51%, NEIVA 1,49%, Δ ≈ $8 M). Todo el diferencial vive dentro de los 4 vendedores de fuera, o sea que está **confundido con el estilo de precio de cada vendedor**, no con la distancia.

### F3 — La afirmación sobre Felipe (116) no pasa el placebo (HIGH)

| Felipe 116 | Ventas producto | Exceso positivo | % |
|---|---:|---:|---:|
| Clientes fuera de Neiva | $10.211 M | $264,7 M | 2,59% |
| Clientes **en** Neiva | $1.453 M | $31,2 M | **2,15%** |

(Base sin devoluciones; el reporte da $243,1 M con devoluciones netas.) Felipe vende por encima de tarifa **también donde no hay flete**. El componente que podría ser geográfico es 0,45 pp ≈ **$46 M**, no $243 M.

Explicaciones alternativas, con evidencia:
1. **Su geografía es el área inmediata de Neiva.** Palermo, Campoalegre, Rivera, Santa María y Hobo suman **$7.735 M de $10.230 M (76%)** de su venta "fuera", con **$0 de flete explícito** en las cinco. El flete bajo encaja mejor con clientes que recogen o reciben entrega sin cobro que con flete embebido.
2. **Concentración en un cliente.** Un solo cliente en Pereira (tarifa 4) aporta $43,8 M (~17–18% de su implícito) y es el **único** de su top con neto positivo (+$30,2 M). Sus clientes grandes de tarifa 5 en Palermo, Campoalegre y Rivera tienen neto **negativo**: venden por encima y por debajo de tarifa. Eso es dispersión, no recargo.
3. **Precio entre escalones de tarifa.** Su cartera está casi toda en tarifa 5. Vender entre la tarifa 5 y la 4 es negociación, no flete.
4. **Errores de unidad o de SKU.** El 14% de su exceso ($37,2 M) viene de líneas con más de 30% sobre el default, y $8,2 M de líneas por encima de 100%. En los otros vendedores esa proporción es 3,9–6,2%. Eso huele a UoM, empaque o SKU mal mapeado, no a flete.

### F4 — La "utilidad" del flete explícito es ingreso bruto sin costo; el margen total está inflado (HIGH)

`run_outside_neiva_transport_profit.py:266`: `freight_utilidad += util`, con `ValorCosto` ≈ 0. En todas las zonas, el SKU `0080500001` tiene ventas por $565,1 M y costo de **$7.574**. Por eso utilidad flete ($581,4 M) ≈ ventas flete ($581,6 M).

El costo de la transportadora no está en `banco_datos`. Consecuencias:
- El margen total de 13,23% incluye $581 M de ingreso de flete sin su costo. Sin el flete, la utilidad es $10.881 M sobre $86.047 M = **12,65%**, y aun así falta descontar el costo real del transporte.
- `product_utilidad_ex_implied_transport` (`:306`) resta el implícito como si el costo de transporte fuera exactamente igual al ingreso atribuido, es decir margen 0 sobre el transporte. Eso es un supuesto, no una medición.
- **No hay doble conteo aritmético:** las líneas de flete hacen `continue` en `:273` antes del cálculo implícito, y 11.462,2 − 581,4 − 1.379,3 = 9.501,5 ✓. El problema es otro: "transporte total" suma un ingreso facturado real con una desviación estadística sin signo definido, y el resultado no tiene interpretación.

### F5 — La línea base de precio no es consistente en el tiempo, y el sesgo no tiene signo conocido (HIGH)

`AdmPrecios` no tiene columna de fecha (`PreciosID, TarifasID, ArticulosID, PreciosIncremento, PreciosValor, Cantidad`). Evidencia de deriva, líneas con tarifa cliente fuera de Neiva:

| Año | Líneas ≈ default (±0,5%) | Exceso negativo |
|---|---:|---:|
| 2025 | 11,8% | −$2.537 M |
| 2026 | 45,3% | −$744 M |

La tarifa actual quedó por encima del precio real de 2025. Hay dos sesgos en sentido contrario:
- el truncamiento (F1) infla la cifra;
- la deriva esconde por debajo del default de hoy los sobreprecios reales de 2025 y la desinfla.

El signo neto es desconocido. **La comparación 2025 frente a 2026 del reporte ($935 M → $1.026 M) es inválida**, porque mide en parte el calendario de actualización de tarifas.

---

## MEDIUM (parcialmente declarados en Caveats, pero subestimados)

| # | Riesgo | Estado verificado |
|---|---|---|
| M1 | **"Fuera de Neiva" ≠ distancia ni entrega.** Huila es $50,2 mil M de $86,6 mil M (58%). Las ciudades top (Palermo, Algeciras, Rivera, Campoalegre, Aipe) están en el corredor de Neiva. `ciudad` es la del maestro del cliente, no la dirección de entrega ni la modalidad (recoge o se le despacha). | Declarado a medias. Sin distancia ni modalidad, la variable "fuera" no sirve como proxy de transporte. |
| M2 | **`PreciosIncremento`** es distinto de cero en 62.385 de 75.778 filas con `Cantidad=0` (82%; máx. 3.345). Su semántica no está validada. `j3system_customer_quote.py` dice que no se aplica. Si el POS lo aplica, el default está mal. | No declarado. |
| M3 | **Filtros del manager report ausentes:** `cemento gris`, bolsas y `servicio de corte` (`manager_report/helpers.py:45-57`) siguen como "producto". El cemento es de bajo margen y de alto peso: justo donde un flete embebido o absorbido movería el resultado. | No declarado ni cuantificado. |
| M4 | **Duplicados en `AdmPrecios`:** 383 llaves `(TarifasID, ArticulosID)` con `Cantidad=0` repetidas, 77 con precio distinto. `:131` sobrescribe sin `ORDER BY` (gana una fila arbitraria); el quote tool hace fail-closed (`j3system_customer_quote.py:419`). | **Inmaterial aquí** ($121 de diferencia frente a MAX), pero no es determinista. |
| M5 | **Devoluciones:** solo revierten el implícito si el unitario de la devolución también supera el default. Se revirtieron ≈ $107 M ($1.486 M → $1.379 M); las devoluciones bajo default no revierten nada. | Asimétrico, aunque coherente con F1. |
| M6 | **El flete explícito no es exclusivo de fuera:** `0080500001` suma $565 M en total contra $518 M fuera, así que ≈ $47 M se cobran a clientes con ciudad Neiva. | No declarado. Debilita "flete explícito = fuera". |
| M7 | El periodo 2026 va hasta 2026-11-27 (sin diciembre). Sumado con 2025 completo, sobre una línea base no estacionaria (F5). | Menor por sí solo. |

### Riesgos despejados (no gastar más tiempo)

- **Ciudad nula o vacía:** 0 filas. El `COALESCE('')` no está metiendo basura en "fuera".
- **Falsos negativos o positivos de la subcadena NEIVA:** no hay evidencia.
- **Join `TercerosID` SmartBusiness ↔ J3 `AdmTerceros`:** 6.314 clientes, 0 sin match y 0 con nombre distinto (prefijo). La tarifa se asigna al cliente correcto.
- **Clientes propios:** no aparece `DEPOSITO TRUJILLO*` fuera de Neiva.
- **Exclusiones de documento:** las 5 canónicas, vía `depotru_kernel.documents` ✓.
- **Detección de flete explícito / familia `013001`:** solo `0130010001` ($1,37 M) entra por nombre y no hay otros nombres de servicio relevantes. Falsos positivos o negativos de bajo impacto. `TRANSPORTE` no captura `TRANSPARENTE` ✓.
- **`vendedor_codigo` frente a `VendedorAsignado`:** coinciden 1:1 para 035, 095, 116 y 163.
- **`AdmTarifaTerceros`** (multi-tarifa): solo 2 filas, irrelevante.

---

## Qué falsaría o endurecería cada conclusión

| Conclusión | La falsa | La endurece |
|---|---|---|
| "$1,96 mil M de transporte atribuido" | Ya falsada como cifra de transporte (F1, F2, F4). | Reemplazarla por: flete explícito facturado ($582 M, ingreso) + diferencial geográfico neto **dentro del mismo SKU × tarifa × mes**, FUERA frente a NEIVA. |
| "Flete embebido en precio fuera de Neiva" | Sobreprecio igual en Neiva para mismo SKU, tarifa y vendedor, ya observado en agregado (1,51% frente a 1,49% en no-outside). | Diferencial positivo que **crece con la distancia o el tiempo de ruta**, no con la etiqueta "fuera". Debería ser ≈0 en Palermo y Rivera y mayor en Caquetá, Meta y Putumayo. |
| "Vendedores de fuera cargan la mayor parte" | Que el efecto desaparezca al comparar al mismo vendedor dentro y fuera de Neiva. Felipe ya casi lo pierde: Δ 0,45 pp. | Diff-in-diff vendedor × zona con efectos fijos de SKU-mes. |
| "Felipe: flete explícito bajo, implícito alto" | Que sus clientes de Palermo, Campoalegre y Rivera recojan en mostrador o reciban entrega gratis. Que el exceso venga de la venta entre tarifas 4 y 5, de UoM, o del cliente de Pereira. | Facturas muestreadas con evidencia de despacho, y exceso persistente tras quitar Pereira y las líneas >30%. |
| "Utilidad producto ex-implícito $9,50 mil M" | Cualquier costo real de flete distinto del ingreso atribuido. | Costo real de transportadoras desde contabilidad (gastos de fletes o compras a transportadoras) por ruta y mes. |

---

## Mínimo indispensable antes de actuar sobre Felipe o la cifra de $1,96 mil M

1. **Publicar el neto y el placebo en el propio reporte.** Exceso positivo, exceso negativo y neto, cada uno para FUERA y NEIVA, por vendedor. Sin esto, cualquier cifra de "implícito" está sesgada hacia arriba por construcción.
2. **Comparación pareada.** Mismo `ArticulosCodigo`, misma `TarifasID`, mismo `ano/mes`: mediana del unitario FUERA frente a NEIVA. Ese es el estimador limpio de flete embebido y no depende de la línea base de catálogo.
3. **Línea base point-in-time.** `J3System.dbo.HistoriaAdmArticulos` (452.537 filas, con `Fecha`, `PrecioVenta` → `PrecioVenta_New`) permite reconstruir `ArticulosVenta` a la fecha de factura. Para tarifas no hay historial: restringir a líneas posteriores al último cambio, o usar el precio del propio cliente en meses anteriores.
4. **Costo real del transporte.** Cuentas contables de fletes y pagos a transportadoras por ruta y mes. Sin ese costo no se puede hablar de "utilidad" del transporte en ninguna de sus formas.
5. **Felipe, puntual:**
   - (a) muestrear unas 20 facturas de Palermo, Campoalegre y Rivera y verificar si hubo despacho, quién lo hizo y si se cobró, usando `InvHistoricoEntregas` (1,65 M filas: `Docto`, `Numero`, `Almacen`, `FechaEntrega`) más confirmación operativa;
   - (b) recalcular sin el cliente de Pereira;
   - (c) auditar sus líneas con más de 30% sobre el default ($37,2 M) para errores de UoM o SKU;
   - (d) revisar si el flete de sus clientes se factura en documentos aparte o con otro `vendedor_codigo`.
6. **Sensibilidad con los filtros del manager report** (cemento gris, bolsas, corte) y con el umbral de exceso (≤2%, 2–10%, >30%) reportado por separado.

Hasta tener los puntos 1, 2 y 4, la única cifra defendible es: **flete explícito facturado fuera de Neiva = $581,6 M de ingreso, con costo desconocido.**
