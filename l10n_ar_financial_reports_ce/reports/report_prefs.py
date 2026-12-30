# -*- coding: utf-8 -*-
# Qué recuerda cada reporte de la última vez que se usó. Python puro (sin
# Odoo) para poder probarlo aislado.
#
# Las fechas no se recuerdan como tales: se recuerda el TIPO de período
# (mes, trimestre, año) y al volver a entrar se abre el vigente. Lo elegido
# con fechas personalizadas no se recuerda ni pisa lo ya recordado.

import calendar
from datetime import date

# Campo -> tipo de valor, por reporte.
_COMMON = {'target_move': 'selection', 'show_details': 'bool'}
_STRUCTURED = dict(_COMMON, **{
    'comparison_mode': 'selection',
    'comparison_periods': 'int',
    'period_order': 'selection',
    'show_variation': 'bool',
    'show_percent_base': 'bool',
    'show_period_total': 'bool',
})
_AGED = dict(_COMMON, **{'period_length': 'int', 'based_on': 'selection'})

SIMPLE_FIELDS = {
    'partner_ledger': dict(_COMMON, **{
        'account_type_filter': 'selection',
        'unreconciled_only': 'bool',
    }),
    'general_ledger': dict(_COMMON),
    'aged_receivable': _AGED,
    'aged_payable': _AGED,
    'profit_loss': _STRUCTURED,
    'balance_sheet': _STRUCTURED,
}

# Reportes con rango de fechas (los de vencidos abren siempre a hoy).
PERIOD_REPORTS = ('partner_ledger', 'general_ledger',
                  'profit_loss', 'balance_sheet')
# Las columnas de los estructurados dependen de los períodos comparados:
# ocultar "la tercera" no significa lo mismo la próxima vez.
COLUMN_REPORTS = ('partner_ledger', 'general_ledger',
                  'aged_receivable', 'aged_payable')
STRUCTURE_REPORTS = ('profit_loss', 'balance_sheet')
ANALYTIC_REPORTS = ('profit_loss',)

PERIOD_KINDS = ('month', 'quarter', 'fiscal_year', 'calendar_year')
INT_LIMITS = {'comparison_periods': (0, 60), 'period_length': (1, 365)}


def _month_end(day):
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _quarter_start(day):
    return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)


def period_range(kind, today, fiscal_year):
    """Rango vigente a `today` del tipo de período, o None si no aplica.

    :param fiscal_year: (desde, hasta) del ejercicio que contiene a today.
    """
    if kind == 'month':
        return today.replace(day=1), _month_end(today)
    if kind == 'quarter':
        start = _quarter_start(today)
        return start, _month_end(date(start.year, start.month + 2, 1))
    if kind == 'fiscal_year':
        return tuple(fiscal_year)
    if kind == 'calendar_year':
        return date(today.year, 1, 1), date(today.year, 12, 31)
    return None


def period_kind(date_from, date_to, fiscal_year):
    """Tipo de período de un rango: uno de PERIOD_KINDS o 'custom'.

    :param fiscal_year: (desde, hasta) del ejercicio que contiene a date_from.
    """
    if not date_from or not date_to:
        return 'custom'
    for kind in PERIOD_KINDS:
        if period_range(kind, date_from, fiscal_year) == (date_from, date_to):
            return kind
    return 'custom'


def merge_snapshot(saved, snapshot):
    """Lo recordado más lo que se ve ahora. Lo personalizado (fechas del
    período o de la comparación) no pisa lo que ya estaba recordado."""
    merged = dict(saved or {})
    for key, value in snapshot.items():
        if key == 'period_kind' and value == 'custom':
            continue
        if key == 'comparison_mode' and value == 'custom':
            continue
        merged[key] = value
    return merged


def clean_simple_values(report_type, saved, selections):
    """Valores simples recordados que siguen siendo válidos.

    :param selections: {campo: valores permitidos} de los campos selección.
    """
    result = {}
    for name, kind in SIMPLE_FIELDS.get(report_type, {}).items():
        if name not in (saved or {}):
            continue
        value = saved[name]
        if kind == 'bool':
            if isinstance(value, bool):
                result[name] = value
        elif kind == 'int':
            if isinstance(value, int) and not isinstance(value, bool):
                low, high = INT_LIMITS[name]
                result[name] = min(max(value, low), high)
        elif value in selections.get(name, ()) and value != 'custom':
            result[name] = value
    return result


def clean_ids(value):
    """Lista de ids guardada, sin basura."""
    if not isinstance(value, (list, tuple)):
        return []
    return [v for v in value if isinstance(v, int) and not isinstance(v, bool)]


def clean_column_keys(value, known_keys):
    """Columnas ocultas recordadas que siguen existiendo, sin ocultar todas."""
    if not isinstance(value, str):
        return ''
    known = list(known_keys)
    hidden = [k for k in known if k in set(value.split(','))]
    if len(hidden) >= len(known):
        return ''
    return ','.join(hidden)
