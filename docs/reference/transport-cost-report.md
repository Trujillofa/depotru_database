# Real transport cost per cargue (`depotru-transport-cost`)

Extends the freight & profitability report (`depotru-freight-analysis`) with real
operating costs from J3System Contabilidad and Nómina. It reads the existing
freight report workbook (`Por_Cargue` sheet), resolves each vehicle plate to its
fleet cost center (`AdmSubCentroCosto.CentroCostoID = 3`), and attributes driver
and vehicle costs to each cargue.

## Inputs needed besides invoices

Invoices supply revenue, cost of goods, billed freight, and weight. For this
report, the additional inputs are:

1. **Cargue / dispatch mapping** — invoice/date/plate/weight per trip. Already
   present in `Por_Cargue` of `reports/freight_cargue_*.xlsx`; if starting from a
   raw dispatch workbook, run `depotru-freight-analysis --xlsx-cargue ... --format xlsx`
   first.
2. **Days per cargue / trip** — optional `Dias` column in `Por_Cargue`, or
   `--days-per-cargue` (default `1.0`). A multi-day Caquetá trip should carry
   its real days; otherwise the daily rate is under-assigned.
3. **Nómina J3System `NOO`** — per conductor and cost center: sueldo (`520506`),
   horas extras (`520515`), auxilio de transporte (`520527`). The report uses
   the monetary amount of overtime already posted by payroll; `Nom*` tables
   with raw hour counts are not granted to the BI login (error 229).
4. **Contabilidad J3System** — monthly class-5 costs by vehicle cost center:
   fuel/lubricants (`529535`, `519535`), tolls (`52559501`), maintenance
   (`524540`, `514540`, `524505`), insurance/SOAT (`523040`, `523075`),
   depreciation (`526035`), vehicle tax (`521540`), travel/meals/parking
   (`529560`, `529565`, `519565`), loading/unloading (`52359501`), plus any other
   class-5 non-payroll account assigned to the plate.
5. **Plate → cost-center mapping** — resolved from `AdmSubCentroCosto` by
   normalized plate prefix; unknown plates fail closed with an error.
6. **Allocation rule** — `--allocation-mode daily` (default; monthly / 30 × days)
   or `monthly` (absorb 100% of the plate's monthly cost across its cargues in
   the workbook). Daily is right for pricing a day/trip when vehicles also serve
   other routes; monthly is right when the workbook contains all trips for those
   plates and you need full monthly P&L.
7. **Out-of-scope / future inputs** — external carrier invoices if a cargue is
   outsourced (the report only covers own-fleet accounting centers), and SELECT
   grants to `Nom*` / `Veh*` for hours, novelties, and vehicle master.

## Formulas

```text
driver_core_monthly   = 520506 + 520515 + 520527
driver_standard_month = driver_core_monthly × 1.5
driver_standard_daily = driver_standard_month / 30

vehicle_month_real    = sum(class-5 non-payroll nets D-C in plate center)
vehicle_daily_real    = vehicle_month_real / days_in_month
vehicle_12m_daily     = (trailing_12m_vehicle_cost / 12) / days_in_month

daily mode:   cargue_cost = (driver_standard_daily + vehicle_daily_real) × days
monthly mode: cargue_cost = plate_monthly_cost × (days / plate_days_in_workbook)

utilidad_despues = utilidad_antes - cargue_cost
cobertura        = flete_cobrado / cargue_cost
```

The report also computes the `12m` vehicle base (trailing 12 months average)
alongside the real current month to smooth lumpy maintenance/insurance/SOAT
charges. Signed net expense is `D - C`; documents `XY, AS, TS, YX, ISC` and
closing entries `CIE` are excluded.

## Usage

```bash
# From an existing freight report workbook (recommended test input)
PYTHONPATH=src .venv/bin/python -m business_analyzer.core.transport_cost_cli \
  --freight-xlsx reports/freight_cargue_noviembre_2026.xlsx \
  --prefix transport_cost_cargue_noviembre_2026 \
  --format md,html,xlsx

# Full-month absorption scenario for the same workbook
PYTHONPATH=src .venv/bin/python -m business_analyzer.core.transport_cost_cli \
  --freight-xlsx reports/freight_cargue_noviembre_2026.xlsx \
  --allocation-mode monthly \
  --prefix transport_cost_cargue_noviembre_2026_monthly \
  --format md,html,xlsx

# Validate the input workbook without querying J3System
PYTHONPATH=src .venv/bin/python -m business_analyzer.core.transport_cost_cli \
  --freight-xlsx reports/freight_cargue_noviembre_2026.xlsx --dry-run
```

Installed entry point: `depotru-transport-cost`.

## Outputs

- `.md` / `.html`: Spanish executive report with inputs, assumptions, payroll by
  plate and driver, vehicle cost categories, per-cargue true margin, and alerts.
- `.xlsx`: sheets `Resumen`, `Por_Cargue`, `Por_Vehiculo`,
  `Nomina_Conductores`, `Supuestos`.

## Caveats

- Daily mode assigns only the days represented by the workbook. If the workbook
  has 14 cargue-days across 6 plates, it does not absorb the remaining monthly
  cost of those plates; the report shows the absorption percentage and the
  full-month counterfactual. Use `--allocation-mode monthly` when the workbook is
  the complete trip log for those plates.
- Month-end actual vehicle costs can spike (e.g. IBK 845 maintenance in Nov
  2026); compare the `real mes` and `12m` columns before setting prices.
- Payroll hour counts are not available in the ledger: `520515` is a COP amount,
  not hours. The 1.5 factor is a cost loading factor on
  `salary + overtime amount + transport allowance`; do not apply an additional
  overtime surcharge to `520515`.
