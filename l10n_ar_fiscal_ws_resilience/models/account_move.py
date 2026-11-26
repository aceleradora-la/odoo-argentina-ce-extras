import logging

import psycopg2

from odoo import models

from ..arca_availability import BREAKER, FRIENDLY_FLAG, describe
from .fiscal_ws_mapping import PASSIVE_CTX, STRICT_CTX

_logger = logging.getLogger(__name__)

# Clave con la que l10n_ar_fiscal_ws recuerda, dentro de la transacción, el
# próximo número que informó ARCA.
NEXT_NUMBER_CACHE = "l10n_ar_next_number"


class AccountMove(models.Model):
    _inherit = "account.move"

    # ------------------------------------------------------------------
    # Numeración: abrir o recalcular una factura no puede depender de ARCA
    # ------------------------------------------------------------------
    #
    # l10n_ar_fiscal_ws le pregunta a ARCA el último número autorizado cada vez
    # que Odoo pide la última secuencia, y Odoo la pide al abrir el formulario
    # (highest_name, name_placeholder). Con ARCA caído la factura no abría.
    #
    # Ojo: en este módulo la misma consulta es la que numera el comprobante al
    # validar (primero se valida y después se pide el CAE con ese número). Por
    # eso el respaldo local solo se habilita fuera de _post, y nunca se guarda
    # en la memoria de numeración de la transacción.

    def _l10n_ar_arca_passive(self):
        if (
            len(self) == 1
            and not self.env.context.get(STRICT_CTX)
            and self.journal_id.l10n_ar_fiscal_ws_id
        ):
            return self.with_context(**{PASSIVE_CTX: True})
        return self

    def _get_starting_sequence(self):
        return super(AccountMove, self._l10n_ar_arca_passive())._get_starting_sequence()

    def _get_last_sequence(self, relaxed=False, with_prefix=None):
        return super(AccountMove, self._l10n_ar_arca_passive())._get_last_sequence(
            relaxed=relaxed, with_prefix=with_prefix
        )

    def _post(self, soft=True):
        return super(AccountMove, self.with_context(**{STRICT_CTX: True}))._post(soft=soft)

    def _l10n_ar_get_next_number(self):
        self.ensure_one()
        context = self.env.context
        if not context.get(PASSIVE_CTX) or context.get(STRICT_CTX):
            return super()._l10n_ar_get_next_number()

        journal = self.journal_id
        document_type = self.l10n_latam_document_type_id
        remembered = self.env.cr.cache.get(NEXT_NUMBER_CACHE, {})
        if (journal.id, document_type.id) not in remembered and BREAKER.is_open(journal._l10n_ar_arca_breaker_key()):
            return journal._l10n_ar_local_last_invoice(document_type) + 1
        try:
            return super()._l10n_ar_get_next_number()
        except psycopg2.Error:
            raise
        except Exception as error:
            if not getattr(error, FRIENDLY_FLAG, False):
                _logger.warning(
                    "No se pudo consultar el último comprobante en ARCA (diario %s); "
                    "se usa la numeración local: %s",
                    journal.display_name,
                    describe(error),
                )
            # El módulo base solo recuerda el número cuando ARCA contesta, así
            # que este valor no llega a una validación posterior.
            return journal._l10n_ar_local_last_invoice(document_type) + 1
