# -*- coding: utf-8 -*-
from odoo import api, models

# Sección "Reportes financieros" de accounting_pdf_reports (Odoo Mates), donde
# está "Reportes de cuenta". No es dependencia de este módulo.
EXTERNAL_SECTION = 'accounting_pdf_reports.menu_finance_reports_settings'


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _l10n_ar_place_report_structure_menu(self):
        """Ubica "Reportes Contables" en la sección de reportes que ya exista.

        Se llama desde el XML en cada instalación o actualización, después de
        declarar el menú en la sección propia. Si la sección externa no está,
        el menú queda en la propia; si está, la propia queda vacía y Odoo no
        la muestra.
        """
        menu = self.env.ref(
            'l10n_ar_financial_reports_ce.menu_pl_structure',
            raise_if_not_found=False)
        section = self.env.ref(EXTERNAL_SECTION, raise_if_not_found=False)
        if menu and section:
            menu.parent_id = section
