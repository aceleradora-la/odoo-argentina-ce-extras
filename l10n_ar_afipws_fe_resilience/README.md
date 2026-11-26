# Factura Electrónica Argentina - Tolerancia a caídas de ARCA

Extiende `l10n_ar_afipws_fe` para que Odoo siga siendo usable cuando los web
services de ARCA (ex AFIP) no responden.

## Qué cambia

| Situación con ARCA caído | Antes | Con este módulo |
|---|---|---|
| Abrir una factura de un diario electrónico | Error de servidor, la factura no abre | Abre normalmente |
| Botones del diario (Obtener conexión, Puntos de venta, Tipos de documento, Próxima factura, Zonas, NCM) | Traceback (`'RemoteDisconnected' object is not subscriptable`) | Aviso: "ARCA no está respondiendo…" con el detalle técnico |
| Botón **Prueba de conexión** | Traceback | Notificación roja "ARCA no responde" |
| Validar una factura | Traceback o error en blanco | Aviso claro; la factura queda sin validar para reintentar |
| Botón **Check rate** de la factura | Traceback | Aviso claro |

## Cómo funciona

- **Abrir una factura.** El módulo base consulta en ARCA el último comprobante
  autorizado cada vez que Odoo calcula la numeración, y eso ocurre al abrir el
  formulario. Fuera de la validación esa consulta es solo informativa: si ARCA
  no responde se usa el último número validado en Odoo para ese diario y tipo
  de documento.
- **Validar.** No hay respaldo local: el número y el CAE siempre vienen de
  ARCA. Si no responde, la validación se frena con un mensaje entendible.
- **Memoria de la caída.** Cuando ARCA no responde, durante 60 segundos las
  consultas informativas no vuelven a intentarlo (así no se espera un timeout
  en cada pantalla). Validar y los botones del diario siempre intentan contra
  ARCA. El tiempo se cambia con el parámetro del sistema
  `l10n_ar_afipws_fe_resilience.retry_seconds` (`0` lo desactiva).
- **Qué se considera "ARCA caído".** Cortes de conexión, timeouts, errores de
  DNS/SSL y respuestas que no son XML. Los demás errores (certificado vencido,
  comprobante rechazado, etc.) se muestran igual que antes.

## Limitaciones

- Si la conexión se corta **mientras** se pide el CAE, ARCA pudo haber
  autorizado el comprobante sin que Odoo reciba la respuesta. El mensaje lo
  advierte: conviene verificar en ARCA antes de reintentar.
- En ese caso el módulo base deja la factura con resultado "Rechazado" y el
  motivo en *Mensaje AFIP*. Las facturas de la cola de validación asíncrona que
  queden así hay que validarlas de nuevo a mano.
- La memoria de la caída es por proceso (worker) de Odoo.

## Instalación

Depende de `l10n_ar_afipws_fe`. No agrega vistas ni datos: instalar y listo.
