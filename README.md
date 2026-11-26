# Odoo Argentina CE Extras

Repositorio de módulos adicionales para Odoo Community Edition - Localización Argentina

## Estructura del repositorio

Este repositorio sigue la misma estructura que `odoo-argentina-ee`, con ramas por versión:
- `17.0` - Módulos para Odoo Community 17.0
- `18.0` - Módulos para Odoo Community 18.0
- `main` - Rama principal (sin módulos, solo documentación)

## Módulos disponibles

### l10n_ar_import_bill_ce

Módulo para importar facturas desde archivos Excel exportados desde ARCA/AFIP, adaptado para Odoo Community Edition.

**Versiones disponibles:**
- Odoo 17.0 Community: rama `17.0`
- Odoo 18.0 Community: rama `18.0`

Ver la documentación en [l10n_ar_import_bill_ce/README.rst](l10n_ar_import_bill_ce/README.rst)

### l10n_ar_afipws_fe_fce_transmission

Módulo de extensión para `l10n_ar_afipws_fe` que permite elegir el modo de transmisión (SCA/ADC) para Facturas de Crédito Electrónica (FCE) de forma individual por factura, en lugar de usar solo la configuración general.

**Versiones disponibles:**
- Odoo 18.0 Community: rama `18.0`

**Características:**
- Campo en la factura para seleccionar SCA o ADC
- Prioriza el valor de la factura sobre la configuración general
- Visible solo para facturas de crédito electrónica (FCE)

### l10n_ar_afipws_fe_resilience

Extensión de `l10n_ar_afipws_fe` para cuando ARCA no responde: las facturas se pueden abrir igual (se usa la numeración local en lugar de consultar el último comprobante) y los botones del diario y la validación muestran un aviso claro en lugar de un traceback.

**Versiones disponibles:**
- Odoo 17.0 Community: rama `17.0`
- Odoo 18.0 Community: rama `18.0`
- Odoo 19.0 Community: rama `19.0`

Ver la documentación en [l10n_ar_afipws_fe_resilience/README.md](l10n_ar_afipws_fe_resilience/README.md)

### l10n_ar_fiscal_ws_resilience

Lo mismo que `l10n_ar_afipws_fe_resilience`, para la arquitectura nueva de ADHOC en 19.0 (`l10n_ar_fiscal_ws`). Queda preparado para cuando se migre; mientras la base use `l10n_ar_afipws_fe` se instala el otro.

**Versiones disponibles:**
- Odoo 19.0 Community: rama `19.0`

Ver la documentación en [l10n_ar_fiscal_ws_resilience/README.md](l10n_ar_fiscal_ws_resilience/README.md)

### l10n_ar_financial_reports_ce

Reportes financieros interactivos estilo Enterprise para Odoo Community: Libro mayor de la empresa, Libro mayor, Cuenta por cobrar vencida y Cuenta por pagar vencida, en pantalla (OWL) con filas desplegables y filtros en vivo, más export opcional a PDF y Excel.

**Versiones disponibles:**
- Odoo 17.0 Community: rama `17.0`
- Odoo 18.0 Community: rama `18.0`
- Odoo 19.0 Community: rama `19.0`

Ver la documentación en [l10n_ar_financial_reports_ce/README.md](l10n_ar_financial_reports_ce/README.md)

## Instalación

1. Clonar este repositorio y cambiar a la rama correspondiente:
   ```bash
   git clone https://github.com/aceleradora-la/odoo-argentina-ce-extras.git
   cd odoo-argentina-ce-extras
   git checkout 17.0  # o 18.0 según tu versión de Odoo
   ```

2. Agregar la ruta al repositorio en tu configuración de Odoo
3. Actualizar la lista de aplicaciones
4. Instalar el módulo deseado

## Requisitos

- Odoo 17.0 o 18.0 Community Edition
- Módulos base de localización argentina (l10n_ar, l10n_ar_edi, etc.)

## Licencia

AGPL-3

## Autor

ADHOC SA

