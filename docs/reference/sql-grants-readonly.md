# SQL read grants — least-privilege inventory

Sizing for issue #66: which objects the application actually queries, so the BI login
can be a `SELECT`-only role instead of `sysadmin`.

## Method

1. Static scan of every SQL-bearing string in `src/**/*.py`, `scripts/**/*.py` and
   `data/sql/*.sql` (543 units across 71 files).
2. Every candidate name validated against `sys.objects` in both databases, so aliases and
   CTE names drop out.
3. Table names built at runtime (`qualified_sb_table("banco_cartera", …)`,
   `Config.DB_TABLE`) caught by a second pass over all string literals in the same files.
4. The five SmartBusiness views that the app queries were expanded into the J3System
   objects they read — **cross-database views do not chain ownership**, so the base
   objects need their own grants.
5. Cross-checked against `sys.dm_db_index_usage_stats`: SmartBusiness has exactly three
   objects with reads since the last restart (`banco_datos`, `banco_cartera`,
   `productos_adicional`), consistent with the scan.

Result: **10 objects in `SmartBusiness`, 39 in `J3System`** — out of 26 and 1,172 catalog
objects respectively.

## `SmartBusiness` (10)

| Object | Kind | Used by |
|---|---|---|
| `dbo.banco_datos` | table | every BI query (sales lines, manager report, assistant, freight) |
| `dbo.banco_cartera` | table | cartera aging, invoice summary |
| `dbo.productos_adicional` | table | product enrichment |
| `dbo.presupuesto_vendedores` | table | manager report budget comparison |
| `dbo.presupuesto_lineas` | table | budget generation script (read + write) |
| `dbo.clientes` | view → J3 | customer lookup |
| `dbo.productos` | view → J3 | product lookup |
| `dbo.vendedores` | view → J3 | seller lookup |
| `dbo.precios` | view → J3 | price lookup (quotes) |
| `dbo.v_banco_facturas` | view → J3 | invoice summary, credit notes |

## `J3System` (39)

Queried directly by the app:

```
AdmArticulos, AdmLineas, AdmGrupos, AdmFamiliasGrupos, AdmBarras, AdmMedidas,
AdmPrecios, AdmTarifas, AdmAlmacen, AdmCiudad, AdmDepartamento, AdmTerceros,
AdmVendedor, AdmDocumentos, AdmProveedorArt, AdmSubCentroCosto, AdmCuentasPuc,
AdmTiposNegocio, HistoriaAdmArticulos, InvVentas, InvVentasDetalle,
InvVentasTotales, InvImpresionFactura, InvExistencias, InvDetalleExistencias,
InvCotizaCab, InvHistoricoEntregas, InvDatosCodigo, InvEstadoFacturaElectronica,
InvDevolucionVentas, InvDevolucionVentasDetalle, ConMovimiento, ConMovimientoDetalle,
CarCarteraCliente, VCarCarteraCliente
```

Required only because the SmartBusiness views above read them:

```
VInvVentas, VInvVentasDetalle, VInvDevolucionVentas, VInvDevolucionVentasDetalle
```

(`VInv*` are views in `J3System`; within one database ownership chaining covers their base
tables, so granting the view is enough.)

## Deliberately excluded

| Not granted | Why |
|---|---|
| `dbo.ventas_semestre_cliente_x_items` (procedure) | never invoked — no `EXEC` of user procedures anywhere in `src/` |
| 12 other SmartBusiness views (`v_banco_datos`, `inventarios`, `v_productos_ecommerce`, …) | not referenced by app SQL |
| 3 unused SmartBusiness tables (`presupuesto_*_copy1/2`) | snapshot leftovers |
| 1,133 other `J3System` objects | not referenced |
| linked servers / `OPENQUERY` / `OPENROWSET` | not used; cross-database access is plain three-part names |
| `affinity_co_occurrence` | writer table that does not exist in production |

## Grant script

