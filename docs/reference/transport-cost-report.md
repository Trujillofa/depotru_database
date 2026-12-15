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
2. **Days per cargue / trip** — resolved in this order: optional `Dias` column
   in `Por_Cargue`; days rebuilt from toll receipts (see *Trip days from
   tolls*); `--days-per-cargue` (default `1.0`) only when neither exists.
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
6. **Generic fleet center `VEHICULOS`** — payroll of drivers without a plate
   and helpers plus shared fleet expenses (~$17.8M in Nov 2026). Allocated to
   plates by their share of toll road-days in the month (equal split if no
   tolls).
7. **Working days** — monthly costs are divided by Monday–Saturday days minus
   Colombian holidays (23 in Nov 2026); override with `--working-days`.
8. **Out-of-scope / future inputs** — external carrier invoices if a cargue is
   outsourced (the report only covers own-fleet accounting centers), and SELECT
   grants to `Nom*` / `Veh*` for hours, novelties, and vehicle master.

## Formulas

```text
driver_core_monthly   = 520506 + 520515 + 520527
driver_standard_month = driver_core_monthly × 1.5
working_days          = Mon–Sat in month minus Colombian holidays
driver_standard_daily = driver_standard_month / working_days

vehicle_month_real    = sum(class-5 non-payroll nets D-C in plate center)
vehicle_daily_real    = vehicle_month_real / working_days
vehicle_12m_daily     = (trailing_12m_vehicle_cost / 12) / working_days
generic_plate_month   = VEHICULOS center total × plate_road_days / fleet_road_days
generic_daily         = generic_plate_month / working_days

cargue_cost      = (driver_standard_daily + vehicle_daily_real + generic_daily) × trip_days
cargue_cost_12m  = (driver_standard_daily + vehicle_12m_daily + generic_12m_daily) × trip_days
pct_ventas       = cargue_cost / ventas_netas
utilidad_despues = utilidad_antes - cargue_cost
cobertura        = flete_cobrado / cargue_cost
```

The report also computes the `12m` vehicle base (trailing 12 months average)
alongside the real current month to smooth lumpy maintenance/insurance/SOAT
charges. Signed net expense is `D - C`; documents `XY, AS, TS, YX, ISC` and
closing entries `CIE` are excluded.

## Trip days from tolls

Toll lines (`52559501`) carry the real receipt date in the ledger detail, e.g.
`THS524 PEAJE LOS CAUCHOS 20-11-2026`. The report parses that date (tolerating
`28--10-2026`, `30/11/2026`, and future dates typed with the wrong month, which
are moved to the posting month) and, for each cargue, takes the first toll day
between the cargue date and 4 days later — never reaching the next cargue of
the same plate — then extends through consecutive toll days. A trip ending on
the last two days of the month with an odd number of passes gets +1 return day.
Cargues of the same plate and date share one trip. Contiguous cargues of one
plate may trade ±1 day; the plate total is robust.

The workbook is **not** assumed to be the complete trip log: in Nov 2026 the
6 plates had 56 toll road-days against 14 cargues. The report warns per plate
when road-days exceed the days assigned in the workbook.

## Usage

```bash
# From an existing freight report workbook (recommended test input)
PYTHONPATH=src .venv/bin/python -m business_analyzer.core.transport_cost_cli \
  --freight-xlsx reports/freight_cargue_noviembre_2026.xlsx \
  --prefix transport_cost_cargue_noviembre_2026 \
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

- Nov 2026 result: real cost $26.34M = **4.78% of cargue sales** (4.06% with
  12m-normalized vehicle and generic costs; prior freight estimate 5.11%).
- Transport-equipment depreciation (`526035`, ~$33.9M/month) is posted to the
  administration center, not the fleet. Without asset detail it is shown only
  as a sensitivity (equal split across fleet centers; 5.10% in Nov 2026).
- Month actual vehicle costs can spike (e.g. IBK 845 maintenance in Nov 2026);
  the report warns when a plate's month exceeds 1.5× its 12m average. Use the
  `12m` columns for pricing.
- Fuel is invoiced fortnightly with lag (e.g. "28 OCT AL 12 NOV"), so the
  ledger month is ~28th-to-27th; fine monthly, not for per-date costing.
- Payroll hour counts are not available in the ledger: `520515` is a COP amount,
  not hours. The 1.5 factor is a cost loading factor on
  `salary + overtime amount + transport allowance`; do not apply an additional
  overtime surcharge to `520515`.
