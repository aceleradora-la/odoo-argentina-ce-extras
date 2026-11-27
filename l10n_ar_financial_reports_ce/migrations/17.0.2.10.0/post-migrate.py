# -*- coding: utf-8 -*-
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """La estructura AR distribuida es noupdate: se corrige por acá."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    changed = env['l10n_ar.pl.structure']._l10n_ar_fix_default_structure()
    _logger.info(
        'Estructura Estado de Resultados (AR): %s',
        'prefijos corregidos' if changed
        else 'sin cambios (modificada u otro plan de cuentas)')
