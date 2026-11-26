import logging

import psycopg2

from odoo import _, models
from odoo.addons.l10n_ar_fiscal_ws.models.exceptions import FiscalWsError

from ..arca_availability import BREAKER, FRIENDLY_FLAG, describe, is_arca_unavailable

_logger = logging.getLogger(__name__)

# Contexto: la consulta a ARCA es solo informativa (abrir una factura, calcular
# un campo). Si ARCA no responde se usa la numeración local en vez de fallar.
PASSIVE_CTX = "l10n_ar_arca_passive"
# Contexto: se está validando. Acá el número tiene que venir de ARCA sí o sí.
STRICT_CTX = "l10n_ar_arca_strict"

RETRY_PARAM = "l10n_ar_fiscal_ws_resilience.retry_seconds"
DEFAULT_RETRY_SECONDS = 60


def breaker_key(env, company, ws_code):
    return (env.cr.dbname, company.id, ws_code)


def retry_seconds(env):
    value = env["ir.config_parameter"].sudo().get_param(RETRY_PARAM)
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return DEFAULT_RETRY_SECONDS


class L10nArFiscalWsMapping(models.Model):
    _inherit = "l10n_ar.fiscal.ws.mapping"

    def _l10n_ar_arca_unavailable_message(self, error):
        parts = [
            _("ARCA no está respondiendo en este momento (servicio %s).") % (self.fiscal_ws_id.code or "-"),
            _(
                "No es un error de Odoo ni de los datos cargados: el servicio web de ARCA "
                "está caído, saturado o en mantenimiento. Reintente en unos minutos."
            ),
        ]
        if self.code == "cae_request":
            parts.append(
                _(
                    "Importante: la conexión se cortó mientras se solicitaba el CAE. Si el pedido "
                    "llegó a ARCA, el comprobante pudo quedar autorizado: antes de reintentar use "
                    '"Recuperar comprobantes" en el diario.'
                )
            )
        parts.append(_("Detalle técnico: %s") % describe(error))
        return "\n\n".join(parts)

    def _call_payload(self, payload, company):
        """Único punto por el que pasan todas las llamadas a los servicios.

        El módulo base ya convierte los fallos en un FiscalWsError, pero con el
        texto crudo de la librería de red. Acá se distingue la caída de ARCA de
        una respuesta de ARCA, se la recuerda y se la explica.
        """
        self.ensure_one()
        key = breaker_key(self.env, company or self.env.company, self.fiscal_ws_id.code)
        try:
            result = super()._call_payload(payload, company)
        except psycopg2.Error:
            raise
        except Exception as error:
            if getattr(error, FRIENDLY_FLAG, False) or not is_arca_unavailable(error):
                raise
            BREAKER.trip(key, retry_seconds(self.env))
            _logger.warning(
                "ARCA no responde (ws %s, método %s): %s",
                self.fiscal_ws_id.code,
                self.method_name,
                describe(error),
            )
            # Mismo tipo que usa el módulo base, que es el que el cliente web
            # sabe mostrar como "Respuesta de ARCA".
            friendly = FiscalWsError(self._l10n_ar_arca_unavailable_message(error))
            setattr(friendly, FRIENDLY_FLAG, True)
            raise friendly from error
        BREAKER.reset(key)
        return result
