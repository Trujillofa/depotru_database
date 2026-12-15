# Transport cost research — Contabilidad & Nómina (J3System)

**Research date:** 2026-12-15
**Data cutoff:** 2026-11-30 (last posted monthly payroll: November 2026)
**Source:** live `J3System` MSSQL via readonly BI login (`depotru_bi_ro`)
**Purpose:** establish how Contabilidad and Nómina post costs, and define a defensible
driver + vehicle daily cost model (fuel, tolls, maintenance, and other fleet costs).

---

## 1. Executive summary

- J3System's accounting ledger (`ConMovimiento` + `ConMovimientoDetalle`) is the
  complete, queryable cost source for both payroll and fleet. Both payroll and
  vehicle costs are allocated to **sub-cost centers** (`AdmSubCentroCosto`), where
  `CentroCostoID = 3` is the fleet and each plate is its own sub-center.
- Payroll is posted once a month as a single `NOO` (**NÓMINA OPERATIVA**) journal
  entry (`ConMovimiento.MovimientoDetalle` = `Liquidación Nomina <Mes> de <Año>`).
  It contains ~2,300–2,700 double-entry lines split by employee (`TercerosID`),
  PUC account, and sub-cost center. `NOA`, `EDEP`, `AJDE`, `ENDP` and `LIQ` have
  no useful ledger activity (only one `LIQ` line in 2024).
- **Driver cost:** the ledger already carries monthly base salary (520506) and
  overtime (520515) per employee. Actual fleet payroll in Jan–Nov 2026 was
  **$1,033.97M**; the core gross (520506 + 520515 + 520527) was **$699.50M**,
  giving an actual loading ratio of **1.479×**. The requested **1.5× adjustment
  factor** is therefore a validated standard-cost loading factor (≈1.5% buffer
  over Jan–Nov 2026 actuals), not a second application on top of ledger totals.
- **Vehicle cost:** 2026 Jan–Nov fleet expense was **$1,880.33M**:
  payroll 55.0%, fuel/lubricants 15.4%, maintenance 15.3%, tolls 3.3%,
  travel/meals/lodging/parking 5.0%, insurance/SOAT 3.5%, depreciation 1.7%,
  loading/unloading 0.4%, vehicle tax 0.1%, other 0.3%.
- `Nom*` and `Veh*` tables are not readable with the current BI login
  (`SELECT permission denied`, error 229). Payroll quantities (hours, days,
  novelties) live there, so the ledger gives monetary amounts but **not hours**.
  Adding those sources requires explicit SELECT grants (see §8).

---

## 2. Contabilidad model (what is queryable)

### 2.1 Core tables

| Table | Grain | Key columns |
|---|---|---|
| `ConMovimiento` | One journal entry header | `MovimientoID`, `DocumentosID`, `MovimientoFecha`, `MovimientoNumero`, `MovimientoDetalle` (description), `MovimientoFactura` |
| `ConMovimientoDetalle` | One debit/credit line | `MovimientoID`, `CuentasPucID`, `TercerosID`, `SubCentroCostoID`, `MovimientoDetalleDetalle`, `MovimientoDetalleTipo` (`D`/`C`), `MovimientoDetalleValor` |
| `AdmCuentasPuc` | PUC chart of accounts | `CuentasPucCodigo`, `CuentasPucNombre`, `CuentasPucNaturaleza` (D/C) |
| `AdmSubCentroCosto` | Cost-center allocation | `SubCentroCostoID`, `CentroCostoID`, `SubCentroCostoNombre`, `Inactivo` |
| `AdmDocumentos` | Document type | `DocumentosID`, `DocumentosCodigo`, `DocumentosNombre`, `DocumentosModulo` |
| `AdmTerceros` | Third parties / employees | `TercerosID`, name, `TercerosEmpleado`, `TercerosEmpleadoActivo`, `TercerosEmpleadoRetirado`, `TercerosSueldoBasico`, `TercerosAuxilioTransporte`, `SubCentroCostoID`, `Cargo` |

