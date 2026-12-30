# -*- coding: utf-8 -*-
# Reportes financieros interactivos estilo Enterprise para Odoo Community.
#
# Arquitectura (skill odoo-community-report): un TransientModel es la ÚNICA
# fuente de datos. get_report_data() (grupos + totales) y get_group_lines()
# (detalle por grupo, lazy) alimentan la pantalla OWL, el PDF QWeb y el Excel
# (controlador HTTP). No duplicar la lógica en otro lado.

import logging
from collections import defaultdict
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, release
from odoo.exceptions import UserError
from odoo.tools.misc import format_date, formatLang
from odoo.tools.safe_eval import safe_eval

from .pl_engine import (
    evaluate_formulas,
    matching_lines,
    previous_periods,
    selected_share,
    share_of_base,
    top_level_ids,
    total_specs,
)
from .report_prefs import (
    ANALYTIC_REPORTS,
    COLUMN_REPORTS,
    PERIOD_REPORTS,
    SIMPLE_FIELDS,
    STRUCTURE_REPORTS,
    clean_column_keys,
    clean_ids,
    clean_simple_values,
    merge_snapshot,
    period_kind,
    period_range,
)

_logger = logging.getLogger(__name__)

# Tipos de cuenta que NO arrastran saldo inicial de ejercicios anteriores
# (resultados): su saldo inicial arranca en el inicio del ejercicio fiscal.
NO_CARRY_TYPES = (
    'income', 'income_other',
    'expense', 'expense_depreciation', 'expense_direct_cost',
    'off_balance',
)

REPORT_TITLES = {
    'partner_ledger': 'Libro mayor de la empresa',
    'general_ledger': 'Libro mayor',
    'aged_receivable': 'Cuenta por cobrar vencida',
    'aged_payable': 'Cuenta por pagar vencida',
    'profit_loss': 'Estado de resultados',
    'balance_sheet': 'Hoja de balance',
}

AGED_BUCKET_KEYS = ('not_due', 'b1', 'b2', 'b3', 'b4', 'older')

# Campos que la pantalla puede modificar vía update_filters().
UPDATABLE_FIELDS = {
    'date_from', 'date_to', 'date_at', 'target_move',
    'account_type_filter', 'period_length', 'based_on', 'show_details',
    'unreconciled_only', 'structure_id', 'comparison_mode',
    'comparison_periods', 'comparison_date_from', 'comparison_date_to',
    'period_order', 'analytic_account_ids', 'show_variation',
    'show_percent_base', 'show_period_total',
}


