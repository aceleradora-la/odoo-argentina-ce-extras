# -*- coding: utf-8 -*-
# Estructura configurable del Estado de Resultados (estilo Enterprise /
# MIS Builder): líneas que suman cuentas por prefijo de código y líneas
# fórmula que operan sobre los códigos de otras líneas.

import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .pl_engine import pick_structure

CODE_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
RESERVED_CODES = {
    'and', 'or', 'not', 'if', 'else', 'in', 'is', 'for', 'while',
    'def', 'lambda', 'True', 'False', 'None', 'abs', 'min', 'max',
    'sum', 'round',
}


class L10nArPlStructure(models.Model):
    _name = 'l10n_ar.pl.structure'
    _description = 'Estructura de Estado de Resultados'
    _order = 'sequence, id'

    sequence = fields.Integer(default=10)
    name = fields.Char(string='Nombre', required=True)
    active = fields.Boolean(default=True)
    report_kind = fields.Selection([
        ('profit_loss', 'Estado de resultados'),
        ('balance_sheet', 'Hoja de balance'),
    ], string='Tipo de reporte', required=True, default='profit_loss')
    company_ids = fields.Many2many(
        'res.company', string='Empresas',
        help='Empresas que usan este reporte; incluye a sus sucursales. '
             'Vacío = disponible para todas. Cada empresa abre por defecto '
             'la estructura asignada a ella o a su empresa superior más '
             'cercana.')
    line_ids = fields.One2many(
        'l10n_ar.pl.structure.line', 'structure_id',
        string='Líneas', copy=True)

    @api.model
    def _company_chain(self, company):
        """Ids desde la empresa hasta su raíz (la más cercana primero)."""
        return list(reversed(company.sudo().parent_ids.ids)) or company.ids

    @api.model
    def _available_for(self, kind, company):
        """Estructuras del tipo que la empresa puede usar."""
        chain = set(self._company_chain(company))
        return self.search([('report_kind', '=', kind)]).filtered(
            lambda s: not s.sudo().company_ids
            or chain & set(s.sudo().company_ids.ids))

    @api.model
    def _default_for(self, kind, company):
        candidates = [
            (s.id, set(s.sudo().company_ids.ids))
            for s in self.search([('report_kind', '=', kind)])
        ]
        return self.browse(
            pick_structure(candidates, self._company_chain(company)) or [])


class L10nArPlStructureLine(models.Model):
    _name = 'l10n_ar.pl.structure.line'
    _description = 'Línea de estructura de Estado de Resultados'
    _order = 'sequence, id'

    structure_id = fields.Many2one(
        'l10n_ar.pl.structure', required=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    code = fields.Char(
        string='Código', required=True,
        help='Identificador para usar en fórmulas (ej: VN). Solo letras, '
             'números y guión bajo; no puede empezar con número.')
    name = fields.Char(string='Nombre', required=True)
    line_type = fields.Selection([
        ('accounts', 'Suma de cuentas'),
        ('formula', 'Fórmula'),
        ('title', 'Título'),
    ], string='Tipo', required=True, default='accounts',
        help='Título: encabezado de sección sin importes (ej. ACTIVO).')
    level = fields.Integer(
        string='Nivel', default=1,
        help='Jerarquía visual de la línea: 0 = título o total principal '
             '(más destacado), 1 = sección, 2 y 3 = subsecciones con sangría.')
    account_prefixes = fields.Char(
        string='Prefijos de cuenta',
        help='Prefijos de código de cuenta separados por coma. '
             'Ej: 4.1,4.2 incluye todas las cuentas cuyo código empiece así. '
             'Ojo: una cuenta patrimonial (ej. 1.1.6) computa el movimiento '
             'neto del período, no un costo de venta real (EI + compras - EF).')
    account_tag_ids = fields.Many2many(
        'account.account.tag', string='Etiquetas de cuenta',
        help='Incluye las cuentas que tengan alguna de estas etiquetas. '
             'Se combina (unión) con los prefijos y las cuentas puntuales.')
    account_ids = fields.Many2many(
        'account.account', string='Cuentas puntuales',
        help='Cuentas específicas a incluir, además de las que matcheen '
             'por prefijo o etiqueta.')
    formula = fields.Char(
        string='Fórmula',
        help='Expresión con los códigos de otras líneas, estén arriba o '
             'abajo. Ej: VN + CV. Para un porcentaje: GOP / VN * 100 con '
             'tipo de valor Porcentaje.')
    figure_type = fields.Selection([
        ('monetary', 'Importe'),
        ('percentage', 'Porcentaje'),
        ('float', 'Número'),
    ], string='Tipo de valor', required=True, default='monetary',
        help='Cómo se muestra el resultado de una línea fórmula. En '
             'Porcentaje la fórmula debe incluir el "* 100", como en los '
             'reportes de Enterprise. Una división por cero deja la celda '
             'vacía. Las líneas que suman cuentas son siempre importes.')
    balance_mode = fields.Selection([
        ('period', 'Movimientos del período'),
        ('cumulative', 'Saldo acumulado histórico'),
        ('fy', 'Acumulado del ejercicio fiscal'),
        ('before_fy', 'Acumulado anterior al ejercicio'),
    ], string='Saldo', required=True, default='period',
        help='Qué suma la línea en cada período del reporte. Estado de '
             'resultados: movimientos del período. Hoja de balance: saldo '
             'acumulado histórico (activo/pasivo/PN); "Acumulado del '
             'ejercicio" y "anterior al ejercicio" sirven para el resultado '
             'del ejercicio y los no asignados de años anteriores (4,5).')
    sign = fields.Selection([
        ('credit', 'Haber positivo'),
        ('debit', 'Debe positivo'),
    ], string='Signo', required=True, default='credit',
        help='Haber positivo: ingresos, pasivo, patrimonio. '
             'Debe positivo: activo.')
    style = fields.Selection([
        ('section', 'Sección'),
        ('total', 'Total destacado'),
    ], string='Estilo', required=True, default='section')

    _sql_constraints = [
        ('code_uniq', 'unique(structure_id, code)',
         'El código debe ser único dentro de la estructura.'),
    ]

    @api.constrains('code')
    def _check_code(self):
        for line in self:
            code = line.code or ''
            if not CODE_RE.match(code) or code in RESERVED_CODES:
                raise ValidationError(
                    'El código "%s" no es válido: use solo letras, números y '
                    'guión bajo (sin empezar con número) y evite palabras '
                    'reservadas.' % code)