`ConMovimiento` has 838,248 rows (2021-09-03 to 2026-12-15); `ConMovimientoDetalle`
has 4,973,447 rows. Expense movement is **signed**: for class 5 accounts
`net expense = SUM(D) - SUM(C)` (refunds/reversals are credits). `AdmCuentasPuc`
also has a legacy class 51 mirror of several class 52 expense accounts; current
fleet activity is predominantly class 52, but 51/52 should both be considered in
exhaustive queries.

### 2.2 Cost-center structure

`AdmSubCentroCosto` has 37 rows. `CentroCostoID = 3` is the fleet, with 24
sub-centers: one generic `VEHICULOS` (ID 9) plus 23 plate-named centers
(`IBK 845`, `SZU 179`, `THQ 643`, `GRK 767`, etc.). Other centers are
administrative (`DIRECCION ADMINISTRATIVA`), commercial (`SALA PRINCIPAL`,
`VENTAS EXTERNAS`, `TELMERCADEO`, `ALMACENAMIENTO`, branches) and `NO USAR`.
A cost center name is a vehicle plate (not necessarily current: `CAMION GGP 387
VENDIDA` is a named center).

Important reporting filters:

1. Exclude test/non-commercial documents: `XY, AS, TS, YX, ISC` (canonical
   `depotru_kernel.documents.CANONICAL_EXCLUDED_DOCUMENT_CODES`).
2. Exclude `CIE` (closing entries) for period P&L; otherwise year-end closing
   entries zero out class 4–6 accounts.
3. Use `AdmCuentasPuc.CuentasPucNaturaleza` or `D - C` on class 5; do not sum raw
   `MovimientoDetalleValor` without direction.

---

## 3. Nómina model (how payroll is posted)

### 3.1 Document types

`AdmDocumentos` module 4 (payroll) includes:

- `NOA` — NÓMINA ADMINISTRATIVA
- `NOO` — NÓMINA OPERATIVA
- `EDEP` / `ENDP` — ENVIO NOMINA INDIVIDUAL
- `AJDE` — AJUSTE DE NOMINA
- `LIQ` — LIQUID PRESTAC SOC

**Actual ledger usage:** `NOO` only — 59 monthly movements from 2022-01-31 to
2026-11-30 (one per month), plus one zero-value `LIQ` movement in 2024. `NOA`,
`EDEP`, `AJDE` and `ENDP` have no `ConMovimiento` entries. `NOO` covers **all**
employees (administrative, sales, warehouse, branches, fleet), not only drivers.

The latest entry is `MovimientoID = 836297` (2026-11-30, number 59) with 2,598
detail lines and $1,149,894,648 in raw debit+credit volume. `MovimientoDetalle`
and `MovimientoDetalleDetalle` are the same generic text
(`Liquidación Nomina Noviembre de 2026`); the useful detail is in the account,
third-party and cost-center columns.

### 3.2 Payroll PUC accounts observed (Nov 2026, all centers)

| PUC | Name | Nov 2026 net COP |
|---|---|---:|
| 520506 | SUELDOS | 321,882,301 |
| 520515 | HORAS EXTRAS | 17,708,644 |
| 520518 | COMISIONES | 19,987,021 |
| 520524 | INCAPACIDADES | 933,817 |
| 520527 | AUXILIO DE TRANSPORTE | 25,341,176 |
| 520528 | GASTOS DE MOVILIZACION | 680,000 |
| 520530 | CESANTIAS | 32,792,860 |
| 520533 | INTERESES/CESANTIAS | 3,935,147 |
| 520536 | PRIMA DE SERVICIOS | 32,792,860 |
| 520539 | VACACIONES | 15,817,923 |
| 520548 | BONIFICACION NO SALARIAL | 13,790,880 |
| 520549 | BONIFICACION SALARIAL | 4,981,899 |
| 520568 | APORTES A ARL | 11,428,108 |
| 520570 | APORTES A FONDOS DE PENSIONES | 38,406,629 |
| 520572 | APORTES A CAJAS DE COMPENSACION FAMILIAR | 14,924,762 |
| 520575 | APORTES AL ICBF | 2,813,179 |
| 520578 | APORTES AL SENA | 1,875,452 |