class L10nArFinancialReportWizard(models.TransientModel):
    _name = 'l10n_ar.financial.report.wizard'
    _description = 'Reportes Financieros Interactivos (Community)'

    report_type = fields.Selection([
        ('partner_ledger', 'Libro mayor de la empresa'),
        ('general_ledger', 'Libro mayor'),
        ('aged_receivable', 'Cuenta por cobrar vencida'),
        ('aged_payable', 'Cuenta por pagar vencida'),
        ('profit_loss', 'Estado de resultados'),
        ('balance_sheet', 'Hoja de balance'),
    ], string='Reporte', required=True, default='partner_ledger')
    company_ids = fields.Many2many(
        'res.company', string='Compañías',
        default=lambda self: self.env.companies,
        help='Vacío = compañía activa. Como en el resto de Odoo, el reporte '
             'incluye la información de todas las compañías seleccionadas.')
    # Rango para los libros mayores.
    date_from = fields.Date(string='Desde')
    date_to = fields.Date(string='Hasta')
    # Fecha de corte para las cuentas vencidas.
    date_at = fields.Date(string='Al')
    # Empresas habilitadas en la pantalla. El Excel se pide con una llamada
    # web común, sin ese contexto: Odoo usaría todas las empresas del usuario.
    screen_company_ids = fields.Many2many(
        'res.company', 'l10n_ar_fin_report_screen_company_rel',
        'wizard_id', 'company_id', string='Compañías de la pantalla')
    screen_company_id = fields.Many2one(
        'res.company', string='Compañía activa de la pantalla')
    target_move = fields.Selection([
        ('posted', 'Asientos registrados'),
        ('all', 'Todos los asientos'),
    ], string='Asientos', required=True, default='posted')
    account_type_filter = fields.Selection([
        ('both', 'Por cobrar y por pagar'),
        ('receivable', 'Por cobrar'),
        ('payable', 'Por pagar'),
    ], string='Cuentas', default='both',
        help='Tipos de cuenta incluidos en el Libro mayor de la empresa.')
    period_length = fields.Integer(
        string='Días por período', default=30,
        help='Largo de cada tramo de antigüedad (cuentas vencidas).')
    based_on = fields.Selection([
        ('date_maturity', 'Según fecha límite'),
        ('date', 'Según fecha de factura'),
    ], string='Antigüedad según', default='date_maturity')
    show_details = fields.Boolean(
        string='Detalle en PDF/Excel', default=True,
        help='Incluye los apuntes de cada grupo en las exportaciones.')
    unreconciled_only = fields.Boolean(
        string='Solo sin conciliar', default=False,
        help='Libro mayor de la empresa: muestra únicamente los apuntes '
             'pendientes de conciliación (con importe residual).')
    # --- Estado de resultados ---
    structure_id = fields.Many2one(
        'l10n_ar.pl.structure', string='Estructura',
        help='Estructura de líneas del reporte '
             '(Configuración > Reportes Contables). Vacío = la que '
             'corresponde a la empresa activa.')
    comparison_mode = fields.Selection([
        ('none', 'Sin comparación'),
        ('ytd', 'Año a la fecha'),
        ('previous_period', 'Períodos anteriores'),
        ('same_last_year', 'Mismo período años anteriores'),
        ('custom', 'Fechas personalizadas'),
    ], string='Comparación', required=True, default='none')
    comparison_periods = fields.Integer(
        string='Períodos a comparar', default=1,
        help='"Año a la fecha" no lo usa: muestra todos los períodos del '
             'ejercicio hasta el elegido (con un mes, mes a mes).')
    comparison_date_from = fields.Date(string='Comparar desde')
    comparison_date_to = fields.Date(string='Comparar hasta')
    period_order = fields.Selection([
        ('desc', 'Descendente'),
        ('asc', 'Ascendente'),
    ], string='Orden del período', required=True, default='desc')
    show_period_total = fields.Boolean(
        string='Mostrar total de los períodos', default=True,
        help='Estado de resultados con comparación de períodos anteriores: '
             'agrega al final un grupo que suma los períodos mostrados.')
    show_percent_base = fields.Boolean(
        string='Mostrar % sobre ventas', default=True,
        help='Con una línea base en la estructura, agrega por período el % '
             'de cada línea sobre esa base.')
    show_variation = fields.Boolean(
        string='Mostrar variación %', default=False,
        help='Agrega, en cada período comparado, una columna con la '
             'variación porcentual contra el período anterior.')
    analytic_account_ids = fields.Many2many(
        'account.analytic.account', string='Cuentas analíticas',
        help='Con cuentas seleccionadas, cada período se abre en una '
             'subcolumna por analítica más el total del período.')
    # Estado de la vista (buscador y columnas ocultas): la pantalla lo
    # sincroniza antes de exportar para que el PDF/Excel muestren lo mismo.
    filter_text = fields.Char(string='Filtro de búsqueda')
    hidden_column_keys = fields.Char(string='Columnas ocultas')

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        today = fields.Date.context_today(self)
        company = self.env.company
        fy = company.compute_fiscalyear_dates(today)
        if 'date_from' in fields_list and not res.get('date_from'):
            res['date_from'] = fy['date_from']
        if 'date_to' in fields_list and not res.get('date_to'):
            res['date_to'] = fy['date_to']
        if 'date_at' in fields_list and not res.get('date_at'):
            res['date_at'] = today
        # Reportes estructurados: por defecto el mes actual. El Estado de
        # resultados abre el año a la fecha, mes a mes y con su total; la
        # Hoja de balance, sin comparación.
        report_type = res.get('report_type') or \
            self.env.context.get('default_report_type')
        if report_type in ('profit_loss', 'balance_sheet'):
            month_start = today.replace(day=1)
            month_end = month_start + relativedelta(months=1) - \
                timedelta(days=1)
            if 'date_from' in fields_list:
                res['date_from'] = month_start
            if 'date_to' in fields_list:
                res['date_to'] = month_end
        if report_type == 'profit_loss':
            if 'comparison_mode' in fields_list:
                res['comparison_mode'] = 'ytd'
            if 'period_order' in fields_list:
                res['period_order'] = 'asc'
        # Lo que el usuario dejó elegido la última vez en este reporte.
        if report_type and not self.env.context.get('arfr_no_preferences'):
            res.update(self._remembered_defaults(
                report_type, fields_list, today))
        return res

    # ------------------------------------------------------------------
    # Filtros recordados por usuario (ver report_prefs.py)
    # ------------------------------------------------------------------
    @api.model
    def _remembered_defaults(self, report_type, fields_list, today):
        """Valores por defecto tomados de la última vez que el usuario usó
        el reporte, descartando lo que ya no vale (registros borrados,
        estructura de otra empresa, opciones que ya no existen)."""
        saved = self.env['l10n_ar.financial.report.preference']._load(
            report_type)
        if not saved:
            return {}
        selections = {
            name: tuple(dict(self._fields[name].selection))
            for name, kind in SIMPLE_FIELDS.get(report_type, {}).items()
            if kind == 'selection'
        }
        vals = clean_simple_values(report_type, saved, selections)
        company = self.env.company
        if report_type in PERIOD_REPORTS:
            fiscal_year = company.compute_fiscalyear_dates(today)
            current = period_range(
                saved.get('period_kind'), today,
                (fiscal_year['date_from'], fiscal_year['date_to']))
            if current:
                vals['date_from'], vals['date_to'] = current
        if report_type in STRUCTURE_REPORTS and saved.get('structure_id'):
            kind = 'balance_sheet' if report_type == 'balance_sheet' \
                else 'profit_loss'
            available = self.env['l10n_ar.pl.structure']._available_for(
                kind, company)
            if saved['structure_id'] in available.ids:
                vals['structure_id'] = saved['structure_id']
        if report_type in ANALYTIC_REPORTS:
            analytics = self.env['account.analytic.account'].sudo().browse(
                clean_ids(saved.get('analytic_account_ids'))).exists()
            allowed = self.env.companies.ids
            kept = [a.id for a in analytics
                    if not a.company_id or a.company_id.id in allowed]
            if kept:
                vals['analytic_account_ids'] = [(6, 0, kept)]
        if report_type in COLUMN_REPORTS \
                and isinstance(saved.get('hidden_column_keys'), str):
            vals['hidden_column_keys'] = saved['hidden_column_keys'] or False
        return {name: value for name, value in vals.items()
                if name in fields_list}

    def _remember_filters(self):
        """Guarda lo elegido para la próxima vez que el usuario abra este
        reporte. Es una comodidad: si falla, el reporte sigue."""
        self.ensure_one()
        report_type = self.report_type
        snapshot = {name: self[name]
                    for name in SIMPLE_FIELDS.get(report_type, {})}
        if report_type in PERIOD_REPORTS and self.date_from:
            fiscal_year = self.env.company.compute_fiscalyear_dates(
                self.date_from)
            snapshot['period_kind'] = period_kind(
                self.date_from, self.date_to,
                (fiscal_year['date_from'], fiscal_year['date_to']))
        if report_type in STRUCTURE_REPORTS:
            snapshot['structure_id'] = self.structure_id.id or False
        if report_type in ANALYTIC_REPORTS:
            snapshot['analytic_account_ids'] = self.analytic_account_ids.ids
        if report_type in COLUMN_REPORTS:
            snapshot['hidden_column_keys'] = self.hidden_column_keys or ''
        Preference = self.env['l10n_ar.financial.report.preference']
        try:
            with self.env.cr.savepoint():
                Preference._store(report_type, merge_snapshot(
                    Preference._load(report_type), snapshot))
        except Exception:
            _logger.warning(
                'No se pudieron recordar los filtros del reporte %s',
                report_type, exc_info=True)

    def set_hidden_columns(self, hidden_column_keys):
        """Columnas que la pantalla oculta: se recuerdan para la próxima."""
        self.ensure_one()
        self.write({'hidden_column_keys': hidden_column_keys or False})
        self._remember_filters()
        return True

    def reset_filters(self):
        """Olvida lo recordado para este reporte y lo deja con sus valores
        por defecto, con las mismas empresas."""
        self.ensure_one()
        self.env['l10n_ar.financial.report.preference']._forget(
            self.report_type)
        names = sorted(set(SIMPLE_FIELDS.get(self.report_type, {})) | {
            'date_from', 'date_to', 'date_at', 'comparison_date_from',
            'comparison_date_to', 'structure_id', 'analytic_account_ids',
            'hidden_column_keys', 'filter_text',
        })
        defaults = self.with_context(
            default_report_type=self.report_type,
            arfr_no_preferences=True).default_get(names)
        vals = {}
        for name in names:
            if self._fields[name].type == 'many2many':
                vals[name] = [(5, 0, 0)]
            else:
                vals[name] = defaults.get(name, False)
        self.write(vals)
        return self.get_report_data()

    # ------------------------------------------------------------------
    # Helpers de formato / dominio
    # ------------------------------------------------------------------
    def _is_aged(self):
        return self.report_type in ('aged_receivable', 'aged_payable')

    def _is_structured(self):
        """Reportes armados sobre una estructura configurable de líneas."""
        return self.report_type in ('profit_loss', 'balance_sheet')

    def _get_companies(self):
        """Como en el resto de Odoo: todas las compañías seleccionadas."""
        return self.company_ids or self.env.company

    def _main_company(self):
        return self._get_companies()[0]

    def _store_screen_companies(self):
        """Recuerda las empresas con las que se está viendo el reporte."""
        if not self.env.context.get('allowed_company_ids'):
            return
        companies = self.env.companies
        vals = {}
        if set(self.screen_company_ids.ids) != set(companies.ids):
            vals['screen_company_ids'] = [(6, 0, companies.ids)]
        if self.screen_company_id != self.env.company:
            vals['screen_company_id'] = self.env.company.id
        if vals:
            self.write(vals)

    def _sync_with_company_switcher(self):
        """Al retomar un reporte después de cambiar las empresas marcadas
        (Odoo recarga la página), el reporte pasa a usar las actuales. Los
        demás filtros se conservan.

        Solo si ya se había visto en pantalla con otras: un reporte recién
        creado respeta las empresas con las que se pidió."""
        if not self.env.context.get('allowed_company_ids'):
            return
        seen = set(self.sudo().screen_company_ids.ids)
        if not seen:
            return
        companies = self.env.companies
        if seen != set(companies.ids):
            vals = {'company_ids': [(6, 0, companies.ids)]}
            # Cuentas analíticas de una empresa que se desmarcó.
            analytics = self.sudo().analytic_account_ids
            if analytics:
                kept = [a.id for a in analytics
                        if not a.company_id or a.company_id.id in companies.ids]
                if len(kept) != len(analytics):
                    vals['analytic_account_ids'] = [(6, 0, kept)]
            self.write(vals)
        # Un reporte elegido a mano puede no corresponder a la empresa
        # activa: se vuelve al que le toca por defecto.
        if self._is_structured() and self.structure_id:
            available = self.env['l10n_ar.pl.structure']._available_for(
                self._structure_kind(), self._structure_company())
            if self.structure_id not in available:
                self.write({'structure_id': False})

    def _in_screen_companies(self):
        """El reporte en el mismo contexto de empresas que la pantalla, para
        que PDF y Excel muestren lo mismo. Odoo rechaza el contexto si el
        usuario ya no tiene acceso a alguna de esas empresas."""
        stored = self.sudo().screen_company_ids.ids
        ids = stored or self._get_companies().ids
        active = self.sudo().screen_company_id.id
        if active in ids:
            ids = [active] + [i for i in ids if i != active]
        return self.with_context(allowed_company_ids=ids)

    def _currency(self):
        return self._main_company().currency_id

    def _get_states(self):
        return ['posted'] if self.target_move == 'posted' else ['posted', 'draft']

    def _fmt(self, value):
        currency = self._currency()
        if self._is_structured():
            # Como Enterprise: sin símbolo en cada celda (la moneda se
            # indica una sola vez, en la toolbar y en el encabezado).
            return formatLang(self.env, value or 0.0,
                              digits=currency.decimal_places)
        return formatLang(self.env, value or 0.0, currency_obj=currency)

    def _fmt_date(self, value):
        return format_date(self.env, value) if value else ''

    def _money_cell(self, value):
        """Celda monetaria: display formateado + valor crudo (Excel) + clase."""
        currency = self._currency()
        value = currency.round(value or 0.0)
        cls = ''
        if currency.is_zero(value):
            cls = 'o_arfr_zero'
        elif value < 0:
            cls = 'text-danger'
        return {'display': self._fmt(value), 'value': value, 'class': cls}

    def _figure_cell(self, value, figure_type):
        """Celda de una línea estructurada según su tipo de valor."""
        if figure_type == 'monetary':
            return self._money_cell(value)
        digits = 1 if figure_type == 'percentage' else 2
        display = formatLang(self.env, value, digits=digits)
        if figure_type == 'percentage':
            display = '%s %%' % display
        cls = ''
        if not value:
            cls = 'o_arfr_zero'
        elif value < 0:
            cls = 'text-danger'
        return {'display': display, 'value': value, 'class': cls,
                'figure_type': figure_type}

    def _text_cell(self, text):
        return {'display': text or '', 'value': text or ''}

    def _partner_label(self, partner):
        if not partner:
            return 'Sin contacto'
        if partner.vat:
            return '%s (CUIT: %s)' % (partner.name or partner.display_name,
                                      partner.vat)
        return partner.name or partner.display_name

    def _common_domain(self):
        return [
            ('company_id', 'child_of', self._get_companies().ids),
            ('parent_state', 'in', self._get_states()),
            ('display_type', 'not in', ('line_section', 'line_note')),
        ]

    def _partner_account_types(self):
        mapping = {
            'receivable': ['asset_receivable'],
            'payable': ['liability_payable'],
        }
        return mapping.get(self.account_type_filter,
                           ['asset_receivable', 'liability_payable'])

    def _ledger_account_domain(self):
        if self.report_type == 'partner_ledger':
            domain = [('account_id.account_type', 'in',
                       self._partner_account_types())]
            if self.unreconciled_only:
                # Pendientes: apuntes con residual (excluye lo conciliado).
                domain.append(('amount_residual', '!=', 0))
            return domain
        return []

    def _check_config(self):
        self.ensure_one()
        if self._is_aged():
            if not self.date_at:
                raise UserError('Indique la fecha de corte del reporte.')
        else:
            if not self.date_from or not self.date_to:
                raise UserError('Indique el rango de fechas del reporte.')
            if self.date_from > self.date_to:
                raise UserError('La fecha "Desde" no puede ser posterior a "Hasta".')
        if self._is_structured() and not self._pl_structure():
            raise UserError(
                'No hay una estructura de este reporte disponible para la '
                'empresa. Cree una, o revise sus empresas asignadas, en '
                'Configuración > Reportes Contables.')

    # ------------------------------------------------------------------
    # Metadatos de columnas (la pantalla, el PDF y el Excel iteran esto)
    # ------------------------------------------------------------------
    def _aged_bucket_labels(self):
        p = max(self.period_length or 30, 1)
        return {
            'not_due': 'A la fecha',
            'b1': '1-%d' % p,
            'b2': '%d-%d' % (p + 1, 2 * p),
            'b3': '%d-%d' % (2 * p + 1, 3 * p),
            'b4': '%d-%d' % (3 * p + 1, 4 * p),
            'older': 'Antiguos',
        }

    def _header_period_label(self):
        """Etiqueta del período base, también usada como grupo de columnas."""
        self.ensure_one()
        if self._is_aged():
            return 'Al %s' % self._fmt_date(self.date_at)
        # Mes completo -> "sept 2026", año calendario -> "2026", si no rango.
        return self._pl_period_label(self.date_from, self.date_to)

    @staticmethod
    def _column_groups(columns):
        """Corridas contiguas de col['group'] para la 1ª fila del encabezado."""
        groups = []
        for col in columns:
            label = col.get('group') or ''
            if groups and groups[-1]['label'] == label:
                groups[-1]['colspan'] += 1
            else:
                groups.append({'label': label, 'colspan': 1})
        return groups

    def _get_columns(self):
        """[{'key','label','type','group'}] — type: text | text_right | date | monetary."""
        self.ensure_one()
        if self._is_structured():
            return self._pl_columns()
        if self.report_type == 'partner_ledger':
            cols = [
                {'key': 'journal', 'label': 'Diario', 'type': 'text'},
                {'key': 'account', 'label': 'Cuenta', 'type': 'text'},
                {'key': 'date', 'label': 'Fecha de factura', 'type': 'date'},
                {'key': 'date_maturity', 'label': 'Fecha límite', 'type': 'date'},
                {'key': 'matching', 'label': 'Conciliación', 'type': 'text'},
                {'key': 'debit', 'label': 'Deber', 'type': 'monetary'},
                {'key': 'credit', 'label': 'Haber', 'type': 'monetary'},
                {'key': 'amount_currency', 'label': 'Moneda del importe',
                 'type': 'text_right'},
                {'key': 'balance', 'label': 'Balance', 'type': 'monetary'},
            ]
        elif self.report_type == 'general_ledger':
            cols = [
                {'key': 'journal', 'label': 'Diario', 'type': 'text'},
                {'key': 'date', 'label': 'Fecha', 'type': 'date'},
                {'key': 'partner', 'label': 'Empresa', 'type': 'text'},
                {'key': 'label', 'label': 'Etiqueta', 'type': 'text'},
                {'key': 'debit', 'label': 'Deber', 'type': 'monetary'},
                {'key': 'credit', 'label': 'Haber', 'type': 'monetary'},
                {'key': 'amount_currency', 'label': 'Moneda del importe',
                 'type': 'text_right'},
                {'key': 'balance', 'label': 'Balance', 'type': 'monetary'},
            ]
        else:
            labels = self._aged_bucket_labels()
            cols = (
                [{'key': 'date', 'label': 'Fecha de factura', 'type': 'date'}]
                + [{'key': k, 'label': labels[k], 'type': 'monetary'}
                   for k in AGED_BUCKET_KEYS]
                + [{'key': 'total', 'label': 'Total', 'type': 'monetary'}]
            )
        group = self._header_period_label()
        for col in cols:
            col['group'] = group
        return cols

    # ------------------------------------------------------------------
    # Contrato de datos principal
    # ------------------------------------------------------------------
    def get_report_data(self):
        """{'header': {...}, 'groups': [...], 'totals': {...}}.

        groups: [{'key': int, 'name': str, 'values': {col_key: cell}}]
        cell:   {'display': str, 'value': num|str, 'class': str}
        El detalle por grupo NO viaja acá: se pide lazy con get_group_lines().
        """
        self.ensure_one()
        self._check_config()
        self._store_screen_companies()
        if self._is_structured():
            groups, totals = self._pl_groups()
        elif self._is_aged():
            groups, totals = self._aged_groups()
        else:
            groups, totals = self._ledger_groups()

        period_label = self._header_period_label()
        end_date = self.date_at if self._is_aged() else self.date_to

        has_unposted = bool(self.env['account.move'].search_count([
            ('state', '=', 'draft'),
            ('company_id', 'child_of', self._get_companies().ids),
            ('date', '<=', end_date),
        ], limit=1))

        header = {
            'report_type': self.report_type,
            'title': REPORT_TITLES[self.report_type],
            'company_name': ', '.join(
                self._get_companies().mapped('display_name')),
            'currency_name': self._currency().name,
            'period_label': period_label,
            'date_from': fields.Date.to_string(self.date_from) or False,
            'date_to': fields.Date.to_string(self.date_to) or False,
            'date_at': fields.Date.to_string(self.date_at) or False,
            'target_move': self.target_move,
            'account_type_filter': self.account_type_filter,
            'unreconciled_only': self.unreconciled_only,
            'period_length': self.period_length,
            'based_on': self.based_on,
            'show_details': self.show_details,
            'is_aged': self._is_aged(),
            'is_structured': self._is_structured(),
            'has_unposted': has_unposted,
            'fy_last_month': int(self._main_company().fiscalyear_last_month
                                 or 12),
            'fy_last_day': int(self._main_company().fiscalyear_last_day
                               or 31),
            'comparison_mode': self.comparison_mode,
            'comparison_periods': self.comparison_periods,
            'period_order': self.period_order,
            'show_variation': self.show_variation,
            'show_percent_base': self.show_percent_base,
            'show_period_total': self.show_period_total,
            'has_percent_base': bool(self._pl_base_line())
            if self._is_structured() else False,
            'comparison_date_from': fields.Date.to_string(
                self.comparison_date_from) or False,
            'comparison_date_to': fields.Date.to_string(
                self.comparison_date_to) or False,
            'currency_symbol': self._currency().symbol,
            'structure_id': (self._pl_structure().id or False)
            if self._is_structured() else False,
            'structure_options': self._pl_structure_options()
            if self._is_structured() else [],
            'analytic_ids': self.analytic_account_ids.ids,
            'analytic_options': self._pl_analytic_options()
            if self.report_type == 'profit_loss' else [],
        }
        columns = self._get_columns()
        header['columns'] = columns
        header['column_groups'] = self._column_groups(columns)
        header['hidden_column_keys'] = clean_column_keys(
            self.hidden_column_keys, [col['key'] for col in columns]) \
            if self.report_type in COLUMN_REPORTS else ''
        return {'header': header, 'groups': groups, 'totals': totals}

    @api.model
    def get_or_create_report_data(self, wizard_id=None, report_type=None):
        """La pantalla puede recargarse (F5, cambio de compañía) y perder el
        wizard: los params del client action no sobreviven al reload y el
        registro transient puede ser aspirado. Restaura el wizard si existe;
        si no, crea uno nuevo con defaults (incluidas las compañías activas
        del momento) y devuelve los datos junto con el wizard_id vigente."""
        wizard = self.browse(wizard_id).exists() if wizard_id else self.browse()
        if not wizard:
            vals = {}
            ctx = {}
            if report_type in dict(self._fields['report_type'].selection):
                vals['report_type'] = report_type
                # default_get usa el contexto para los defaults por tipo
                # (ej. rango mensual del Estado de resultados).
                ctx['default_report_type'] = report_type
            wizard = self.with_context(**ctx).create(vals)
        else:
            wizard._sync_with_company_switcher()
        data = wizard.get_report_data()
        data['wizard_id'] = wizard.id
        return data

    def get_group_lines(self, group_keys=None):
        """Detalle (apuntes) por grupo: {group_key: [line, ...]}.

        line = {'name': str, 'is_initial': bool, 'values': {col_key: cell}}.
        group_keys=None devuelve TODOS los grupos (Desplegar todo / export).
        """
        self.ensure_one()
        self._check_config()
        if self._is_structured():
            return self._pl_lines(group_keys)
        if self._is_aged():
            return self._aged_lines(group_keys)
        return self._ledger_lines(group_keys)

    def set_view_state(self, filter_text, hidden_column_keys):
        """La pantalla persiste su estado (buscador, columnas ocultas) justo
        antes de exportar, para que el PDF/Excel reflejen lo que se ve."""
        self.ensure_one()
        self.write({
            'filter_text': filter_text or False,
            'hidden_column_keys': hidden_column_keys or False,
        })
        return True

    def get_export_data(self):
        """Payload común para PDF y Excel: mismos datos que la pantalla,
        aplicando también el buscador y las columnas ocultas."""
        self.ensure_one()
        self = self._in_screen_companies()
        data = self.get_report_data()
        header = data['header']
        header['filter_text'] = self.filter_text or ''

        hidden = set((self.hidden_column_keys or '').split(',')) - {''}
        if hidden:
            header['columns'] = [
                c for c in header['columns'] if c['key'] not in hidden]
        header['column_groups'] = self._column_groups(header['columns'])

        is_pl = self._is_structured()
        text = (self.filter_text or '').strip().upper()
        filtered = bool(text)
        if filtered and not is_pl:
            # Filtrar grupos rompería las fórmulas del Estado de resultados:
            # ahí el buscador aplica solo al detalle (más abajo).
            data['groups'] = [
                g for g in data['groups'] if text in (g['name'] or '').upper()]
            data['totals'] = {
                col['key']: self._money_cell(sum(
                    (g['values'].get(col['key']) or {}).get('value') or 0.0
                    for g in data['groups']))
                for col in header['columns'] if col['type'] == 'monetary'
            }

        lines_by_group = {}
        if self.show_details:
            keys = [g['key'] for g in data['groups']] \
                if (filtered and not is_pl) else None
            lines_by_group = self.get_group_lines(keys)
            if filtered and is_pl:
                lines_by_group = {
                    key: [ln for ln in lines
                          if text in (ln.get('name') or '').upper()]
                    for key, lines in lines_by_group.items()
                }
        return {'data': data, 'lines_by_group': lines_by_group}

    def update_filters(self, values):
        """La pantalla cambia filtros sin cerrar el reporte."""
        self.ensure_one()
        vals = {k: v for k, v in (values or {}).items() if k in UPDATABLE_FIELDS}
        for key in ('date_from', 'date_to', 'date_at',
                    'comparison_date_from', 'comparison_date_to'):
            if key in vals and not vals[key]:
                vals.pop(key)
        if 'period_length' in vals:
            vals['period_length'] = max(int(vals['period_length'] or 30), 1)
        if 'comparison_periods' in vals:
            vals['comparison_periods'] = max(
                int(vals['comparison_periods'] or 1), 0)
        if 'analytic_account_ids' in vals:
            ids = [int(i) for i in (vals['analytic_account_ids'] or [])]
            vals['analytic_account_ids'] = [(6, 0, ids)]
        if vals:
            self.write(vals)
            self._remember_filters()
        return self.get_report_data()

    # ------------------------------------------------------------------
    # Libros mayores (por empresa / por cuenta)
    # ------------------------------------------------------------------
    def _ledger_group_field(self):
        return 'partner_id' if self.report_type == 'partner_ledger' \
            else 'account_id'

    def _ledger_init_map(self, keys=None):
        """{group_key: saldo inicial} antes de date_from.

        Cuentas de resultado (Libro mayor): el saldo inicial arranca en el
        inicio del ejercicio fiscal de date_from, no arrastra años anteriores.
        """
        AML = self.env['account.move.line']
        gfield = self._ledger_group_field()
        base = self._common_domain() + self._ledger_account_domain()
        if keys is not None:
            base += [(gfield, 'in', [k or False for k in keys])]
        init = defaultdict(float)
        if self.report_type == 'partner_ledger':
            domains = [base + [('date', '<', self.date_from)]]
        else:
            fy_start = self._main_company().compute_fiscalyear_dates(
                self.date_from)['date_from']
            domains = [
                base + [('date', '<', self.date_from),
                        ('account_id.account_type', 'not in', NO_CARRY_TYPES)],
                base + [('date', '<', self.date_from),
                        ('date', '>=', fy_start),
                        ('account_id.account_type', 'in', NO_CARRY_TYPES)],
            ]
        for domain in domains:
            for rec, balance in AML._read_group(domain, [gfield], ['balance:sum']):
                init[rec.id if rec else 0] += balance or 0.0
        return init

    def _ledger_group_label(self, key, record):
        if self.report_type == 'partner_ledger':
            return self._partner_label(record)
        if not record:
            return 'Sin cuenta'
        return '%s %s' % (record.code or '', record.name or '')

    def _ledger_groups(self):
        AML = self.env['account.move.line']
        gfield = self._ledger_group_field()
        currency = self._currency()
        base = self._common_domain() + self._ledger_account_domain()
        period_domain = base + [('date', '>=', self.date_from),
                                ('date', '<=', self.date_to)]

        init_map = self._ledger_init_map()
        period = {}
        records = {}
        for rec, debit, credit, balance in AML._read_group(
                period_domain, [gfield],
                ['debit:sum', 'credit:sum', 'balance:sum']):
            key = rec.id if rec else 0
            period[key] = (debit or 0.0, credit or 0.0, balance or 0.0)
            records[key] = rec

        all_keys = set(period) | set(init_map)
        missing = [k for k in all_keys if k not in records and k]
        if missing:
            model = 'res.partner' if gfield == 'partner_id' else 'account.account'
            for rec in self.env[model].browse(missing):
                records[rec.id] = rec

        groups = []
        total_debit = total_credit = total_balance = 0.0
        for key in all_keys:
            debit, credit, pbalance = period.get(key, (0.0, 0.0, 0.0))
            balance = init_map.get(key, 0.0) + pbalance
            if currency.is_zero(debit) and currency.is_zero(credit) \
                    and currency.is_zero(balance):
                continue
            total_debit += debit
            total_credit += credit
            total_balance += balance
            groups.append({
                'key': key,
                'name': self._ledger_group_label(key, records.get(key)),
                'values': {
                    'debit': self._money_cell(debit),
                    'credit': self._money_cell(credit),
                    'balance': self._money_cell(balance),
                },
            })
        groups.sort(key=lambda g: (g['key'] == 0, (g['name'] or '').upper()))
        totals = {
            'debit': self._money_cell(total_debit),
            'credit': self._money_cell(total_credit),
            'balance': self._money_cell(total_balance),
        }
        return groups, totals

    def _ledger_lines(self, group_keys=None):
        AML = self.env['account.move.line']
        gfield = self._ledger_group_field()
        currency = self._currency()
        is_partner = self.report_type == 'partner_ledger'
        base = self._common_domain() + self._ledger_account_domain()
        domain = base + [('date', '>=', self.date_from),
                         ('date', '<=', self.date_to)]
        if group_keys is not None:
            domain += [(gfield, 'in', [k or False for k in group_keys])]

        init_map = self._ledger_init_map(group_keys)
        lines_by_group = defaultdict(list)
        running = dict(init_map)
        for line in AML.search(domain, order='date asc, id asc'):
            rec = line[gfield]
            key = rec.id if rec else 0
            running[key] = running.get(key, 0.0) + line.balance
            if line.currency_id and line.currency_id != currency:
                amount_cur = formatLang(self.env, line.amount_currency,
                                        currency_obj=line.currency_id)
            else:
                amount_cur = ''
            values = {
                'journal': self._text_cell(line.journal_id.code),
                'date': self._text_cell(self._fmt_date(line.date)),
                'debit': self._money_cell(line.debit),
                'credit': self._money_cell(line.credit),
                'amount_currency': self._text_cell(amount_cur),
                'balance': self._money_cell(running[key]),
            }
            if is_partner:
                values.update({
                    'account': self._text_cell(line.account_id.code),
                    'date_maturity': self._text_cell(
                        self._fmt_date(line.date_maturity)),
                    'matching': self._text_cell(line.matching_number or ''),
                })
            else:
                values.update({
                    'partner': self._text_cell(
                        line.partner_id.name if line.partner_id else ''),
                    'label': self._text_cell(line.name or line.ref or ''),
                })
            lines_by_group[key].append({
                'name': line.move_id.name or '/',
                'move_id': line.move_id.id,
                'is_initial': False,
                'values': values,
            })

        # Fila de saldo inicial al comienzo de cada grupo (si no es cero).
        result = {}
        keys = set(lines_by_group) | {
            k for k, v in init_map.items() if not currency.is_zero(v)}
        for key in keys:
            rows = lines_by_group.get(key, [])
            init = init_map.get(key, 0.0)
            if not currency.is_zero(init):
                rows.insert(0, {
                    'name': 'Saldo inicial',
                    'is_initial': True,
                    'values': {'balance': self._money_cell(init)},
                })
            result[key] = rows
        return result

    # ------------------------------------------------------------------
    # Cuentas vencidas (por cobrar / por pagar)
    # ------------------------------------------------------------------
    def _aged_residual_lines(self):
        """[(apunte, residual en moneda de la compañía al date_at)].

        Con date_at >= hoy alcanza amount_residual. Para fechas pasadas se
        reconstruye el residual restando las conciliaciones parciales con
        max_date <= date_at.
        """
        account_type = 'asset_receivable' \
            if self.report_type == 'aged_receivable' else 'liability_payable'
        AML = self.env['account.move.line']
        currency = self._currency()
        domain = self._common_domain() + [
            ('account_id.account_type', '=', account_type),
            ('date', '<=', self.date_at),
        ]
        today = fields.Date.context_today(self)
        if self.date_at >= today:
            lines = AML.search(domain + [('amount_residual', '!=', 0)])
            return [(line, line.amount_residual) for line in lines]

        lines = AML.search(domain)
        if not lines:
            return []
        partials = self.env['account.partial.reconcile'].search([
            ('max_date', '<=', self.date_at),
            '|',
            ('debit_move_id', 'in', lines.ids),
            ('credit_move_id', 'in', lines.ids),
        ])
        debit_recon = defaultdict(float)
        credit_recon = defaultdict(float)
        for partial in partials:
            debit_recon[partial.debit_move_id.id] += partial.amount
            credit_recon[partial.credit_move_id.id] += partial.amount
        result = []
        for line in lines:
            residual = line.balance \
                - debit_recon.get(line.id, 0.0) \
                + credit_recon.get(line.id, 0.0)
            if not currency.is_zero(residual):
                result.append((line, residual))
        return result

    def _aged_bucket_key(self, line):
        due = line.date_maturity if self.based_on == 'date_maturity' \
            else line.date
        due = due or line.date
        diff = (self.date_at - due).days
        if diff <= 0:
            return 'not_due'
        p = max(self.period_length or 30, 1)
        index = min((diff - 1) // p + 1, 5)
        return AGED_BUCKET_KEYS[index]

    def _aged_line_amounts(self):
        """[(apunte, bucket_key, importe con signo de presentación)]."""
        sign = 1 if self.report_type == 'aged_receivable' else -1
        return [(line, self._aged_bucket_key(line), sign * residual)
                for line, residual in self._aged_residual_lines()]

    def _aged_groups(self):
        currency = self._currency()
        sums = defaultdict(lambda: defaultdict(float))
        partners = {}
        for line, bucket, amount in self._aged_line_amounts():
            key = line.partner_id.id if line.partner_id else 0
            partners.setdefault(key, line.partner_id)
            sums[key][bucket] += amount
            sums[key]['total'] += amount

        groups = []
        totals_acc = defaultdict(float)
        for key, buckets in sums.items():
            if currency.is_zero(buckets['total']) and all(
                    currency.is_zero(buckets[b]) for b in AGED_BUCKET_KEYS):
                continue
            values = {}
            for bucket in (*AGED_BUCKET_KEYS, 'total'):
                values[bucket] = self._money_cell(buckets[bucket])
                totals_acc[bucket] += buckets[bucket]
            groups.append({
                'key': key,
                'name': self._partner_label(partners.get(key)),
                'values': values,
            })
        groups.sort(key=lambda g: (g['key'] == 0, (g['name'] or '').upper()))
        totals = {bucket: self._money_cell(totals_acc[bucket])
                  for bucket in (*AGED_BUCKET_KEYS, 'total')}
        return groups, totals

    def _aged_lines(self, group_keys=None):
        result = defaultdict(list)
        keys = set(group_keys) if group_keys is not None else None
        for line, bucket, amount in self._aged_line_amounts():
            key = line.partner_id.id if line.partner_id else 0
            if keys is not None and key not in keys:
                continue
            invoice_date = line.move_id.invoice_date or line.date
            values = {
                'date': self._text_cell(self._fmt_date(invoice_date)),
                bucket: self._money_cell(amount),
                'total': self._money_cell(amount),
            }
            result[key].append({
                'name': line.move_id.name or '/',
                'move_id': line.move_id.id,
                'is_initial': False,
                'values': values,
            })
        return dict(result)

    # ------------------------------------------------------------------
    # Drilldown a los apuntes (estilo Enterprise)
    # ------------------------------------------------------------------
    def action_open_cell(self, group_key, col_key=None, line_key=None):
        """act_window con los apuntes que componen la celda clickeada.

        group_key: fila de grupo (contacto/cuenta/línea de estructura).
        col_key: en vencidas acota al tramo; en Estado de resultados define
        período y subcolumna analítica. line_key: cuenta puntual del detalle
        del Estado de resultados."""
        self.ensure_one()
        self._check_config()
        if self._is_structured():
            return self._pl_open_cell(group_key, col_key, line_key)
        if self._is_aged():
            keys = None if not col_key or col_key == 'total' else {col_key}
            ids = [
                line.id
                for line, bucket, _amount in self._aged_line_amounts()
                if (line.partner_id.id if line.partner_id else 0) == group_key
                and (keys is None or bucket in keys)
            ]
            domain = [('id', 'in', ids)]
        else:
            gfield = self._ledger_group_field()
            domain = self._common_domain() + self._ledger_account_domain() + [
                ('date', '>=', self.date_from),
                ('date', '<=', self.date_to),
                (gfield, '=', group_key or False),
            ]
        if self.report_type == 'general_ledger':
            record = self.env['account.account'].browse(group_key)
            label = self._ledger_group_label(
                group_key, record if group_key and record.exists() else None)
        else:
            record = self.env['res.partner'].browse(group_key)
            label = self._partner_label(
                record if group_key and record.exists() else None)
        return self._moves_action(label, domain)

    def _moves_action(self, label, domain):
        """act_window de apuntes para el drilldown.

        Odoo 17 usa 'tree' como view_mode; 18+ usa 'list'. La clave 'views'
        es obligatoria cuando la acción se pasa como dict a doAction()."""
        list_mode = 'tree' if release.version_info[0] < 18 else 'list'
        view = self.env.ref(
            'l10n_ar_financial_reports_ce.view_move_line_list_report',
            raise_if_not_found=False)
        return {
            'type': 'ir.actions.act_window',
            'name': 'Apuntes - %s' % label,
            'res_model': 'account.move.line',
            'view_mode': '%s,form' % list_mode,
            'views': [[view.id if view else False, list_mode],
                      [False, 'form']],
            'domain': domain,
            'target': 'current',
            'context': {'create': False},
        }

    # ------------------------------------------------------------------
    # Estado de resultados (estructura configurable, comparación de
    # períodos y subcolumnas por cuenta analítica)
    # ------------------------------------------------------------------
    def _structure_kind(self):
        return 'balance_sheet' if self.report_type == 'balance_sheet' \
            else 'profit_loss'

    def _pl_structure(self):
        kind = self._structure_kind()
        if self.structure_id and self.structure_id.report_kind == kind:
            return self.structure_id
        return self.env['l10n_ar.pl.structure']._default_for(
            kind, self._structure_company())

    def _structure_company(self):
        """Empresa que define qué estructura se usa: la activa si está
        entre las del reporte; si no, la primera de ellas."""
        companies = self._get_companies()
        if self.env.company in companies:
            return self.env.company
        return companies[0]

    def _pl_structure_options(self):
        structures = self.env['l10n_ar.pl.structure']._available_for(
            self._structure_kind(), self._structure_company())
        current = self._pl_structure()
        return [{'id': s.id, 'name': s.name}
                for s in (structures | current)]

    def _pl_analytics(self):
        """Subcolumnas analíticas: solo en el Estado de resultados (los
        saldos acumulados del balance no se abren por analítica)."""
        if self.report_type == 'profit_loss':
            return self.analytic_account_ids
        return self.env['account.analytic.account']

    def _pl_analytic_options(self):
        """Cuentas analíticas ofrecidas en la toolbar, con su plan (para
        agrupar y filtrar como Enterprise). Se lee vía read(): el nombre del
        many2one se resuelve aunque el usuario no tenga acceso directo al
        modelo de planes. Vacío si no puede leer las cuentas analíticas."""
        try:
            records = self.env['account.analytic.account'].search(
                [], order='name', limit=500)
            options = []
            for row in records.read(['display_name', 'plan_id']):
                plan = row.get('plan_id')
                plan_id = plan[0] if plan else 0
                plan_name = (plan[1] if plan else '') or 'Sin plan'
                options.append({
                    'id': row['id'],
                    'name': row['display_name'],
                    'plan_id': plan_id,
                    'plan_name': plan_name,
                })
            options.sort(key=lambda o: ((o['plan_name'] or '').upper(),
                                        (o['name'] or '').upper()))
            return options
        except Exception:
            return []

    def _pl_period_label(self, date_from, date_to):
        next_day = date_to + timedelta(days=1)
        if date_from.day == 1 and next_day.day == 1 \
                and (date_from.year, date_from.month) == (date_to.year, date_to.month):
            return format_date(self.env, date_from, date_format='MMM yyyy')
        if (date_from.month, date_from.day) == (1, 1) \
                and (date_to.month, date_to.day) == (12, 31) \
                and date_from.year == date_to.year:
            return str(date_from.year)
        return '%s - %s' % (self._fmt_date(date_from), self._fmt_date(date_to))

    def _pl_periods(self):
        """[(label, date_from, date_to)] ordenados según period_order
        (desc = período base primero, como Enterprise)."""
        df, dt = self.date_from, self.date_to
        n = max(self.comparison_periods or 0, 0)
        periods = [(df, dt)]
        if self.comparison_mode == 'previous_period':
            periods += previous_periods(df, dt, count=n)
        elif self.comparison_mode == 'ytd':
            # Año a la fecha: los períodos anteriores del mismo ejercicio
            # (con un mes elegido, mes a mes desde que empezó).
            fy_start = self._main_company().compute_fiscalyear_dates(
                dt)['date_from']
            periods += previous_periods(df, dt, not_before=fy_start)
        elif self.comparison_mode == 'same_last_year':
            for i in range(1, n + 1):
                periods.append((df - relativedelta(years=i),
                                dt - relativedelta(years=i)))
        elif self.comparison_mode == 'custom' and self.comparison_date_from \
                and self.comparison_date_to:
            periods.append((self.comparison_date_from,
                            self.comparison_date_to))
        result = [(self._pl_period_label(p[0], p[1]), p[0], p[1])
                  for p in periods]
        if self.period_order == 'asc':
            result.reverse()
        return result

    def _pl_columns(self):
        periods = self._pl_periods()
        analytics = self._pl_analytics()
        variation_of = {int(key[1:-2])
                        for key, _cur, _prev in self._pl_variation_pairs()}
        share_keys = {key for key, _cur in self._pl_share_pairs()}
        cols = []
        for pi, (label, _df, _dt) in enumerate(periods):
            if analytics:
                for analytic in analytics:
                    cols.append({
                        'key': 'p%d_a%d' % (pi, analytic.id),
                        'label': analytic.display_name,
                        'type': 'monetary', 'group': label,
                    })
                cols.append({'key': 'p%d_t' % pi, 'label': 'Total',
                             'type': 'monetary', 'group': label})
            else:
                cols.append({'key': 'p%d' % pi, 'label': 'Balance',
                             'type': 'monetary', 'group': label})
            if 'p%d_s' % pi in share_keys:
                cols.append({'key': 'p%d_s' % pi, 'label': '% s/ventas',
                             'type': 'percent', 'group': label})
            if pi in variation_of:
                cols.append({'key': 'p%d_v' % pi, 'label': '%',
                             'type': 'percent', 'group': label})
        totals = self._pl_total_specs()
        if totals:
            if analytics:
                for analytic in analytics:
                    cols.append({
                        'key': 'pt_a%d' % analytic.id,
                        'label': analytic.display_name,
                        'type': 'monetary', 'group': 'Total'})
                cols.append({'key': 'pt_t', 'label': 'Total',
                             'type': 'monetary', 'group': 'Total'})
            else:
                cols.append({'key': 'pt', 'label': 'Balance',
                             'type': 'monetary', 'group': 'Total'})
            if 'pt_s' in share_keys:
                cols.append({'key': 'pt_s', 'label': '% s/ventas',
                             'type': 'percent', 'group': 'Total'})
        return cols

    def _pl_total_specs(self):
        """{clave_total: [claves que suma]}; vacío si no corresponde.

        Solo Estado de resultados comparando períodos contiguos (períodos
        anteriores o año a la fecha, donde el total es el acumulado).
        En la Hoja de balance los saldos son acumulados y sumarlos no tiene
        sentido; tampoco sumar años o fechas sueltas."""
        if (self.report_type != 'profit_loss' or not self.show_period_total
                or self.comparison_mode not in ('previous_period', 'ytd')):
            return {}
        count = len(self._pl_periods())
        lines = self._pl_structure().line_ids
        if count < 2 or any(
                line.line_type == 'accounts'
                and (line.balance_mode or 'period') != 'period'
                for line in lines):
            return {}
        return total_specs(count, self._pl_analytics().ids)

    def _pl_base_line(self):
        """Línea que vale 100 % en la columna "% s/ventas"."""
        structure = self._pl_structure()
        code = (getattr(structure, 'percent_base_code', False) or '').strip()
        if not code:
            return False
        return structure.line_ids.filtered(lambda l: l.code == code)[:1]

    def _pl_share_pairs(self):
        """[(key_columna_%, key_importe)] por período. Con subcolumnas
        analíticas se calcula sobre el Total del período."""
        if not self.show_percent_base or not self._pl_base_line():
            return []
        suffix = '_t' if self._pl_analytics() else ''
        pairs = [('p%d_s' % pi, 'p%d%s' % (pi, suffix))
                 for pi in range(len(self._pl_periods()))]
        if self._pl_total_specs():
            pairs.append(('pt_s', 'pt' + suffix))
        return pairs

    def _pl_share_cell(self, value, base):
        share = share_of_base(value, base)
        if share is None:
            return {'display': '', 'value': None}
        return {
            'display': '%s %%' % formatLang(self.env, share, digits=1),
            'value': share,
            'class': 'o_arfr_zero' if not share else '',
        }

    def _pl_variation_pairs(self):
        """[(key_variación, key_actual, key_anterior)] por período comparado.

        Cada período se compara contra el cronológicamente anterior (el
        siguiente en la lista si el orden es descendente, el previo si es
        ascendente); el más antiguo no tiene variación. Con subcolumnas
        analíticas la variación se calcula sobre el Total del período."""
        if not self.show_variation or self.comparison_mode == 'none':
            return []
        periods = self._pl_periods()
        suffix = '_t' if self._pl_analytics() else ''
        step = 1 if self.period_order != 'asc' else -1
        pairs = []
        for pi in range(len(periods)):
            prev = pi + step
            if 0 <= prev < len(periods):
                pairs.append(('p%d_v' % pi,
                              'p%d%s' % (pi, suffix),
                              'p%d%s' % (prev, suffix)))
        return pairs

    def _pct_cell(self, current, previous):
        """Celda de variación porcentual de current contra previous."""
        if current is None or previous is None:
            return {'display': '', 'value': None}
        currency = self._currency()
        if currency.is_zero(previous):
            if currency.is_zero(current):
                return {'display': '', 'value': None}
            return {'display': 'n/a', 'value': None, 'class': 'o_arfr_zero'}
        value = (current - previous) / abs(previous) * 100.0
        cls = 'o_arfr_zero'
        if value > 0.05:
            cls = 'text-success'
        elif value < -0.05:
            cls = 'text-danger'
        return {
            'display': '%s %%' % formatLang(self.env, value, digits=1),
            'value': round(value, 4),
            'class': cls,
        }

    def _pl_col_specs(self):
        """{col_key: (period_index, analytic_id | None)} — None = total
        del período completo."""
        periods = self._pl_periods()
        analytics = self._pl_analytics()
        specs = {}
        for pi in range(len(periods)):
            if analytics:
                for analytic in analytics:
                    specs['p%d_a%d' % (pi, analytic.id)] = (pi, analytic.id)
                specs['p%d_t' % pi] = (pi, None)
            else:
                specs['p%d' % pi] = (pi, None)
        return specs

    @staticmethod
    def _pl_distribution_ids(key):
        """Ids de cuenta analítica de una clave de analytic_distribution
        (puede ser '12' o el combo multi-plan '12,34')."""
        ids = []
        for part in str(key).split(','):
            part = part.strip()
            if part.isdigit():
                ids.append(int(part))
        return ids

    def _pl_mode_range(self, periods, pi, mode):
        """(date_from | None, date_to) del período pi según el modo de saldo
        de la línea. None = sin cota inferior (saldos acumulados)."""
        _label, period_from, period_to = periods[pi]
        if mode == 'cumulative':
            return None, period_to
        if mode in ('fy', 'before_fy'):
            fy_start = self._main_company().compute_fiscalyear_dates(
                period_to)['date_from']
            if mode == 'fy':
                return fy_start, period_to
            return None, fy_start - timedelta(days=1)
        return period_from, period_to  # 'period'

    @staticmethod
    def _pl_plan_of(analytics):
        """{id de cuenta analítica: id de su plan raíz}."""
        return {
            analytic.id: (analytic.root_plan_id or analytic.plan_id).id
            for analytic in analytics
        }

    def _pl_compute(self):
        """Núcleo de los reportes estructurados (Estado de resultados y
        Hoja de balance).

        Devuelve dict con: structure, periods, line_accounts {line_id:
        {account_id}}, acc_info {account_id: (code, name)}, acc_vals
        {(account_id, pi, balance_mode): balance} y acc_an_vals
        {(account_id, pi, analytic_id): balance}; con analytic_id None,
        el total de las cuentas elegidas. El matcheo de prefijos se
        hace POR compañía (en 18/19 account.account.code es
        company-dependent)."""
        self.ensure_one()
        structure = self._pl_structure()
        periods = self._pl_periods()
        analytics = self._pl_analytics()
        an_ids = set(analytics.ids)
        plan_of = self._pl_plan_of(analytics)
        AML = self.env['account.move.line']
        span_from = min(p[1] for p in periods)
        span_to = max(p[2] for p in periods)

        acc_lines = structure.line_ids.filtered(
            lambda l: l.line_type == 'accounts')
        prefix_map = {
            line.id: [p.strip() for p in (line.account_prefixes or '').split(',')
                      if p.strip()]
            for line in acc_lines
        }
        rules = [{
            'id': line.id,
            'mode': line.balance_mode,
            'prefixes': prefix_map[line.id],
            'account_ids': set(line.account_ids.ids),
            'tag_ids': set(line.account_tag_ids.ids),
        } for line in acc_lines]
        modes = set(acc_lines.mapped('balance_mode')) or {'period'}
        # Los saldos acumulados necesitan también la historia previa al span.
        unbounded = bool(modes - {'period'})
        line_accounts = defaultdict(set)
        acc_info = {}
        acc_vals = defaultdict(float)
        acc_an_vals = defaultdict(float)

        def period_indexes(day):
            return [i for i, (_l, pdf, pdt) in enumerate(periods)
                    if pdf <= day <= pdt]

        companies = self._get_companies()
        top = top_level_ids({
            company.id: company.sudo().parent_ids.ids
            for company in companies})
        for company in companies.filtered(lambda c: c.id in top):
            base = [
                ('company_id', 'child_of', company.id),
                ('parent_state', 'in', self._get_states()),
                ('display_type', 'not in', ('line_section', 'line_note')),
            ]
            match_domain = base + [('date', '<=', span_to)]
            if not unbounded:
                match_domain += [('date', '>=', span_from)]
            matched_here = set()
            for account, _balance in AML._read_group(
                    match_domain, ['account_id'], ['balance:sum']):
                if not account:
                    continue
                account_c = account.with_company(company)
                code = account_c.code or ''
                for line_id in matching_lines(
                        rules, code, account.id, set(account.tag_ids.ids)):
                    line_accounts[line_id].add(account.id)
                    matched_here.add(account.id)
                    acc_info.setdefault(
                        account.id, (code, account_c.name or ''))
            if not matched_here:
                continue
            # Cuentas por modo de saldo (evita computar acumulados sobre
            # cuentas que solo participan por movimientos del período).
            mode_accounts = defaultdict(set)
            for line in acc_lines:
                mode_accounts[line.balance_mode] |= \
                    line_accounts[line.id] & matched_here
            if analytics:
                # Solo Estado de resultados (modo 'period'): un search_read
                # sobre el span; bucketing por período y split de
                # analytic_distribution en Python (los dominios sobre el
                # campo JSON no son consistentes 17/18/19).
                rows = AML.search_read(
                    base + [('date', '>=', span_from),
                            ('date', '<=', span_to),
                            ('account_id', 'in', list(matched_here))],
                    ['date', 'account_id', 'balance', 'analytic_distribution'])
                for row in rows:
                    indexes = period_indexes(row['date'])
                    if not indexes:
                        continue
                    account_id = row['account_id'][0]
                    balance = row['balance'] or 0.0
                    distribution = [
                        (self._pl_distribution_ids(key), pct)
                        for key, pct in
                        (row['analytic_distribution'] or {}).items()]
                    parts = []
                    for ids, pct in distribution:
                        for analytic_id in ids:
                            if analytic_id in an_ids:
                                parts.append(
                                    (analytic_id,
                                     balance * (pct or 0.0) / 100.0))
                    selected = balance * selected_share(distribution, plan_of)
                    for pi in indexes:
                        acc_vals[(account_id, pi, 'period')] += balance
                        acc_an_vals[(account_id, pi, None)] += selected
                        for analytic_id, amount in parts:
                            acc_an_vals[(account_id, pi, analytic_id)] += amount
            else:
                for pi in range(len(periods)):
                    for mode in modes:
                        accounts = mode_accounts.get(mode)
                        if not accounts:
                            continue
                        date_from, date_to = self._pl_mode_range(
                            periods, pi, mode)
                        domain = base + [
                            ('date', '<=', date_to),
                            ('account_id', 'in', list(accounts)),
                        ]
                        if date_from:
                            domain += [('date', '>=', date_from)]
                        for account, balance in AML._read_group(
                                domain, ['account_id'], ['balance:sum']):
                            if account:
                                acc_vals[(account.id, pi, mode)] += \
                                    balance or 0.0
        return {
            'structure': structure,
            'periods': periods,
            'by_analytic': bool(analytics),
            'line_accounts': line_accounts,
            'acc_info': acc_info,
            'acc_vals': acc_vals,
            'acc_an_vals': acc_an_vals,
        }

    def _pl_raw_by_line(self, comp):
        """{line_id: {col_key: importe | None}} de todas las líneas."""
        currency = self._currency()
        col_specs = self._pl_col_specs()
        totals = self._pl_total_specs()
        raw_by_line = {}
        values_by_code = {}
        formula_lines = {}
        for line in comp['structure'].line_ids:
            raw_vals = {}
            if line.line_type == 'formula':
                formula_lines[line.code] = line
                continue
            if line.line_type == 'title':
                # Título de sección: sin importes ni detalle.
                raw_vals = {key: None for key in list(col_specs) + list(totals)}
            elif line.line_type == 'accounts':
                ids = comp['line_accounts'].get(line.id, set())
                mode = line.balance_mode or 'period'
                sign = 1.0 if line.sign == 'debit' else -1.0
                for key, (pi, analytic_id) in col_specs.items():
                    if analytic_id is None and not comp['by_analytic']:
                        raw = sum(comp['acc_vals'].get((a, pi, mode), 0.0)
                                  for a in ids)
                    else:
                        raw = sum(
                            comp['acc_an_vals'].get((a, pi, analytic_id), 0.0)
                            for a in ids)
                    # Signo de presentación según la línea (haber/debe
                    # positivo). Redondear ANTES de las fórmulas para que
                    # los totales cierren.
                    raw_vals[key] = currency.round(sign * raw)
                for key, parts in totals.items():
                    raw_vals[key] = currency.round(
                        sum(raw_vals[part] for part in parts))
            raw_by_line[line.id] = raw_vals
            values_by_code[line.code] = raw_vals

        # Las fórmulas se calculan después, en orden de dependencias: pueden
        # usar líneas que están más abajo.
        rounders = {
            code: (currency.round if line.figure_type == 'monetary'
                   else (lambda value: round(value, 4)))
            for code, line in formula_lines.items()
        }
        results = evaluate_formulas(
            {code: line.formula for code, line in formula_lines.items()},
            # Los porcentajes del Total salen de los importes sumados.
            values_by_code, list(col_specs) + list(totals),
            lambda expr, scope: safe_eval(expr, scope),
            rounders)
        for code, line in formula_lines.items():
            raw_by_line[line.id] = results[code]
        return raw_by_line

    def _pl_groups(self):
        comp = self._pl_compute()
        pairs = self._pl_variation_pairs()
        share_pairs = self._pl_share_pairs()
        raw_by_line = self._pl_raw_by_line(comp)
        base_line = self._pl_base_line()
        base_vals = raw_by_line.get(base_line.id, {}) if base_line else {}

        groups = []
        for line in comp['structure'].line_ids:
            raw_vals = raw_by_line[line.id]
            figure = line.figure_type if line.line_type == 'formula' \
                else 'monetary'
            values = {
                key: (self._figure_cell(value, figure) if value is not None
                      else {'display': '', 'value': None})
                for key, value in raw_vals.items()
            }
            for key_v, key_cur, key_prev in pairs:
                # La variación % de un porcentaje confunde: se deja vacía.
                values[key_v] = {'display': '', 'value': None} \
                    if figure == 'percentage' else self._pct_cell(
                        raw_vals.get(key_cur), raw_vals.get(key_prev))
            for key_s, key_cur in share_pairs:
                # Solo importes: el % de un porcentaje no significa nada.
                values[key_s] = self._pl_share_cell(
                    raw_vals.get(key_cur) if figure == 'monetary' else None,
                    base_vals.get(key_cur))
            groups.append({
                'key': line.id,
                'name': line.name,
                'style': line.style,
                'level': line.level,
                'is_title': line.line_type == 'title',
                'has_lines': bool(comp['line_accounts'].get(line.id)),
                'drillable': line.line_type == 'accounts',
                'values': values,
            })
        return groups, {}

    def _pl_lines(self, group_keys=None):
        comp = self._pl_compute()
        currency = self._currency()
        col_specs = self._pl_col_specs()
        pairs = self._pl_variation_pairs()
        share_pairs = self._pl_share_pairs()
        base_line = self._pl_base_line()
        base_vals = self._pl_raw_by_line(comp).get(base_line.id, {}) \
            if share_pairs else {}
        totals = self._pl_total_specs()
        wanted = set(group_keys) if group_keys is not None else None
        result = {}
        for line in comp['structure'].line_ids:
            if line.line_type != 'accounts':
                continue
            if wanted is not None and line.id not in wanted:
                continue
            rows = []
            mode = line.balance_mode or 'period'
            sign = 1.0 if line.sign == 'debit' else -1.0
            account_ids = sorted(
                comp['line_accounts'].get(line.id, set()),
                key=lambda a: comp['acc_info'].get(a, ('', ''))[0])
            for account_id in account_ids:
                values = {}
                raw_vals = {}
                nonzero = False
                for key, (pi, analytic_id) in col_specs.items():
                    if analytic_id is None and not comp['by_analytic']:
                        raw = comp['acc_vals'].get(
                            (account_id, pi, mode), 0.0)
                    else:
                        raw = comp['acc_an_vals'].get(
                            (account_id, pi, analytic_id), 0.0)
                    value = currency.round(sign * raw)
                    if not currency.is_zero(value):
                        nonzero = True
                    raw_vals[key] = value
                    values[key] = self._money_cell(value)
                if not nonzero:
                    continue
                for key, parts in totals.items():
                    raw_vals[key] = currency.round(
                        sum(raw_vals[part] for part in parts))
                    values[key] = self._money_cell(raw_vals[key])
                for key_v, key_cur, key_prev in pairs:
                    values[key_v] = self._pct_cell(
                        raw_vals.get(key_cur), raw_vals.get(key_prev))
                for key_s, key_cur in share_pairs:
                    values[key_s] = self._pl_share_cell(
                        raw_vals.get(key_cur), base_vals.get(key_cur))
                code, name = comp['acc_info'].get(account_id, ('', ''))
                rows.append({
                    'name': ('%s %s' % (code, name)).strip(),
                    'line_key': account_id,
                    'is_initial': False,
                    'values': values,
                })
            result[line.id] = rows
        return result

    def _pl_open_cell(self, group_key, col_key=None, line_key=None):
        """Drilldown del Estado de resultados. Para subcolumnas analíticas
        los apuntes se determinan en Python con la MISMA lógica de split del
        cálculo, así la lista siempre suma la celda (los dominios sobre
        analytic_distribution varían entre versiones)."""
        comp = self._pl_compute()
        specs = self._pl_col_specs()
        line = comp['structure'].line_ids.filtered(
            lambda l: l.id == group_key)
        if line_key:
            account_ids = [line_key]
            code, name = comp['acc_info'].get(line_key, ('', ''))
            label = ('%s %s' % (code, name)).strip()
        else:
            account_ids = list(comp['line_accounts'].get(group_key, set()))
            label = line.name if line else ''
        mode = (line.balance_mode if line else '') or 'period'
        spec = specs.get(col_key)
        total_parts = self._pl_total_specs().get(col_key)
        if total_parts:
            used = [specs[part] for part in total_parts]
            analytic_id = used[0][1]
            date_from = min(comp['periods'][pi][1] for pi, _a in used)
            date_to = max(comp['periods'][pi][2] for pi, _a in used)
        elif spec:
            pi, analytic_id = spec
            date_from, date_to = self._pl_mode_range(comp['periods'], pi, mode)
        else:
            # Fila completa (menú de la fila): período base, respetando el
            # modo de saldo de la línea.
            periods = comp['periods']
            base_pi = len(periods) - 1 if self.period_order == 'asc' else 0
            date_from, date_to = self._pl_mode_range(periods, base_pi, mode)
            analytic_id = None
        domain = self._common_domain() + [
            ('date', '<=', date_to),
            ('account_id', 'in', account_ids),
        ]
        if date_from:
            domain += [('date', '>=', date_from)]
        if analytic_id is not None or comp['by_analytic']:
            # Una subcolumna, o el Total: cualquiera de las elegidas.
            wanted = {analytic_id} if analytic_id is not None \
                else set(self._pl_analytics().ids)
            rows = self.env['account.move.line'].search_read(
                domain, ['analytic_distribution'])
            ids = [
                row['id'] for row in rows
                if any(wanted & set(self._pl_distribution_ids(key))
                       for key in (row['analytic_distribution'] or {}))
            ]
            domain = [('id', 'in', ids)]
        return self._moves_action(label, domain)

    # ------------------------------------------------------------------
    # Ubicación de los menús junto a los reportes estándar
    # ------------------------------------------------------------------
    @api.model
    def _place_menus(self):
        """Cuelga cada menú propio debajo de su equivalente estándar dentro
        de Reportes, si algún módulo de reportes lo provee (se busca por
        nombre, en los idiomas instalados, para no depender de un módulo
        concreto). Si no se encuentra, el menú queda bajo Reportes. Corre en
        cada instalación/actualización vía <function> en el XML de vistas."""
        root = self.env.ref('account.menu_finance_reports',
                            raise_if_not_found=False)
        if not root:
            return
        mapping = [
            ('l10n_ar_financial_reports_ce.menu_partner_ledger',
             ['Libro Mayor de empresa', 'Libro mayor de la empresa',
              'Partner Ledger']),
            ('l10n_ar_financial_reports_ce.menu_general_ledger',
             ['Libro Mayor', 'Libro mayor', 'General Ledger']),
            ('l10n_ar_financial_reports_ce.menu_aged_receivable',
             ['Cuentas por cobrar vencidas', 'Aged Receivable',
              'Aged Receivables']),
            ('l10n_ar_financial_reports_ce.menu_aged_payable',
             ['Cuentas por pagar vencidas', 'Aged Payable', 'Aged Payables']),
            ('l10n_ar_financial_reports_ce.menu_profit_loss',
             ['Ganancia y Perdida', 'Ganancia y pérdida',
              'Estado de resultados', 'Profit and Loss']),
            ('l10n_ar_financial_reports_ce.menu_balance_sheet',
             ['Hoja de Balance', 'Hoja de balance', 'Balance Sheet',
              'Balance general', 'Estado de Situación Patrimonial']),
        ]
        Menu = self.env['ir.ui.menu'].sudo()
        our_menus = {}
        for xmlid, _names in mapping:
            menu = self.env.ref(xmlid, raise_if_not_found=False)
            if menu:
                our_menus[xmlid] = menu
        our_ids = [m.id for m in our_menus.values()]
        langs = [code for code, _name in self.env['res.lang'].get_installed()]
        for xmlid, names in mapping:
            our = our_menus.get(xmlid)
            if not our:
                continue
            target = None
            for lang in langs:
                for name in names:
                    target = Menu.with_context(lang=lang).search([
                        ('name', '=ilike', name),
                        ('id', 'not in', our_ids),
                        ('parent_path', '=like', '%s%%' % root.parent_path),
                    ], limit=1)
                    if target:
                        break
                if target:
                    break
            if target:
                our.sudo().write({
                    'parent_id': target.parent_id.id,
                    'sequence': target.sequence + 1,
                })

    # ------------------------------------------------------------------
    # Apertura del client action
    # ------------------------------------------------------------------
    def action_generate(self):
        self.ensure_one()
        self._check_config()
        return {
            'type': 'ir.actions.client',
            'tag': 'l10n_ar_financial_report',
            'name': REPORT_TITLES[self.report_type],
            'params': {'wizard_id': self.id, 'report_type': self.report_type},
        }
