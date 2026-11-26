import psycopg2

from odoo import models

from ..arca_availability import FRIENDLY_FLAG
from .account_journal import PASSIVE_CTX, STRICT_CTX


class AccountMove(models.Model):
    _inherit = "account.move"

    # ------------------------------------------------------------------
    # Numeración: abrir o recalcular una factura no puede depender de ARCA
    # ------------------------------------------------------------------
    #
    # l10n_ar_afipws_fe consulta el último comprobante autorizado en ARCA cada
    # vez que Odoo pide la última secuencia, y Odoo la pide al abrir el
    # formulario (highest_name, name). Con ARCA caído la factura no abría.
    # Fuera de la validación esa consulta es informativa, así que se marca
    # como pasiva y el diario responde con la numeración local si ARCA falla.

    def _l10n_ar_arca_passive(self):
        if len(self) == 1 and self.journal_id.afip_ws:
            return self.with_context(**{PASSIVE_CTX: True})
        return self

    def _get_starting_sequence(self):
        return super(AccountMove, self._l10n_ar_arca_passive())._get_starting_sequence()

    def _get_last_sequence(self, relaxed=False, with_prefix=None):
        return super(AccountMove, self._l10n_ar_arca_passive())._get_last_sequence(
            relaxed=relaxed, with_prefix=with_prefix
        )

    # ------------------------------------------------------------------
    # Validación: acá sí se exige ARCA, pero con un mensaje entendible
    # ------------------------------------------------------------------

    def _post(self, soft=True):
        # Al validar nunca se numera con el respaldo local.
        return super(AccountMove, self.with_context(**{STRICT_CTX: True}))._post(soft=soft)

    def do_pyafipws_request_cae(self):
        journal = self.journal_id.filtered("afip_ws")[:1]
        if not journal:
            return super().do_pyafipws_request_cae()
        with journal._l10n_ar_arca_guard():
            return super().do_pyafipws_request_cae()

    def pyafipws_request_autorization(self, ws, afip_ws):
        try:
            return super().pyafipws_request_autorization(ws, afip_ws)
        except psycopg2.Error:
            raise
        except Exception as error:
            # El módulo base atrapa esta excepción y arma el mensaje con
            # ws.Obs + ws.ErrMsg, que en un corte de red quedan vacíos (el
            # usuario veía un error en blanco). Se deja el motivo en ErrMsg.
            journal = self.journal_id
            if getattr(error, FRIENDLY_FLAG, False) or journal._l10n_ar_arca_register_failure(error):
                ws.ErrMsg = journal._l10n_ar_arca_unavailable_message(error, during_request=True)
            raise

    def get_pyafipws_currency_rate(self):
        self.ensure_one()
        with self.journal_id._l10n_ar_arca_guard():
            return super().get_pyafipws_currency_rate()