Observation: `520569` (APORTES A SEG SOCIAL EN SALUD) has **no movements** in
the Nov 2026 `NOO` or in fleet 2026. `136005 RECLAMACIONES A EPS Y SGSS` is
debited instead. Confirm with accounting where employer health contribution is
recorded before presenting a statutory payroll breakdown.

### 3.3 Employee-level attribution

- Devengado lines (520506, 520515, 520527, bonuses, cesantías, prima,
  vacaciones) carry `TercerosID` = **employee** (`AdmTerceros.TercerosEmpleado = 1`).
- Employer contributions (520568/520570/520572) are posted per sub-cost center
  with `TercerosID` = **fund/entity** (SURA/Provenir/Colfondos/Comfenalco etc.),
  not per employee. Attribute them to the cost center, not to an employee.
- Each line has `SubCentroCostoID`. A vehicle center contains its assigned
  drivers' wages and the vehicle's employer contributions.
- **Master-data caveat:** `AdmTerceros.SubCentroCostoID` is not authoritative.
  In Nov 2026, 3 active employees (IDs 66830, 66852, 48787) had `SubCentroCostoID
  = NULL` in the master but their payroll lines were posted to cost center 9
  (`VEHICULOS`). `Cargo` is mostly empty (only one active record says
  `CONDUCTOR`), so classify drivers via **payroll lines posted to fleet cost
  centers**, not via `Cargo` or the employee master.
- Active headcount in `AdmTerceros` (employee=1, retired=0): 117; assigned to
  fleet centers in master: 23; distinct active employees in Nov 2026 fleet
  payroll: 26 (including the 3 with NULL master cost center).

### 3.4 Nom* tables behind Nómina (inventory only)

From `reports/DATABASE_TABLE_DECISION_SUMMARY.md`: `NomInfoDesprendiblesDevDed`
(534,558 rows), `NomLiquidaciones` (5,177), `NomNovedades` (5,308),
`NomNominaElectronica` (5,139), `NomDesprendibles` (1,198),
`NomInfoLiquidacionNomina` (638), `NomNovBonificaciones` (7,439),
`NomNovDecuentos` (10,753), `NomNovSaldos` (10,517). Tables such as
`NomHorasExtras`, `NomRegistroHoras`, `NomHistorialContratos` and `NomCargos`
exist but report 0 rows / are not readable through the BI login. The ledger is
the only currently accessible payroll fact source.

---

## 4. Transport cost accounts found in the database

All in `AdmCuentasPuc`, grouped by the observed 2026 fleet cost center usage:

