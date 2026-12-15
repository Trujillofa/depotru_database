# Freight & Profitability Analysis CLI (`depotru-freight-analysis`)

Reusable, read-only report evaluating net sales, before/after transport margins,
billed freight (`008050*` / `011001*`), physical weight (`AdmArticulos.ArticulosPeso`),
volumetric billable weight (`400 kg/m³`), estimated carrier cost, 4% sales benchmark,
and billed vs recommended destination tariffs.

## Usage

```bash
# 1. Dispatch Excel workbook (block cargue layout or flat table) -> MD + HTML
PYTHONPATH=src .venv/bin/python -m business_analyzer.core.freight_analysis_cli \
  --xlsx-cargue "/home/yderf/Downloads/CARGUE DEL MES DE NOVIEMBRE.xlsx" \
  --prefix freight_cargue_noviembre_2026 \
  --format md,html,xlsx

# 2. Explicit list of invoices (including same-day sister freight invoices)
depotru-freight-analysis --invoices 483945 483947 483976 --expand-baskets --prefix lote_dic

# 3. Date + vendedor filter directly against SmartBusiness / J3System
depotru-freight-analysis --vendedor 095 --date-from 2026-11-01 --date-to 2026-11-30 --prefix v095_nov

# 4. Dry-run workbook/config check without querying MSSQL
depotru-freight-analysis --xlsx-cargue path/to/cargue.xlsx --dry-run

# 5. Export default tariff & volumetric JSON configuration to customize via --config
depotru-freight-analysis --dump-default-config > freight_custom.json
depotru-freight-analysis --xlsx-cargue path/to/cargue.xlsx --config freight_custom.json
```

## Related: real operating cost

To add actual driver and vehicle costs (Contabilidad + Nómina J3System) to the
cargue analysis, use `depotru-transport-cost` on the generated `Por_Cargue`
workbook. See `docs/reference/transport-cost-report.md`.

## Tunable Parameters (`src/business_analyzer/reports/freight_config.py`)

All business constants live in `freight_config.py` (or a `--config` JSON/YAML file):

- **Destination tariffs (`COP/t` + minimum):** Neiva urbana `$45k` (min `$25k`),
  Resto Huila `$85k` (min `$35k`), Florencia `$115k` (min `$45k`), El Doncello `$135k`
  (min `$55k`), Puerto Rico `$145k` (min `$60k`), San Vicente del Caguán `$160k` (min `$70k`),
  plus long-item floor `$95k` (`>= 6 m` profiles/mesh/pipes).
- **Unmapped destinations:** never invented — flagged and valued at the conservative
  corridor floor (`$115k/t`, min `$45k`).
- **Volumetric rule:** `400 kg/m³`; tanks/drinkers = `Litros × 0,92 kg` loose (`2,3×` footprint),
  `+21%` per additional nested unit (max 10 per stack); sanitarios `98,4 kg/u`; wheelbarrows
  `56,0 kg/u`; PVC ceiling `6,43 kg/u`; hollow pipes `>= 100 mm` = `d² × 6 m × 400 kg/m³`.
- **ERP rules:** excludes `CANONICAL_EXCLUDED_DOCUMENT_CODES` (`XY, AS, TS, YX, ISC`)
  from commercial sales (`TS` transfers are tracked separately for physical cargo weight);
  J3 lag invoices multiply `InvVentasDetalle.VentaSinIva` and `ValorCosto` by `Cantidad`.