```sql
-- ==== SmartBusiness ====
USE [SmartBusiness];
IF DATABASE_PRINCIPAL_ID(N'bi_reader') IS NULL
    CREATE ROLE [bi_reader] AUTHORIZATION [dbo];
GRANT SELECT ON [dbo].[banco_datos]            TO [bi_reader];
GRANT SELECT ON [dbo].[banco_cartera]          TO [bi_reader];
GRANT SELECT ON [dbo].[productos_adicional]    TO [bi_reader];
GRANT SELECT ON [dbo].[presupuesto_vendedores] TO [bi_reader];
GRANT SELECT ON [dbo].[presupuesto_lineas]     TO [bi_reader];
GRANT SELECT ON [dbo].[clientes]               TO [bi_reader];
GRANT SELECT ON [dbo].[productos]              TO [bi_reader];
GRANT SELECT ON [dbo].[vendedores]             TO [bi_reader];
GRANT SELECT ON [dbo].[precios]                TO [bi_reader];
GRANT SELECT ON [dbo].[v_banco_facturas]       TO [bi_reader];

-- ==== J3System ====
USE [J3System];
IF DATABASE_PRINCIPAL_ID(N'bi_reader') IS NULL
    CREATE ROLE [bi_reader] AUTHORIZATION [dbo];
GRANT SELECT ON [dbo].[AdmArticulos]                   TO [bi_reader];
GRANT SELECT ON [dbo].[AdmLineas]                      TO [bi_reader];
GRANT SELECT ON [dbo].[AdmGrupos]                      TO [bi_reader];
GRANT SELECT ON [dbo].[AdmFamiliasGrupos]              TO [bi_reader];
GRANT SELECT ON [dbo].[AdmBarras]                      TO [bi_reader];
GRANT SELECT ON [dbo].[AdmMedidas]                     TO [bi_reader];
GRANT SELECT ON [dbo].[AdmPrecios]                     TO [bi_reader];
GRANT SELECT ON [dbo].[AdmTarifas]                     TO [bi_reader];
GRANT SELECT ON [dbo].[AdmAlmacen]                     TO [bi_reader];
GRANT SELECT ON [dbo].[AdmCiudad]                      TO [bi_reader];
GRANT SELECT ON [dbo].[AdmDepartamento]                TO [bi_reader];
GRANT SELECT ON [dbo].[AdmTerceros]                    TO [bi_reader];
GRANT SELECT ON [dbo].[AdmVendedor]                    TO [bi_reader];
GRANT SELECT ON [dbo].[AdmDocumentos]                  TO [bi_reader];
GRANT SELECT ON [dbo].[AdmProveedorArt]                TO [bi_reader];
GRANT SELECT ON [dbo].[AdmSubCentroCosto]              TO [bi_reader];
GRANT SELECT ON [dbo].[AdmCuentasPuc]                  TO [bi_reader];
GRANT SELECT ON [dbo].[AdmTiposNegocio]                TO [bi_reader];
GRANT SELECT ON [dbo].[HistoriaAdmArticulos]           TO [bi_reader];
GRANT SELECT ON [dbo].[InvVentas]                      TO [bi_reader];
GRANT SELECT ON [dbo].[InvVentasDetalle]               TO [bi_reader];
GRANT SELECT ON [dbo].[InvVentasTotales]               TO [bi_reader];
GRANT SELECT ON [dbo].[InvImpresionFactura]            TO [bi_reader];
GRANT SELECT ON [dbo].[InvExistencias]                 TO [bi_reader];
GRANT SELECT ON [dbo].[InvDetalleExistencias]          TO [bi_reader];
GRANT SELECT ON [dbo].[InvCotizaCab]                   TO [bi_reader];
GRANT SELECT ON [dbo].[InvHistoricoEntregas]           TO [bi_reader];
GRANT SELECT ON [dbo].[InvDatosCodigo]                 TO [bi_reader];
GRANT SELECT ON [dbo].[InvEstadoFacturaElectronica]    TO [bi_reader];
GRANT SELECT ON [dbo].[InvDevolucionVentas]            TO [bi_reader];
GRANT SELECT ON [dbo].[InvDevolucionVentasDetalle]     TO [bi_reader];
GRANT SELECT ON [dbo].[ConMovimiento]                  TO [bi_reader];
GRANT SELECT ON [dbo].[ConMovimientoDetalle]           TO [bi_reader];
GRANT SELECT ON [dbo].[CarCarteraCliente]              TO [bi_reader];
GRANT SELECT ON [dbo].[VCarCarteraCliente]             TO [bi_reader];
GRANT SELECT ON [dbo].[VInvVentas]                     TO [bi_reader];
GRANT SELECT ON [dbo].[VInvVentasDetalle]              TO [bi_reader];
GRANT SELECT ON [dbo].[VInvDevolucionVentas]           TO [bi_reader];
GRANT SELECT ON [dbo].[VInvDevolucionVentasDetalle]    TO [bi_reader];

-- ==== map the login (do this with the rotated credential, see SECURITY.md) ====
USE [master];
CREATE LOGIN [<bi_login>] WITH PASSWORD = N'<new-secret>', CHECK_POLICY = ON;
ALTER SERVER ROLE [sysadmin] DROP MEMBER [<bi_login>];   -- must not be admin
USE [SmartBusiness];
CREATE USER [<bi_login>] FOR LOGIN [<bi_login>];
ALTER ROLE [bi_reader] ADD MEMBER [<bi_login>];
USE [J3System];
CREATE USER [<bi_login>] FOR LOGIN [<bi_login>];
ALTER ROLE [bi_reader] ADD MEMBER [<bi_login>];
```

## Verify

```sql
USE [SmartBusiness];
EXECUTE AS USER = N'<bi_login>';
SELECT HAS_PERMS_BY_NAME('dbo.banco_datos', 'OBJECT', 'SELECT') AS can_read_sales;
SELECT HAS_PERMS_BY_NAME('dbo.banco_datos', 'OBJECT', 'INSERT') AS can_write_sales;  -- 0
REVERT;

USE [J3System];
EXECUTE AS USER = N'<bi_login>';
SELECT HAS_PERMS_BY_NAME('dbo.InvVentas', 'OBJECT', 'SELECT') AS can_read_j3;        -- 1
REVERT;
```

Then run the app and the report CLIs; anything that fails with "permission denied" names a
missing object, and the grant set is adjusted by exactly that object.

## Write paths are not covered here

These run as an **ops writer account**, not the BI login:

| Script | Writes |
|---|---|
| `scripts/utils/generate_presupuesto_2026.py` (`--apply`) | `presupuesto_vendedores`, `presupuesto_lineas` (`INSERT`/`DELETE`) |
| `scripts/analysis/refresh_affinity_mart.py` | `affinity_co_occurrence` (absent in production) |
| MCP server with `ALLOW_WRITE=1` | arbitrary — keep that account separate, or leave the gate closed |

The application itself performs no `INSERT`/`UPDATE`/`DELETE`/`MERGE` against MSSQL:
`src/apps/`, `src/api.py`, `src/depotru_tools/` and `src/modules/` contain no write
statements, and the assistant path is read-only by design.