| Category | PUC code | Account name | 2026 Jan–Nov fleet net COP |
|---|---:|---|---:|
| Driver payroll | 520506 | SUELDOS | 516,811,011 |
| | 520515 | HORAS EXTRAS | 118,849,709 |
| | 520527 | AUXILIO DE TRANSPORTE | 63,834,761 |
| | 520530/520533/520536/520539 | CESANTIAS / INTERESES / PRIMA / VACACIONES | 159,357,880 |
| | 520568/520570/520572 | ARL / PENSIONES / CAJAS | 137,879,708 |
| | 520548/520549 | BONIFICACION SALARIAL/NO SALARIAL | 27,169,371 |
| | other 5205xx | INCAPACIDADES, MOVILIZACION, INDEMNIZACIONES, DOTACIONES | ~10.04M |
| Fuel / lubricants | **529535** | COMBUSTIBLES Y LUBRICANTES | 288,513,163 |
| | 519535 | COMBUSTIBLE (legacy) | 235,125 |
| Tolls | **52559501** | PEAJES (under 525595 OTROS GTOS DE VIAJE) | 62,565,400 |
| Maintenance | **524540** | EQUIPO DE TRANSPORTE (under 5245 MANTENIMIENTO) | 284,972,316 |
| | 524505 | MAQUINARIA Y EQUIPO | 2,690,632 |
| | 514540 | MTO EQUIPO DE TRANSPORTE VEHICULOS (legacy) | 80,000 |
| Insurance / SOAT | **523040** | SEG DE VEHICULOS | 51,399,348 |
| | **523075** | SOAT | 13,886,600 |
| Depreciation | **526035** | DEPRECIA EQUIPO DE TRANSPORTE | 31,412,937 |
| Vehicle tax | **521540** | IMP DE VEHICULOS | 1,794,262 |
| Travel / meals / parking | **529560** | RESTAURATES Y HOSPEDAJE | 90,603,165 |
| | 529565 | PARQUEADEROS | 4,082,000 |
| | 519565 | PARQUEADEROS (legacy) | 43,704 |
| Loading / unloading | 52359501 | CARGUES Y DESCARGUES | 8,026,979 |
| Other observed | 513535, 519515, 529530, 539531, 510586, 529525, etc. | phones, supplies, non-deductible, first aid, cleaning | 6,055,295 |

Other PUC accounts exist but had **no fleet activity** in 2026 (e.g.
`522040 ARREND DE EQUIPO DE TRANSPORTE`, `523550 FLETES Y TRANSPORTES`,
`529545`-style taxi/bus accounts only apply if used). `529535` includes both
fuel and lubricants (sample lines show Terpel AND `SUMINISTRO DE LUBRICANTE`).
`524540` is not pure preventive maintenance: top 2026 lines include bodywork
repair, gearbox, engine parts, tires, traffic fines (`COMPARENDO`), and a
driving course (`CURSO CATEGORIA C`). Keep this in mind if splitting
maintenance vs. fines/training in a cost model.

---

## 5. Quantified fleet cost (all `CentroCostoID = 3`)

Filters: class 5 accounts, documents excluding `XY,AS,TS,YX,ISC,CIE`, net
`D - C`. 2026 is Jan 1 – Nov 30 (last posted month).

| Category | 2024 | 2025 | 2026 Jan–Nov | 2026 share |
|---|---:|---:|---:|---:|
| Payroll (5205xx) | 616,996,803 | 852,659,544 | 1,033,968,492 | 55.0% |
| Fuel / lubricants | 229,483,347 | 286,897,743 | 288,748,288 | 15.4% |
| Maintenance / repairs | 258,123,578 | 274,487,832 | 287,742,948 | 15.3% |
| Tolls | 28,212,400 | 38,710,000 | 62,565,400 | 3.3% |
| Travel / meals / lodging / parking | 76,532,427 | 91,958,700 | 94,728,869 | 5.0% |
| Insurance / SOAT | 24,127,849 | 50,371,242 | 65,285,948 | 3.5% |
| Depreciation | 0 | 16,046,604 | 31,412,937 | 1.7% |
| Loading / unloading | 507,827 | 64,240 | 8,026,979 | 0.4% |
| Vehicle tax | 1,022,020 | 1,166,757 | 1,794,262 | 0.1% |
| Other class 5 | 7,901,040 | 16,657,029 | 6,055,295 | 0.3% |
| **Total** | **1,242,907,291** | **1,629,019,691** | **1,880,329,418** | **100%** |

### 5.1 Per-vehicle 2026 Jan–Nov (COP)

`Other*` = total − payroll − fuel − tolls − maintenance − insurance/SOAT; it
contains travel/meals/parking, tax, depreciation, loading and unclassified.

