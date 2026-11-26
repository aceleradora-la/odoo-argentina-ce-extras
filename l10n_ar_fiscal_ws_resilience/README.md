# Web Services Fiscales Argentina - Tolerancia a caídas de ARCA

Equivalente de `l10n_ar_afipws_fe_resilience` para la arquitectura nueva de
ADHOC en 19.0, [`l10n_ar_fiscal_ws`](https://github.com/ingadhoc/odoo-argentina-ce/tree/19.0/l10n_ar_fiscal_ws).
Queda preparado para cuando se migre: mientras la base use `l10n_ar_afipws_fe`
se instala el otro módulo, no este.

## Qué cambia

`l10n_ar_fiscal_ws` ya no muestra tracebacks: cualquier fallo de la llamada
termina en un diálogo "Respuesta de ARCA". Lo que le falta, y agrega este
módulo:

| Situación con ARCA caído | `l10n_ar_fiscal_ws` solo | Con este módulo |
|---|---|---|
| Abrir una factura de un diario electrónico | Diálogo de error, la factura no abre | Abre normalmente |
| Probar servicio, Puntos de venta, Tipos de documento, cotización, padrón | Diálogo con el texto crudo de la librería de red | Diálogo "ARCA no está respondiendo…" con el detalle técnico |
| Validar una factura | Diálogo con el texto crudo | Aviso claro; si el corte fue al pedir el CAE, indica usar **Recuperar comprobantes** |

## Cómo funciona

- **Un solo punto de control.** Todas las llamadas a los servicios pasan por
  `l10n_ar.fiscal.ws.mapping._call_payload`. Ahí se distingue "ARCA no
  responde" (corte, timeout, DNS/SSL, respuesta que no es XML, HTTP 5xx) de una
  respuesta de ARCA, que se muestra igual que antes.
- **Abrir una factura.** El módulo base le pregunta a ARCA el último número
  autorizado cada vez que Odoo calcula la numeración, y eso ocurre al abrir el
  formulario. Fuera de la validación se usa como respaldo el último número
  validado en Odoo para ese diario y tipo de documento.
- **Validar.** En este módulo base la validación numera primero y pide el CAE
  después, con ese número. Por eso dentro de `_post` el respaldo local está
  deshabilitado y nunca se guarda en la memoria de numeración de la
  transacción: el número de un comprobante validado sale siempre de ARCA.
- **Memoria de la caída.** Durante 60 segundos las consultas informativas no
  vuelven a intentarlo. Se cambia con el parámetro del sistema
  `l10n_ar_fiscal_ws_resilience.retry_seconds` (`0` lo desactiva). Es por
  proceso (worker) de Odoo.

## Estado

Escrito contra `ingadhoc/odoo-argentina-ce` rama 19.0 (noviembre 2026). Los
tests usan los fixtures del módulo base (`TestFiscalWsCommon`). Si el módulo
base cambia `_call_payload`, `_l10n_ar_get_next_number` o la clave
`l10n_ar_next_number` de `cr.cache`, hay que revisar este.
