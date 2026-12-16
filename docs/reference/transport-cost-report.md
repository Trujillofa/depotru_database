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
2. **Days per cargue / trip** — resolved in this order: explicit dispatch trip
   log (`--trip-log`, see *Explicit trip log*); optional `Dias` column in
   `Por_Cargue`; days rebuilt from toll receipts (see *Trip days from tolls*);
   `--days-per-cargue` (default `1.0`) only when none exists.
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

## Explicit trip log

For exact dispatch control, pass a CSV/TSV/XLSX log with one row per cargue
(or per shared trip) to `--trip-log`. It takes priority over the workbook
`Dias` column and toll inference. Required columns (aliases accepted):

| Column | Aliases | Required |
|---|---|---|
| `Dias` | `dias`, `dias_viaje`, `dias_cargue`, `dias_por_cargue`, `dias_reales` | yes, > 0 |
| `Cargue` | `cargue`, `cargue_id`, `id_cargue`, `viaje`, `despacho`, `documento` | yes, unless `Fecha` + `Vehiculo` |
| `Fecha` | `fecha`, `fecha_cargue`, `fecha_viaje`, `fecha_despacho` | optional with `Cargue`; required without it |
| `Vehiculo` | `vehiculo`, `placa`, `placa_vehiculo` | optional with `Cargue`; required without it |

```csv
Cargue,Vehiculo,Fecha,Dias
C01,THS 524,2026-11-04,3
C02,THQ 643,2026-11-06,2
C03,IBK 845,2026-11-10,1
```

- A `Cargue` may be the full `Por_Cargue` label or a unique short code such as
  `C01`; duplicate/ambiguous codes fail closed.
- If `Fecha` or `Vehiculo` is supplied with `Cargue`, it must match the
  workbook row.
- If `Cargue` is omitted, `Fecha` + `Vehiculo` match the workbook; when two
  cargues share that plate and date, `Dias` is split equally between them.
- Unknown cargues, invalid dates and non-positive days fail closed; fix the
  log rather than falling back silently.
- In `--dry-run`, the log is validated and the output reports matched rows and
  total days without touching J3System.

Conventional filenames for the monthly wrapper:
`reports/trip_log_<mes>_<año>.xlsx|.csv|.tsv` (for example
`reports/trip_log_noviembre_2026.csv`). If only one exists it is picked
automatically; `--no-trip-log` disables discovery.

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

With an explicit dispatcher trip log:

```bash
PYTHONPATH=src .venv/bin/python -m business_analyzer.core.transport_cost_cli \
  --freight-xlsx reports/freight_cargue_noviembre_2026.xlsx \
  --trip-log reports/trip_log_noviembre_2026.csv \
  --prefix transport_cost_cargue_noviembre_2026 --format md,html,xlsx
```

Installed entry point: `depotru-transport-cost`.

## Consultas BI (Depotru Inbox)

The admin-only **Consultas BI** screen in Depotru Inbox has a **Transporte**
tab (previous month default, editable year/month). It posts to
`/api/bi/reports/transport` → BFF `POST /v1/bi/reports/transport` with
`{year, month, format}` (`format`: `html`, `xlsx` or `md`; default `html`).
The BFF runner is `business_analyzer.ai.bi_api.run_transport_cost_report`.

Input discovery:

- `TRANSPORT_COST_FREIGHT_XLSX` if set, otherwise
  `TRANSPORT_COST_INPUT_DIR/freight_cargue_<mes>_<año>.xlsx`
  (`TRANSPORT_COST_INPUT_DIR` defaults to the repo's `reports/`; if absent,
  also tries `OUTPUT_DIR`).
- `TRANSPORT_COST_TRIP_LOG` if set, otherwise
  `trip_log_<mes>_<año>.(xlsx|csv|tsv)` next to the freight workbook.
- Writes `transport_cost_cargue_<mes>_<año>.{html,xlsx,md}` to `OUTPUT_DIR`
  (default `~/business_reports`) and returns the primary `filename`,
  `download_url` under `/v1/bi/reports/files/{filename}`, and all three
  filenames in `files` for the Excel button. File access stays behind the
  BFF `bi_internal` key and Inbox admin gate.

```bash
curl -sS -X POST http://127.0.0.1:8000/v1/bi/reports/transport \
  -H "X-API-Key: $BI_KEY" -H "X-Audience: bi" -H "Content-Type: application/json" \
  -d '{"year": 2026, "month": 11, "format": "html"}'
```

## Repeatable monthly run

`scripts/reports/run_scheduled_transport_cost_report.py` resolves the previous
calendar month (or `--year`/`--month`), discovers
`reports/freight_cargue_<mes>_<año>.xlsx` plus an optional conventional trip
log, and writes `.md`, `.html` and `.xlsx` to
`${OUTPUT_DIR:-~/business_reports}/transport_cost/`. Override inputs with
`--freight-xlsx`, `--trip-log`, `--input-dir`, `--output-dir`, `--prefix`,
`--format`, `--working-days`, `--loading-factor`, `--json` or `--dry-run`.
Environment overrides: `TRANSPORT_COST_INPUT_DIR`,
`TRANSPORT_COST_FREIGHT_XLSX`, `TRANSPORT_COST_TRIP_LOG`,
`TRANSPORT_COST_OUTPUT_DIR`.

```bash
# Manual check for a past month, no DB access
PYTHONPATH=src .venv/bin/python \
  scripts/reports/run_scheduled_transport_cost_report.py \
  --year 2026 --month 11 --dry-run

# Manual live run
PYTHONPATH=src .venv/bin/python \
  scripts/reports/run_scheduled_transport_cost_report.py --year 2026 --month 11

# Install opt-in systemd timer (day 2, 06:30 America/Bogota; does not enable)
./scripts/ops/install_transport_cost_timer.sh
systemctl --user enable --now depotru-transport-cost.timer
```

The timer assumes the month's freight workbook has already been generated (for
example with `depotru-freight-analysis --xlsx-cargue ... --format xlsx
--prefix freight_cargue_<mes>_<año>`). Units live in
`deploy/systemd/depotru-transport-cost.{service,timer}`; logs go to the user
journal (`journalctl --user -u depotru-transport-cost.service`).

## Outputs

- `.md` / `.html`: Spanish executive report with inputs, assumptions, payroll by
  plate and driver, vehicle cost categories, per-cargue true margin, and alerts.
- `.xlsx`: sheets `Resumen`, `Por_Cargue`, `Por_Vehiculo`,
  `Nomina_Conductores`, `Supuestos`.

## Caveats

- Nov 2026 result: real cost $26.34M = **4.78% of cargue sales** (4.06% with
  12m-normalized vehicle and generic costs; prior freight estimate 5.11%).
- November 2026 trip days came from toll receipts: 6 plates had 56 toll
  road-days against 14 cargues in the freight workbook; the report warns when
  a plate's road-days exceed the days assigned in the workbook. Supply a
  dispatch trip log when available to remove the toll-date heuristic.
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