| ID | Vehicle center | Payroll | Fuel/lub | Tolls | Maint. | Ins/SOAT | Other* | Total |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 9 | VEHICULOS (generic) | 119,061,872 | 0 | 519,200 | 2,761,360 | 0 | 34,584,996 | 156,927,428 |
| 11 | IBK 845 CAMION BLANCO CHEVROLET | 88,724,690 | 25,290,254 | 3,142,800 | 97,098,979 | 2,126,421 | 9,190,845 | 225,573,989 |
| 12 | VAG 535 CAMION DODGE ROJO | 15,241,630 | 0 | 0 | 0 | 0 | 0 | 15,241,630 |
| 13 | SZU 179 CAMION HIUNDAY | 72,945,146 | 27,232,693 | 5,923,900 | 36,372,207 | 888,400 | 11,114,792 | 154,477,138 |
| 19 | CHJ 596 TURBO MAZDA ROJA | 53,784,651 | 8,024,615 | 80,400 | 13,607,399 | 3,128,585 | 816,000 | 79,441,650 |
| 20 | TGK 228 TURBO FOTON BLANCA VIEJA | 11,318,985 | 0 | 0 | 0 | 0 | 0 | 11,318,985 |
| 21 | MOTOCARRO 369 ABD | 30,000 | 801,306 | 0 | 3,240,594 | 386,900 | 324,250 | 4,783,050 |
| 22 | THS 524 FOTON TURBO | 58,503,957 | 23,343,193 | 5,594,400 | 12,368,369 | 6,205,196 | 8,034,058 | 114,049,173 |
| 23 | MOTOC 667 ABD | 0 | 0 | 0 | 1,158,385 | 0 | 56,000 | 1,214,385 |
| 26 | THS 558 TURBO FOTON | 64,199,400 | 31,092,763 | 6,870,400 | 21,461,276 | 5,260,293 | 11,171,058 | 140,055,190 |
| 27 | GQZ 734 JAC | 87,483,492 | 27,407,983 | 6,740,900 | 10,431,931 | 6,109,587 | 9,943,421 | 148,117,314 |
| 28 | SYN 462 CHEVROLET NKR | 72,597,390 | 6,988,545 | 835,600 | 4,843,317 | 888,400 | 1,577,522 | 87,730,774 |
| 29 | GRK 036 WOLKSWAGWEN | 85,428,538 | 21,000,667 | 4,678,800 | 13,399,113 | 8,180,992 | 6,685,331 | 139,373,441 |
| 30 | TBO 292 TOYOTA | 13,254,252 | 5,832,644 | 37,800 | 7,516,280 | 1,121,400 | 403,058 | 28,165,434 |
| 31 | GRK 712 FOTON | 87,272,428 | 25,613,858 | 6,450,600 | 7,183,407 | 5,051,196 | 8,374,431 | 139,945,920 |
| 32 | THQ 643 MERCEDES | 93,546,922 | 46,193,703 | 10,562,100 | 33,917,342 | 10,100,179 | 23,066,043 | 217,386,289 |
| 33 | GRK 767 CAMION CHEVROLET | 80,667,065 | 18,802,794 | 4,749,000 | 11,239,888 | 7,599,609 | 8,724,537 | 131,782,893 |
| 35 | GRK 770 CHEVROLET FRR | 29,908,074 | 20,244,100 | 6,260,300 | 8,830,536 | 8,238,790 | 7,488,000 | 80,969,800 |
| 36 | THS 540 GENERAL MOTOR BLANCO ESTACAS | 0 | 879,170 | 119,200 | 2,312,565 | 0 | 464,000 | 3,774,935 |

Not in the 2026 matrix because they had no class-5 movement: `THP 075 TURBO JAC
BLANCA` (ID 14), `TGZ 666 TURBO JAC ROJA` (15), `NVP 780 CAMION` (16), `CQT 908
CAMION` (17) and `CAMION GGP 387 VENDIDA` (18); 24 fleet sub-centers are
defined, 19 had 2026 activity. Only 12 named plates + generic `VEHICULOS` (13
centers) had November 2026 payroll; several vehicles with only fuel/maintenance (e.g., TBO
292, THS 540, MOTOCARRO 369) have **no driver payroll cost in their own
center** — likely drivers posted under generic `VEHICULOS` or retired/missing
master assignment. This must be resolved before per-plate profitability.

