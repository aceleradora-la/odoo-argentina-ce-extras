from odoo import models

from .fiscal_ws_mapping import breaker_key


class AccountJournal(models.Model):
    _inherit = "account.journal"

    def _l10n_ar_arca_breaker_key(self):
        self.ensure_one()
        return breaker_key(self.env, self.company_id, self.l10n_ar_fiscal_ws_id.code)

    def _l10n_ar_local_last_invoice(self, document_type):
        """Último número validado en Odoo para este diario y tipo de documento."""
        self.ensure_one()
        if not document_type:
            return 0
        move = (
            self.env["account.move"]
            .sudo()
            .search(
                [
                    ("journal_id", "=", self.id),
                    ("l10n_latam_document_type_id", "=", document_type.id),
                    ("state", "=", "posted"),
                ],
                order="sequence_number desc",
                limit=1,
            )
        )
        return move.sequence_number or 0
