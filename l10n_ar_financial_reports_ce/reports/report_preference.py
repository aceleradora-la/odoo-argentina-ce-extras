# -*- coding: utf-8 -*-
import json

from odoo import api, fields, models


class L10nArFinancialReportPreference(models.Model):
    """Lo que cada usuario dejó elegido en cada reporte, por empresa activa
    (la estructura y las cuentas analíticas dependen de la empresa)."""
    _name = 'l10n_ar.financial.report.preference'
    _description = 'Filtros recordados de los reportes financieros'

    user_id = fields.Many2one(
        'res.users', string='Usuario', required=True, index=True,
        ondelete='cascade')
    company_id = fields.Many2one(
        'res.company', string='Empresa', required=True, ondelete='cascade')
    report_type = fields.Char(string='Reporte', required=True)
    settings = fields.Text(string='Filtros')

    @api.model
    def _mine(self, report_type):
        return self.search([
            ('user_id', '=', self.env.uid),
            ('company_id', '=', self.env.company.id),
            ('report_type', '=', report_type),
        ], order='id desc', limit=1)

    @api.model
    def _load(self, report_type):
        """Lo recordado por el usuario actual para el reporte ({} si nada)."""
        record = self._mine(report_type)
        try:
            values = json.loads(record.settings or '{}')
        except ValueError:
            return {}
        return values if isinstance(values, dict) else {}

    @api.model
    def _store(self, report_type, values):
        settings = json.dumps(values, sort_keys=True)
        record = self._mine(report_type)
        if not record:
            self.create({
                'user_id': self.env.uid,
                'company_id': self.env.company.id,
                'report_type': report_type,
                'settings': settings,
            })
        elif record.settings != settings:
            record.settings = settings

    @api.model
    def _forget(self, report_type):
        self.search([
            ('user_id', '=', self.env.uid),
            ('company_id', '=', self.env.company.id),
            ('report_type', '=', report_type),
        ]).unlink()