### 5.2 Monthly fleet example (Nov 2026)

- Payroll: $102,970,810 across 26 active employees posted to fleet centers.
- Fuel/lubricants: $39,512,914; tolls: $6,374,300; maintenance: $40,020,268;
  insurance/SOAT: $11,949,388 (SOAT + one vehicle insurance policy).
- Monthly spikes are real: IBK 845 had $20.31M maintenance in Nov 2026 after
  $97.10M over 11 months; THQ 643 had $10.56M tolls and $46.19M fuel over 11
  months. A daily rate built from one month can be volatile; use 12-month
  rolling average for standard costing and actual monthly ledger for true cost.

---

## 6. Driver cost model

### 6.1 What the ledger provides per driver/month

For each employee (`TercerosID` with `TercerosEmpleado = 1`) posted to a fleet
cost center in the latest `NOO` movement:

- `520506 SUELDOS`: base salary actually accrued (may be prorated for days
  worked; e.g., Nov 2026 values include 1,850,905 and 2,100,905, plus partial
  amounts).
- `520515 HORAS EXTRAS`: overtime monetary amount actually accrued.
- `520527 AUXILIO DE TRANSPORTE`: transport allowance.
- `520548` / `520549`: non-salary / salary bonuses.
- `520530/520533/520536/520539` per employee: cesantías, interest, prima,
  vacation accrual.
- Employer contributions per cost center (not per employee): 520568 ARL,
  520570 pension, 520572 caja, plus occasional ICBF/SENA.

Nov 2026 example (fleet cost center 13, SZU 179): the one driver on November
payroll had 520506 = $2,100,905, 520515 = $647,779, 520527 = $249,095. Vehicle
payroll total for SZU 179 was $4,205,361 (driver wages plus employer
contributions/benefits).

### 6.2 Validation of the 1.5 adjustment factor

Fleet payroll Jan–Nov 2026:

- Core gross = `520506 + 520515 + 520527` = **$699,495,481**
- Total payroll cost = all `5205xx` at fleet centers = **$1,033,968,492**
- Actual loading ratio = **1.478×** (monthly range 1.42–1.56; bonuses/absences
  move the ratio; e.g., Nov 2026 fleet total $102,970,810 ÷ core gross
  $70,659,169 = 1.457×).
- Applying **1.5× to core gross** gives $1,049,243,222 — $15.3M above actual
  (1.5% conservative). Applying 1.5× to gross **without** auxilio transport
  ($635,660,720) would give only $953.5M and understate actual cost by ~8%.
  **Conclusion:** apply 1.5× to `(base salary + overtime + auxilio de
  transporte)` for a standard loaded driver cost; do **not** apply 1.5× again
  on top of actual ledger payroll totals (benefits/contributions are already
  posted there).

Overtime note: the ledger stores only COP amount in 520515, not hour quantity.
`NomHorasExtras` / `NomRegistroHoras` / `NomNovedades` are the likely source
for hours worked/hours extra, but are not granted to the BI login. If the
business also means "pay each extra hour at 1.5×", that 1.5 is the overtime
surcharge and must not be confused with the 1.5 cost-loading factor; use the
ledger's monetary 520515 for actuals, and only derive hours × hourly rate ×
surcharge when the payroll module provides the hour count.

### 6.3 Proposed daily driver cost formula

For each driver assigned to a vehicle in a month:

```text
driver_core_monthly  = 520506 + 520515 + 520527   (+ optional 520548/520549 if in scope)
driver_loaded_monthly = driver_core_monthly × 1.5  (standard cost)
driver_loaded_daily   = driver_loaded_monthly / 30  (Colombian labor-day convention)
```

- For actual historical cost, use actual ledger total payroll by cost center
  (`5205xx` D−C) instead of the formula; use the formula for forward-looking
  cost per day / per trip / per route when only salary + overtime + allowance
  inputs are available.
