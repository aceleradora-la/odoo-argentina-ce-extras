import logging
from contextlib import contextmanager

import psycopg2

from odoo import _, models
from odoo.exceptions import UserError

from ..arca_availability import BREAKER, FRIENDLY_FLAG, describe, is_arca_unavailable

_logger = logging.getLogger(__name__)

# Contexto: la consulta a ARCA es solo informativa (abrir una factura, calcular
# un campo). Si ARCA no responde se usa la numeración local en vez de fallar.
PASSIVE_CTX = "l10n_ar_arca_passive"
# Contexto: se está validando. Acá el número tiene que venir de ARCA sí o sí.
STRICT_CTX = "l10n_ar_arca_strict"

RETRY_PARAM = "l10n_ar_afipws_fe_resilience.retry_seconds"
DEFAULT_RETRY_SECONDS = 60


class AccountJournal(models.Model):
    _inherit = "account.journal"

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _l10n_ar_arca_breaker_key(self):
        journal = self[:1]
        return (self.env.cr.dbname, journal.company_id.id, journal.afip_ws)

    def _l10n_ar_arca_retry_seconds(self):
        value = self.env["ir.config_parameter"].sudo().get_param(RETRY_PARAM)
        try:
            return max(int(value), 0)
        except (TypeError, ValueError):
            return DEFAULT_RETRY_SECONDS

    def _l10n_ar_arca_register_failure(self, error):
        """Devuelve True si el error es una caída de ARCA, y la recuerda."""
        if not is_arca_unavailable(error):
            return False
        BREAKER.trip(self._l10n_ar_arca_breaker_key(), self._l10n_ar_arca_retry_seconds())
        _logger.warning(
            "ARCA no responde (ws %s, compañía %s): %s",
            self[:1].afip_ws,
            self[:1].company_id.display_name,
            describe(error),
        )
        return True

    def _l10n_ar_arca_unavailable_message(self, error, during_request=False):
        parts = [
            _("ARCA no está respondiendo en este momento (servicio %s).") % (self[:1].afip_ws or "-"),
            _(
                "No es un error de Odoo ni de los datos cargados: el servicio web de ARCA "
                "está caído, saturado o en mantenimiento. Reintente en unos minutos."
            ),
        ]
        if during_request:
            parts.append(
                _(
                    "Importante: la conexión se cortó mientras se solicitaba el CAE. Antes de "
                    "reintentar, verifique en ARCA que el comprobante no haya quedado autorizado."
                )
            )
        parts.append(_("Detalle técnico: %s") % describe(error))
        return "\n\n".join(parts)

    def _l10n_ar_arca_unavailable_error(self, error, during_request=False):
        # UserError "puro": una subclase se mostraría en el cliente web como
        # error de servidor con traceback, que es justo lo que se quiere evitar.
        friendly = UserError(self._l10n_ar_arca_unavailable_message(error, during_request=during_request))
        setattr(friendly, FRIENDLY_FLAG, True)
        return friendly

    @contextmanager
    def _l10n_ar_arca_guard(self):
        """Para acciones que el usuario dispara a mano: si ARCA está caído se
        muestra un aviso claro en lugar de un traceback."""
        try:
            yield
        except psycopg2.Error:
            raise
        except Exception as error:
            if getattr(error, FRIENDLY_FLAG, False):
                raise
            if self._l10n_ar_arca_register_failure(error):
                raise self._l10n_ar_arca_unavailable_error(error) from error
            raise

    def _l10n_ar_local_last_invoice(self, document_type):
        """Último número validado en Odoo para este diario y tipo de documento."""
        self.ensure_one()
        document_type_id = getattr(document_type, "id", False)
        if not document_type_id:
            return 0
        move = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("journal_id", "=", self.id),
                    ("l10n_latam_document_type_id", "=", document_type_id),
                    ("state", "=", "posted"),
                ],
                order="sequence_number desc",
                limit=1,
            )
        )
        return move.sequence_number or 0

    # ------------------------------------------------------------------
    # Último comprobante autorizado
    # ------------------------------------------------------------------

    def get_pyafipws_last_invoice(self, document_type):
        self.ensure_one()
        context = self.env.context
        passive = bool(context.get(PASSIVE_CTX)) and not context.get(STRICT_CTX)
        key = self._l10n_ar_arca_breaker_key()

        if passive and BREAKER.is_open(key):
            return self._l10n_ar_local_last_invoice(document_type)

        try:
            last = super().get_pyafipws_last_invoice(document_type)
        except psycopg2.Error:
            raise
        except Exception as error:
            if getattr(error, FRIENDLY_FLAG, False):
                unavailable = True
            else:
                unavailable = self._l10n_ar_arca_register_failure(error)
            if passive:
                if not unavailable:
                    _logger.warning(
                        "No se pudo consultar el último comprobante en ARCA (diario %s); "
                        "se usa la numeración local: %s",
                        self.display_name,
                        describe(error),
                    )
                return self._l10n_ar_local_last_invoice(document_type)
            if unavailable and not getattr(error, FRIENDLY_FLAG, False):
                raise self._l10n_ar_arca_unavailable_error(error) from error
            raise

        if passive:
            # ARCA contestó pero sin número (devolvió errores): no romper la vista.
            try:
                int(last)
            except (TypeError, ValueError):
                return self._l10n_ar_local_last_invoice(document_type)
        BREAKER.reset(key)
        return last

    # ------------------------------------------------------------------
    # Botones del diario
    # ------------------------------------------------------------------

    def test_pyafipws_dummy(self):
        self.ensure_one()
        try:
            result = super().test_pyafipws_dummy()
        except psycopg2.Error:
            raise
        except Exception as error:
            if not self._l10n_ar_arca_register_failure(error):
                raise
            # La prueba de conexión existe para informar el estado: que ARCA
            # no responda es un resultado, no un error de Odoo.
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("ARCA no responde (servicio %s)") % (self.afip_ws or "-"),
                    "message": _(
                        "El servicio web de ARCA está caído, saturado o en mantenimiento. "
                        "Reintente en unos minutos. (%s)"
                    )
                    % describe(error),
                    "type": "danger",
                    "sticky": True,
                },
            }
        BREAKER.reset(self._l10n_ar_arca_breaker_key())
        return result

    def action_get_connection(self):
        with self._l10n_ar_arca_guard():
            return super().action_get_connection()

    def test_pyafipws_point_of_sales(self):
        with self._l10n_ar_arca_guard():
            return super().test_pyafipws_point_of_sales()

    def get_pyafipws_cuit_document_classes(self):
        with self._l10n_ar_arca_guard():
            return super().get_pyafipws_cuit_document_classes()

    def get_pyafipws_post_invoice_numbers(self):
        with self._l10n_ar_arca_guard():
            return super().get_pyafipws_post_invoice_numbers()

    def get_pyafipws_zonas(self):
        with self._l10n_ar_arca_guard():
            return super().get_pyafipws_zonas()

    def get_pyafipws_NCM(self):
        with self._l10n_ar_arca_guard():
            return super().get_pyafipws_NCM()
