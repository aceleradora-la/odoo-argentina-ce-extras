# Reportes Financieros Interactivos (Community)

Reportes contables estilo Enterprise para **Odoo 19 Community**, en pantalla
(componente OWL) en vez de exportar siempre a PDF:

- **Libro mayor de la empresa** (partner ledger): agrupado por contacto
  (con CUIT), columnas Diario / Cuenta / Fechas / Conciliación / Deber /
  Haber / Moneda del importe / Balance.
- **Libro mayor** (general ledger): agrupado por cuenta contable, con saldo
  inicial (las cuentas de resultado arrancan en el ejercicio fiscal).
- **Cuenta por cobrar vencida** y **Cuenta por pagar vencida**: antigüedad
  de saldos con tramos configurables (A la fecha / 1-30 / 31-60 / 61-90 /
  91-120 / Antiguos), según fecha límite o fecha de factura, a cualquier
  fecha de corte (reconstruye el residual con las conciliaciones parciales).
- **Hoja de balance**: misma mecánica que el Estado de resultados pero con
  saldos acumulados; la estructura AR precargada trae Activo / Pasivo /
  Patrimonio neto, con el resultado del ejercicio y los no asignados de
  años anteriores calculados desde las cuentas de resultado por ejercicio
  fiscal (cada línea configura su modo de saldo y su signo).
- **Estado de resultados**: estructura de líneas configurable (Configuración
  → Estructuras Estado de Resultados: secciones por prefijos de cuenta y
  líneas fórmula tipo `VN + CV`, con una estructura AR precargada),
  comparación con N períodos anteriores / mismo período años anteriores /
  fechas personalizadas (orden asc/desc), y subcolumnas por **cuenta
  analítica** dentro de cada período (más el total de las cuentas elegidas,
  leyendo `analytic_distribution`). Para comparaciones largas con
  analíticas, el export recomendado es Excel (el PDF apaisado puede quedar
  angosto). Nota: al mezclar compañías con monedas distintas los importes
  se suman en la moneda de cada compañía.

En los reportes estructurados (Estado de resultados y Hoja de balance) cada
línea tiene además un **nivel** (0 = título o total principal, 1 = sección,
2-3 = subsecciones con sangría) y existe el tipo **Título** para encabezados
sin importes. Los importes se muestran sin símbolo de moneda (se indica una
vez en la barra) y, al comparar períodos, se puede sumar una columna de
**variación %** contra el período anterior.

### Porcentajes y estructuras por empresa

- **Tipo de valor** en las líneas fórmula: *Importe*, *Porcentaje* o
  *Número*. Como en Enterprise, un porcentaje incluye el `* 100`:
  `GOP / ING * 100`. Si el divisor es cero, la celda queda vacía. La columna
  de variación % no se calcula sobre líneas de porcentaje.
- Las fórmulas pueden usar líneas que están **arriba o abajo**, así un total
  puede encabezar su sección. Una referencia circular o un código
  inexistente dejan la celda vacía.
- **Empresas** en la estructura: cada empresa abre por defecto la asignada a
  ella o a su empresa superior más cercana; si no hay, una sin empresas
  asignadas (entre varias, la primera de la lista). Cuando la empresa tiene
  más de una disponible, la barra del reporte permite elegir.
- Una cuenta puede estar en dos líneas solo si usan distinto **Saldo** (por
  ejemplo, resultado del ejercicio y no asignados en la Hoja de balance).
  Entre líneas con el mismo saldo, la toma la primera.

### Cambio de empresas

Si se cambian las empresas marcadas con el reporte abierto, al recargar se
actualiza con las nuevas y conserva el resto de los filtros. Se quitan las
cuentas analíticas de empresas desmarcadas y, si el reporte elegido no está
disponible para la empresa activa, se abre el que le corresponde.

### Detalle y vuelta al reporte