- If a driver leaves mid-month or has absences, use actual `520506` (prorated)
  and actual `520515` from the `NOO` entry; dividing by 30 keeps the daily rate
  consistent with the salary convention. If allocating calendar days, use
  days-in-month; state the convention in the report.
- Group by `SubCentroCostoID`: sum drivers assigned to the plate's center,
  including the generic `VEHICULOS` center when an employee master has NULL
  cost center. Do not rely on `AdmTerceros.SubCentroCostoID` or `Cargo`.

Example (Nov 2026, IBK 845):
- Drivers 39484 + 46168 core gross = $5,508,338; ×1.5 = $8,262,507;
  ÷30 = **$275,417/day** standard.
- Actual IBK 845 Nov payroll ledger total = $8,115,958; ÷30 = **$270,532/day**
  actual (formula +1.8% conservative).

---

## 7. Proposed daily vehicle cost model

For each plate and month:

```text
vehicle_monthly = 529535 + 519535                 # fuel + lubricants
                + 52559501                        # tolls
                + 524540 + 514540 + 524505        # maintenance/repairs
                + 523040 + 523075                 # vehicle insurance + SOAT
                + 526035                          # depreciation
                + 521540                          # vehicle tax
                + 529560 + 529565 + 519565        # travel/meals/lodging/parking
                + 52359501                        # loading/unloading
                + other class-5 accounts assigned to the plate

vehicle_daily = vehicle_monthly / days_in_month   # or /30 for labor-aligned model
total_transport_daily = driver_loaded_daily_for_plate + vehicle_daily
```

- Use signed net `D − C` per PUC account; e.g., 52559501 had $1,415,100 of
  credits in 2026 that reduce toll expense.
- Use the ledger's actual cost-center assignment; fuel/tolls/maintenance lines
  carry the plate cost center directly (sample descriptions include the plate
  and invoice: `THQ643 13 AL 27 DE NOVIEMBRE`, `GQZ734 PEAJE LABERINTO
  04-11-2026`, `IBK845 FC-E 1068 REPARACION DE CARROCERIA`).
- For standard daily rates, use a 12-month rolling average of each plate's
  vehicle costs (especially maintenance and insurance) and refresh monthly;
  insurance/SOAT and depreciation are periodic, so monthly cash-basis cost is
  lumpy. Depreciation was posted once in July 2026 ($31.41M fleet).
- Avoid double counting: if using actual ledger payroll, do not multiply by
  1.5 again; if using standard driver formula, do not add ledger 5205xx again.
  Same for vehicle costs: if deriving daily rates from ledger, don't additionally
  add the same PUC accounts.

---

## 8. Data gaps, access limits, and next steps

1. **BI login lacks SELECT on `Nom*` and `Veh*`** (error 229 on
   `NomLiquidaciones`, `NomInfoDesprendiblesDevDed`, `NomInfoLiquidacionNomina`,
   `VehGastos`, `VehVehiculos`, etc.). If hour counts, days worked, novelties,
   vehicle master (plate, capacity, model) or driver contracts are needed,
   request read grants to a minimum set:
   `NomLiquidaciones`, `NomInfoLiquidacionNomina`, `NomInfoDesprendiblesDevDed`,
   `NomNovedades`, `NomHorasExtras`/`NomRegistroHoras`, `NomCargos`,
   `VehVehiculos`, `VehConductores`, `VehGastos`, `VehCombustible`,
   `VehNomina`. `J3System01` is inaccessible to this login entirely.
2. **No 520569 salud** in payroll ledger — confirm accounting treatment
   before statutory cost breakdown.
3. **Driver/plate mapping gaps:** 3 active Nov 2026 drivers have NULL master
   vehicle center; several vehicles with expenses have no driver payroll in
   their center; multiple retired/old plates remain in the chart. Use monthly
   payroll lines grouped by cost center; produce a reconciliation report of
   drivers/plates with missing or generic assignments.
