# Held-out Spanish BI paraphrases mapped to the stored training question they should retrieve.
PARAPHRASES = [
    ("cuanto vendimos ayer", "Ventas de los últimos 30 días"),
    ("cuanto vendimos este mes", "Ventas mensuales del año actual"),
    (
        "top 10 productos que mas se venden este año por plata",
        "Top 10 productos más vendidos por facturación este año",
    ),
    (
        "los 10 productos mas vendidos por unidades",
        "Productos más vendidos por cantidad",
    ),
    ("principales clientes que mas facturan", "Top 10 clientes con mayor facturación"),
    (
        "mejores vendedores por cantidad de ventas",
        "Top vendedores por número de transacciones",
    ),
    ("que categorias venden mas", "Categorías con mayor facturación"),
    ("proveedores que mas venden", "Top proveedores por ventas"),
    ("en que ciudades se factura mas", "Ciudades con mayor facturación"),
    ("ventas por cada mes del año actual", "Ventas mensuales del año actual"),
    (
        "comparar ventas de este año con el anterior",
        "Comparación de ventas año contra año",
    ),
    ("ventas de los ultimos treinta dias", "Ventas de los últimos 30 días"),
    ("ventas por trimestres", "Ventas por trimestre"),
    ("promedio diario de ventas por mes", "Promedio de ventas diarias por mes"),
    (
        "que dia de la semana se vende mas",
        "Días de la semana con mayor volumen de ventas",
    ),
    ("ventas del sika center en el año", "Ventas del Sika Center este año"),
    (
        "productos menos vendidos en sika center",
        "dame una lista de los productos menos vendidos en el sika center",
    ),
    ("ventas de sika en la bodega flo", "ventas de sika en flo"),
    ("ventas por almacen de sika", "ventas de sika por almacen"),
    ("ventas de calle 5 durante este año", "Ventas de Calle 5 este año"),
    ("subcategorias de cemento gris", "Subcategorías dentro de CEMENTO GRIS"),
    ("productos mas vendidos de la marca sika", "Productos de SIKA más vendidos"),
    ("comparar ventas cemex vs acesco", "Comparación de ventas entre CEMEX y ACESCO"),
    (
        "participacion de mercado por categoria",
        "Participación de mercado por categoría",
    ),
    ("productos de hierro mas rentables", "Top productos de HIERRO por rentabilidad"),
    ("margen de utilidad por categoria", "Margen de ganancia por categoría"),
    (
        "productos que ganan menos del 10 por ciento",
        "Productos con margen menor al 10%",
    ),
    ("clientes que dejan mas ganancia", "Clientes más rentables por ganancia"),
    (
        "comparativa volumen y valor por vendedor",
        "Análisis de volumen vs valor por vendedor",
    ),
    ("vendedores destacados del mes", "Vendedores con mejor desempeño este mes"),
    ("cuanto se vendio de cemex en 2025", "Ventas de productos CEMEX en 2025"),
    ("marcas que dejan mas ganancia", "Las marcas más rentables por ganancia total"),
    (
        "que productos acesco se venden mas este año",
        "Productos ACESCO más vendidos este año",
    ),
    (
        "productos de euroceramica que estan en inventario vendido",
        "Productos EUROCERAMICA en inventario vendido",
    ),
    (
        "que productos vende carlos efrey pascuas",
        "Ventas del vendedor CARLOS EFREY PASCUAS",
    ),
    ("que compra ferreteria magreth", "Compras de FERRETERIA MAGRETH S A S"),
    (
        "historial de compras de fredi trujillo",
        "Historial de compras de FREDI TRUJILLO CULMA",
    ),
    (
        "como se han vendido los amarres para teja",
        "Historial de ventas de AMARRES PARA TEJA",
    ),
    ("comparacion de ventas entre credito y contado", "Ventas a crédito vs contado"),
    ("ventas por departamento del huila", "Ventas por departamento en el Huila"),
    ("que productos tienen mas iva", "Productos con mayor IVA aplicado"),
    ("analisis del iva segun la tarifa", "Análisis de IVA por tasa"),
    (
        "segmentacion de clientes segun volumen de compras",
        "Segmentación de clientes por volumen de compra",
    ),
    (
        "clientes mas importantes por facturacion este mes",
        "Dame los clientes top por facturación este mes",
    ),
    (
        "productos con poca rotacion en los ultimos 90 dias",
        "Productos de baja rotación en los últimos 90 días",
    ),
    (
        "temporada de ventas por mes en dos años",
        "Patrón estacional de ventas por mes en los últimos 24 meses",
    ),
    ("ventas por bodega en j3system", "Ventas agrupadas por bodega en J3System"),
    (
        "de que almacen salio cada factura en j3",
        "¿De qué bodega salió cada factura en J3System?",
    ),
    (
        "codigos de almacen con nombre por venta",
        "Códigos de almacén Almancen por venta con nombre",
    ),
    (
        "conversion de cotizaciones a facturas por vendedor en j3system",
        "Tasa de conversión de cotizaciones a factura por vendedor en J3System",
    ),
    (
        "productos con inventario critico y alta rotacion en j3",
        "SKUs con inventario crítico y alta rotación en J3System",
    ),
    ("otif de entregas por bodega j3system", "OTIF de entregas por bodega en J3System"),
    (
        "devoluciones erp vs banco de datos por categoria",
        "Conciliación de devoluciones ERP vs banco_datos por categoría",
    ),
    (
        "aceptacion de factura electronica dian por tipo de documento",
        "Tasa de aceptación de factura electrónica DIAN por tipo de documento",
    ),
    (
        "pyg contable por clase puc en j3system",
        "PyG contable por clase PUC (ingresos, gastos, costos) en J3System",
    ),
    (
        "ventas del vendedor yuli alejandra higuera",
        "Productos vendidos por YULI ALEJANDRA HIGUERA",
    ),
    ("productos de zinc por mes", "Ventas de productos ZINC por mes"),
    ("ventas totales de pavco cada mes", "Ventas totales de PAVCO por mes"),
    (
        "productos de cemento gris mas vendidos por proveedor",
        "Análisis de ventas de CEMENTO GRIS por proveedor",
    ),
    (
        "ventas mensuales del cemento cemex 50 kilos",
        "Ventas mensuales de CEMENTO GRIS USO GENERAL CEMEX 50KG",
    ),
    (
        "productos de pavco o euroceramica ventas",
        "Ventas de productos PAVCO o EUROCERAMICA",
    ),
    ("rentabilidad por marca y proveedor", "Margen por marca o proveedor"),
    ("ventas por dia de la semana ordenadas", "Ventas por día de la semana en orden"),
    ("ventas por ciudad y departamento", "Ventas por departamento y ciudad"),
    ("ventas por documento en sika", "ventas de sika por documento"),
    (
        "top productos por utilidad de hierro",
        "Top productos de HIERRO por rentabilidad",
    ),
    (
        "productos con margen inferior al diez por ciento",
        "Productos con margen menor al 10%",
    ),
    (
        "marcas mas rentables por utilidad total",
        "Las marcas más rentables por ganancia total",
    ),
]