Al hacer clic en un importe, la lista de apuntes muestra **Balance** (Debe y
Haber quedan como columnas opcionales). Al volver por la ruta de navegación,
el reporte conserva filtros, filas desplegadas, buscador, columnas ocultas y
posición. Se recuerda por pestaña, mientras el reporte temporal exista en el
servidor. Entrar desde el menú abre el reporte como se dejó la última vez
(ver *Filtros recordados*).

### Año a la fecha

La comparación **Año a la fecha** muestra todos los períodos del ejercicio
fiscal hasta el elegido: con un mes, mes a mes desde que empezó el ejercicio;
con un trimestre, trimestre a trimestre. Es como abre el Estado de resultados
(en orden ascendente y con el Total, que ahí es el acumulado del año). La
Hoja de balance abre sin comparación.

### Filtros recordados

Cada reporte recuerda, por usuario y por empresa activa, lo que se dejó
elegido: comparación, orden, variación, % sobre ventas, total de períodos,
estructura, cuentas analíticas, asientos registrados o todos, tipo de cuenta,
sin conciliar, antigüedad y, en los libros mayores y los vencidos, las
columnas ocultas. La próxima vez que se entra desde el menú abre así.

Las fechas se recuerdan por **tipo de período**: si se dejó un mes, un
trimestre o un año, abre el vigente. Las fechas personalizadas (del período o
de la comparación) y el texto del buscador no se recuerdan. Los reportes de
vencidos abren siempre a hoy. *Restablecer filtros*, en las opciones de la
barra, olvida lo recordado para ese reporte.

### Total de los períodos

En el Estado de resultados, al comparar **períodos anteriores** o el **año a
la fecha**, se agrega al final el grupo *Total*, que suma los períodos mostrados (con subcolumnas
analíticas, una por cuenta y su total). Los porcentajes del Total se calculan
sobre los importes sumados. Se oculta desde el menú de comparación. No aplica
a la Hoja de balance ni a las otras comparaciones.

### % sobre ventas

En la estructura, **Base del % sobre ventas** indica el código de la línea
que vale 100 %. El reporte agrega por período la columna *% s/ventas* para
cada línea y cuenta, también en PDF y Excel. Se oculta desde las opciones de
la barra. Los gastos, que se muestran en negativo, dan porcentajes negativos.
Con subcolumnas analíticas se calcula sobre el Total del período.

La estructura AR incluida sigue el plan argentino de Odoo: costo `5.1`,
comerciales `5.2`, administrativos `5.3`, impuestos `5.4` y `5.5`,
financieros `5.6`. Al actualizar a 2.10.0 se corrige sola únicamente si no
fue modificada y alguna empresa usa esa numeración.

## Características

- Pantalla interactiva: encabezado y primera columna fijos, filas
  desplegables por grupo (carga lazy de apuntes), Desplegar/Plegar todo,
  buscador, mostrar/ocultar columnas.
- Filtros en vivo sin recargar: fechas, asientos registrados/todos, tipo de
  cuenta (libro mayor de la empresa), tramo de días y base de antigüedad
  (vencidas).
- Banner "Hay asientos contables sin registrar" cuando hay borradores en el
  período, como en Enterprise.
- Export **PDF** (QWeb apaisado) y **Excel** (xlsxwriter) opcionales, con o
  sin detalle de apuntes ("Detalle en PDF/Excel"), siempre desde la misma
  fuente de datos que la pantalla.
- Solo APIs de Community: `ir.actions.client` + OWL, `qweb-pdf`,
  `http.Controller` + `xlsxwriter`. Sin `account.report` (Enterprise).

## Requisitos

- Odoo 19 Community (`account`, `web`).
- `pip install xlsxwriter` (Excel).
- `wkhtmltopdf` (PDF).

## Uso

Contabilidad → Reportes: cada reporte abre un formulario de selección
(fechas, compañía, opciones) y "Ver Reporte" abre la pantalla interactiva.
Los menús requieren el grupo *Solo lectura contable* o superior.