4. **Maintenance contaminations:** 524540 contains fines (`COMPARENDO`),
   training (`CURSO CATEGORIA C`), and possibly other non-maintenance items.
   If the model needs clean maintenance, classify by
   `MovimientoDetalleDetalle` keywords or create separate PUC subaccounts.
5. **Fuel includes lubricants:** 529535 combines both; if per-km fuel efficiency
   is required, split by text/vendor (Terpel vs lubricant vendors).
6. **Generic VEHICULOS center** (ID 9) carries $119.06M payroll plus $31.41M
   depreciation and smaller costs in 2026; it must be allocated explicitly
   (likely drivers/overhead not tied to a plate) rather than silently dropped.
7. **Branch Sika centers** (IDs 34/37) are not fleet centers; if branch delivery
   costs are in scope later, include them separately.

---

## 9. Reproducible query patterns

Fleet expense by month / category:

```sql
SELECT YEAR(m.MovimientoFecha) AS yr,
       p.CuentasPucCodigo AS cod,
       p.CuentasPucNombre AS cuenta,
       SUM(CASE WHEN det.MovimientoDetalleTipo='D'
                THEN det.MovimientoDetalleValor
                ELSE -det.MovimientoDetalleValor END) AS neto
FROM J3System.dbo.ConMovimiento m
JOIN J3System.dbo.ConMovimientoDetalle det ON det.MovimientoID = m.MovimientoID
JOIN J3System.dbo.AdmDocumentos dc ON dc.DocumentosID = m.DocumentosID
JOIN J3System.dbo.AdmCuentasPuc p ON p.CuentasPucID = det.CuentasPucID
JOIN J3System.dbo.AdmSubCentroCosto s ON s.SubCentroCostoID = det.SubCentroCostoID
WHERE s.CentroCostoID = 3
  AND dc.DocumentosCodigo NOT IN ('XY','AS','TS','YX','ISC','CIE')
  AND p.CuentasPucCodigo LIKE '5%'
  AND m.MovimientoFecha >= '2026-01-01'
  AND m.MovimientoFecha < '2026-12-01'
GROUP BY YEAR(m.MovimientoFecha), p.CuentasPucCodigo, p.CuentasPucNombre
ORDER BY yr, cod;
```

Driver monthly detail (use `DocumentosID = 4` / `NOO`, latest movement or by
date; filter `s.CentroCostoID=3` and `TercerosEmpleado=1`):

```sql
SELECT det.TercerosID, t.TercerosNombres, s.SubCentroCostoNombre,
       SUM(CASE WHEN p.CuentasPucCodigo='520506'
                 AND det.MovimientoDetalleTipo='D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS sueldo,
       SUM(CASE WHEN p.CuentasPucCodigo='520515'
                 AND det.MovimientoDetalleTipo='D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS horas_extras,
       SUM(CASE WHEN p.CuentasPucCodigo='520527'
                 AND det.MovimientoDetalleTipo='D'
                THEN det.MovimientoDetalleValor ELSE 0 END) AS auxilio
FROM J3System.dbo.ConMovimientoDetalle det
JOIN J3System.dbo.ConMovimiento m ON m.MovimientoID = det.MovimientoID
JOIN J3System.dbo.AdmCuentasPuc p ON p.CuentasPucID = det.CuentasPucID
JOIN J3System.dbo.AdmSubCentroCosto s ON s.SubCentroCostoID = det.SubCentroCostoID
JOIN J3System.dbo.AdmTerceros t ON t.TercerosID = det.TercerosID
WHERE m.DocumentosID = 4
  AND m.MovimientoFecha BETWEEN '2026-11-01' AND '2026-11-30'
  AND s.CentroCostoID = 3
  AND t.TercerosEmpleado = 1
GROUP BY det.TercerosID, t.TercerosNombres, s.SubCentroCostoNombre;
```

*(All figures above were queried live on 2026-12-15 against J3System with the
readonly BI login; 2026 covers Jan–Nov because December payroll is not posted
yet.)*
