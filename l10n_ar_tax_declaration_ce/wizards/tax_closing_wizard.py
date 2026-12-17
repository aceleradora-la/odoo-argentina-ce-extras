from collections import defaultdict

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# Código de tributo ARCA de la percepción de IVA. El resto de los tributos (IIBB,
# municipales, etc.) no se computa contra el IVA.
VAT_PERCEPTION_TRIBUTE_CODE = "06"
# Referencia de los asientos generados por este asistente. Sirve para reconocer
# cierres viejos que no tienen la marca de período.
CLOSING_REF_PREFIX = "Cierre de impuestos:"


class L10nArTaxClosingWizard(models.TransientModel):
    """Propone el asiento de Cierre de Impuestos del período (estilo Enterprise):
    revierte los saldos de las cuentas de IVA débito/crédito fiscal (y
    opcionalmente percepciones y retenciones de IVA sufridas) y liquida el
    período como en la F.2051, con dos saldos a favor separados:

    * saldo técnico: débito menos crédito fiscal, con su arrastre;
    * libre disponibilidad: percepciones y retenciones, que solo se usan contra
      el saldo a pagar; lo que sobra se arrastra.

    El asiento queda en borrador para revisión del usuario.
    """

    _name = "l10n_ar.tax.closing.wizard"
    _description = "Cierre de Impuestos (AR)"

    company_id = fields.Many2one(
        "res.company",
        string="Compañía",
        required=True,
        default=lambda self: self.env.company,
    )
    date_from = fields.Date(string="Fecha Desde", required=True)
    date_to = fields.Date(string="Fecha Hasta", required=True)
    journal_id = fields.Many2one(
        "account.journal",
        string="Diario",
        required=True,
        domain="[('type', '=', 'general'), ('company_id', '=', company_id)]",
        default=lambda self: self._default_journal(),
    )
    scope = fields.Selection(
        [
            ("vat", "Solo IVA (débito/crédito fiscal)"),
            ("vat_perceptions", "IVA + Percepciones y retenciones de IVA"),
        ],
        string="Alcance",
        required=True,
        default="vat_perceptions",
    )
    partner_id = fields.Many2one(
        "res.partner",
        string="Organismo recaudador",
        default=lambda self: self.env.ref("l10n_ar.partner_afip", raise_if_not_found=False),
        help="Partner (ARCA/AFIP) que se asigna al saldo a pagar. "
        "Con una cuenta de tipo 'A pagar' conciliable, la línea queda como deuda "
        "abierta y puede pagarse desde el Libro IVA.",
    )
    payable_account_id = fields.Many2one(
        "account.account",
        string="Cuenta saldo a pagar",
        help="Contrapartida si el cierre arroja impuesto a pagar (ej. IVA saldo a pagar)",
        check_company=True,
    )
    receivable_account_id = fields.Many2one(
        "account.account",
        string="Cuenta saldo técnico",
        help="Saldo técnico a favor: débito menos crédito fiscal (ej. IVA saldo técnico).",
        check_company=True,
    )
    free_balance_account_id = fields.Many2one(
        "account.account",
        string="Cuenta libre disponibilidad",
        help="Saldo de libre disponibilidad: percepciones y retenciones de IVA "
        "que todavía no se usaron contra un saldo a pagar.",
        check_company=True,
    )
    perception_account_ids = fields.Many2many(
        "account.account",
        string="Cuentas de percepciones y retenciones",
        help="Se toman los movimientos del período de estas cuentas, incluidos "
        "los asientos manuales sin impuesto (ej. percepciones de la tarjeta).",
        check_company=True,
    )
    vat_ledger_id = fields.Many2one(
        "account.vat.ledger",
        string="Libro IVA",
        readonly=True,
        help="Libro IVA desde el que se lanzó el cierre (trazabilidad del asiento).",
    )
    carryover_favor = fields.Boolean(
        string="Arrastrar saldo a favor del período anterior",
        default=True,
        help="Si está activo, el cierre toma los saldos acumulados en las cuentas "
        "de saldo técnico y de libre disponibilidad (movimientos anteriores a la "
        "fecha desde). Requiere cerrar los períodos en orden.",
    )
    include_draft_closings = fields.Boolean(
        string="Arrastrar también los cierres en borrador",
        help="Calcula el arrastre como si los cierres anteriores en borrador "
        "estuvieran publicados.",
    )
    draft_closing_warning = fields.Text(compute="_compute_draft_closing_warning")

    @api.model
    def _company_chain_ids(self, company):
        """IDs de la compañía y sus empresas padre (en setups de sucursal, la
        hija usa cuentas/diarios de la principal)."""
        ids = []
        current = company
        while current:
            ids.append(current.id)
            current = current.parent_id
        return ids

    @api.model
    def _default_journal(self):
        company = self.env.company
        Journal = self.env["account.journal"]
        base = [("type", "=", "general"), ("company_id", "=", company.id)]
        # Preferimos el diario de liquidación de IVA (l10n_ar_account_tax_settlement).
        if "settlement_tax" in Journal._fields:
            journal = Journal.search(base + [("settlement_tax", "=", "vat")], limit=1)
            if journal:
                return journal
        journal = Journal.search(base + [("code", "=", "MISC")], limit=1)
        if not journal:
            journal = Journal.search(base, limit=1)
        return journal

    @api.model
    def _chart_account(self, company, xmlid, code):
        """Cuenta del plan de cuentas argentino: por su ID externo (de la
        compañía o de sus padres) y, si no está, por código."""
        for company_id in self._company_chain_ids(company):
            account = self.env.ref(
                "account.%s_%s" % (company_id, xmlid), raise_if_not_found=False
            )
            if account:
                return account
        # En 17 el código no depende de la compañía: hay que filtrarla.
        return self.env["account.account"].search(
            [("code", "=", code), ("company_id", "in", self._company_chain_ids(company))],
            limit=1,
        )

    @api.model
    def _default_perception_accounts(self, company):
        """Cuentas donde se registran las percepciones de IVA sufridas (las de
        los impuestos de compra con tributo '06') y las retenciones de IVA."""
        taxes = (
            self.env["account.tax"]
            .with_context(active_test=False)
            .search(
                [
                    ("company_id", "in", self._company_chain_ids(company)),
                    ("type_tax_use", "=", "purchase"),
                    (
                        "tax_group_id.l10n_ar_tribute_afip_code",
                        "=",
                        VAT_PERCEPTION_TRIBUTE_CODE,
                    ),
                ]
            )
        )
        repartition = taxes.invoice_repartition_line_ids | taxes.refund_repartition_line_ids
        accounts = repartition.filtered(lambda r: r.repartition_type == "tax").mapped("account_id")
        return accounts | self._chart_account(company, "ri_retencion_iva_sufrida", "1.1.4.04.030")

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        company = self.env["res.company"].browse(res.get("company_id") or self.env.company.id)
        # Defaults de contrapartidas desde la configuración de grupos de impuestos
        # (campos estándar de CE: tax_payable_account_id / tax_receivable_account_id).
        # Buscamos los grupos en el contexto de la compañía (no filtramos por
        # company_id del grupo, que en setups multicompañía vive en otra empresa)
        # y elegimos la primera cuenta utilizable por la compañía del cierre.
        vat_groups = (
            self.env["account.tax.group"]
            .with_company(company)
            .search([("l10n_ar_vat_afip_code", "!=", False)])
        )

        # Cuentas válidas: las de la compañía del cierre o de sus empresas padre
        # (sucursal que usa las cuentas de la principal).
        allowed_ids = set(self._company_chain_ids(company))

        def _usable(accounts):
            for acc in accounts:
                # account.account usa company_ids (m2m) en 18 y company_id en 17.
                if "company_ids" in acc._fields:
                    if allowed_ids & set(acc.company_ids.ids):
                        return acc
                elif acc.company_id.id in allowed_ids:
                    return acc
            return self.env["account.account"]

        if "payable_account_id" in fields_list and not res.get("payable_account_id"):
            acc = _usable(vat_groups.mapped("tax_payable_account_id"))
            if acc:
                res["payable_account_id"] = acc.id
        if "receivable_account_id" in fields_list and not res.get("receivable_account_id"):
            acc = _usable(vat_groups.mapped("tax_receivable_account_id"))
            if acc:
                res["receivable_account_id"] = acc.id
        if "free_balance_account_id" in fields_list and not res.get("free_balance_account_id"):
            acc = self._chart_account(
                company, "ri_iva_saldo_libre_disponibilidad", "1.1.4.04.050"
            )
            if acc:
                res["free_balance_account_id"] = acc.id
        if "perception_account_ids" in fields_list and not res.get("perception_account_ids"):
            res["perception_account_ids"] = [
                (6, 0, self._default_perception_accounts(company).ids)
            ]
        return res

    @api.onchange("date_from")
    def _onchange_date_from(self):
        """Al elegir la fecha desde, proponer como fecha hasta el último día de
        ese mes (editable, por si el cierre es trimestral u otro rango)."""
        if self.date_from and (not self.date_to or self.date_to < self.date_from):
            self.date_to = self.date_from + relativedelta(day=31)

    @api.depends("company_id", "date_from", "carryover_favor", "include_draft_closings")
    def _compute_draft_closing_warning(self):
        for wizard in self:
            drafts = self.env["account.move"]
            if wizard.carryover_favor and wizard.company_id and wizard.date_from:
                drafts = wizard._get_draft_closings()
            if not drafts:
                wizard.draft_closing_warning = False
                continue
            message = wizard._get_draft_closings_message(drafts)
            if wizard.include_draft_closings:
                message += " " + _("Se van a arrastrar sus importes: revise que estén bien.")
            else:
                message += " " + _(
                    "Publíquelos en orden o marque «Arrastrar también los cierres en borrador»."
                )
            wizard.draft_closing_warning = message

    # -------------------------------------------------------------------------

    def _get_period_label(self):
        self.ensure_one()
        if (
            self.date_from.year == self.date_to.year
            and self.date_from.month == self.date_to.month
        ):
            return self.date_from.strftime("%m/%Y")
        return "%s - %s" % (self.date_from, self.date_to)

    def _get_draft_closings(self):
        """Cierres anteriores al período que todavía están en borrador."""
        self.ensure_one()
        return self.env["account.move"].search(
            [
                ("company_id", "=", self.company_id.id),
                ("state", "=", "draft"),
                ("date", "<", self.date_from),
                "|",
                ("l10n_ar_tax_closing_date_from", "!=", False),
                ("ref", "=like", CLOSING_REF_PREFIX + "%"),
            ],
            order="date, id",
        )

    def _get_draft_closings_message(self, drafts):
        self.ensure_one()
        periods = [move.date.strftime("%m/%Y") for move in drafts]
        if len(periods) > 6:
            periods = periods[:3] + ["..."] + periods[-3:]
        return _(
            "Hay %(count)s cierres anteriores en borrador (%(periods)s).",
            count=len(drafts),
            periods=", ".join(periods),
        )

    def _get_period_domain(self):
        self.ensure_one()
        return [
            ("company_id", "=", self.company_id.id),
            ("parent_state", "=", "posted"),
            ("date", ">=", self.date_from),
            ("date", "<=", self.date_to),
            # Los asientos de cierre no forman parte de lo que se liquida.
            ("move_id.l10n_ar_tax_closing_date_from", "=", False),
            ("move_id.ref", "not like", CLOSING_REF_PREFIX),
        ]

    def _get_vat_lines(self):
        """Apuntes de IVA débito / crédito fiscal del período."""
        self.ensure_one()
        return self.env["account.move.line"].search(
            self._get_period_domain()
            + [("tax_line_id.tax_group_id.l10n_ar_vat_afip_code", "!=", False)]
        )

    def _get_perception_lines(self):
        """Percepciones y retenciones de IVA sufridas en el período: las que
        vienen de un impuesto de compra con tributo '06' y todo lo registrado en
        las cuentas de percepciones y retenciones (ej. asientos manuales)."""
        self.ensure_one()
        if self.scope != "vat_perceptions":
            return self.env["account.move.line"]
        return self.env["account.move.line"].search(
            self._get_period_domain()
            + [
                "|",
                "&",
                ("tax_line_id.type_tax_use", "=", "purchase"),
                (
                    "tax_line_id.tax_group_id.l10n_ar_tribute_afip_code",
                    "=",
                    VAT_PERCEPTION_TRIBUTE_CODE,
                ),
                ("account_id", "in", self.perception_account_ids.ids),
            ]
        )

    def _get_prior_balance(self, account, draft_closings):
        """Saldo acumulado de una cuenta antes del período (positivo = a favor).
        Cero si el arrastre está desactivado o no hay cuenta."""
        self.ensure_one()
        if not self.carryover_favor or not account:
            return 0.0
        domain = [
            ("company_id", "=", self.company_id.id),
            ("account_id", "=", account.id),
            ("date", "<", self.date_from),
        ]
        if draft_closings:
            domain += [
                "|",
                ("parent_state", "=", "posted"),
                ("move_id", "in", draft_closings.ids),
            ]
        else:
            domain += [("parent_state", "=", "posted")]
        lines = self.env["account.move.line"].search(domain)
        return self.company_id.currency_id.round(sum(lines.mapped("balance")))

    def _compute_settlement(self, technical, free, prior_technical, prior_free):
        """Liquidación del período como en la F.2051 (positivo = a favor).

        :return: (variación del saldo técnico, variación de la libre
            disponibilidad, saldo a pagar)
        """
        self.ensure_one()
        currency = self.company_id.currency_id
        result = currency.round(prior_technical + technical)
        new_technical = max(result, 0.0)
        due = max(-result, 0.0)
        available = currency.round(prior_free + free)
        # La libre disponibilidad solo se usa contra el saldo a pagar.
        used = min(max(available, 0.0), due)
        return (
            currency.round(new_technical - prior_technical),
            currency.round(available - used - prior_free),
            currency.round(due - used),
        )

    def action_generate(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise ValidationError(_("La fecha desde no puede ser mayor a la fecha hasta."))

        ref = "%s %s" % (CLOSING_REF_PREFIX, self._get_period_label())

        # Detección de duplicados por período real (fechas), independiente del
        # diario (ventas/compras) y del texto del ref. Fallback al ref para
        # asientos de cierre antiguos creados sin la marca de período.
        company_domain = [
            ("company_id", "=", self.company_id.id),
            ("state", "!=", "cancel"),
        ]
        existing = self.env["account.move"].search(
            company_domain
            + [
                ("l10n_ar_tax_closing_date_from", "=", self.date_from),
                ("l10n_ar_tax_closing_date_to", "=", self.date_to),
            ],
            limit=1,
        )
        if not existing:
            existing = self.env["account.move"].search(
                company_domain + [("ref", "=", ref)], limit=1
            )
        if existing:
            raise ValidationError(
                _(
                    "Ya existe un asiento de cierre para este período: %s (id %s). "
                    "Cancele o elimine ese asiento si desea regenerarlo."
                )
                % (existing.display_name, existing.id)
            )

        draft_closings = self.env["account.move"]
        if self.carryover_favor:
            draft_closings = self._get_draft_closings()
        if draft_closings and not self.include_draft_closings:
            raise ValidationError(
                _(
                    "%s El arrastre solo lee asientos publicados, así que quedaría mal. "
                    "Publíquelos en orden o marque «Arrastrar también los cierres en borrador».",
                    self._get_draft_closings_message(draft_closings),
                )
            )

        if (
            self.receivable_account_id
            and self.receivable_account_id == self.free_balance_account_id
        ):
            raise ValidationError(
                _("El saldo técnico y la libre disponibilidad deben ir en cuentas distintas.")
            )

        vat_lines = self._get_vat_lines()
        perception_lines = self._get_perception_lines() - vat_lines
        if not vat_lines and not perception_lines:
            raise ValidationError(
                _("No se encontraron apuntes de impuestos en el período seleccionado.")
            )

        company_currency = self.company_id.currency_id

        # Agrupar por cuenta: el cierre revierte el saldo de cada cuenta de impuesto.
        grouped = defaultdict(lambda: {"balance": 0.0, "names": set()})
        for line in vat_lines | perception_lines:
            vals = grouped[line.account_id]
            vals["balance"] += line.balance
            vals["names"].add(line.tax_line_id.name or line.account_id.name)

        move_lines = []

        def _add_line(name, account, balance, **extra):
            """Agrega una línea con ``balance`` positivo al debe."""
            if company_currency.is_zero(balance):
                return
            move_lines.append(
                dict(
                    name=name,
                    account_id=account.id,
                    debit=balance if balance > 0.0 else 0.0,
                    credit=-balance if balance < 0.0 else 0.0,
                    **extra,
                )
            )

        for account, vals in grouped.items():
            label = ", ".join(sorted(vals["names"]))[:200]
            # Reversión: el asiento de cierre deja en cero el movimiento del período.
            _add_line(label, account, -company_currency.round(vals["balance"]))

        technical = company_currency.round(sum(vat_lines.mapped("balance")))
        free = company_currency.round(sum(perception_lines.mapped("balance")))
        prior_technical = self._get_prior_balance(self.receivable_account_id, draft_closings)
        prior_free = 0.0
        if self.scope == "vat_perceptions":
            prior_free = self._get_prior_balance(self.free_balance_account_id, draft_closings)

        technical_change, free_change, payable = self._compute_settlement(
            technical, free, prior_technical, prior_free
        )
        period = self._get_period_label()

        if not company_currency.is_zero(technical_change):
            if not self.receivable_account_id:
                raise ValidationError(_("Configure la 'Cuenta saldo técnico'."))
            _add_line(
                _("Saldo técnico a favor %s (neto vs. período anterior)", period),
                self.receivable_account_id,
                technical_change,
            )
        if not company_currency.is_zero(free_change):
            if not self.free_balance_account_id:
                raise ValidationError(_("Configure la 'Cuenta libre disponibilidad'."))
            _add_line(
                _("Saldo libre disponibilidad %s (neto vs. período anterior)", period),
                self.free_balance_account_id,
                free_change,
            )
        if not company_currency.is_zero(payable):
            if not self.payable_account_id:
                raise ValidationError(
                    _("El período arroja saldo a pagar: configure la 'Cuenta saldo a pagar'.")
                )
            extra = {}
            # Con partner + cuenta por pagar, el saldo queda como deuda abierta
            # del organismo y habilita el circuito de pago.
            if self.partner_id and self.payable_account_id.account_type == "liability_payable":
                extra = {"partner_id": self.partner_id.id, "date_maturity": self.date_to}
            _add_line(_("Saldo a pagar %s", period), self.payable_account_id, -payable, **extra)

        if not move_lines:
            raise ValidationError(
                _("Los saldos de impuestos del período están en cero, no hay nada que cerrar.")
            )

        move = self.env["account.move"].create(
            {
                "ref": ref,
                "date": self.date_to,
                "journal_id": self.journal_id.id,
                "company_id": self.company_id.id,
                "line_ids": [(0, 0, vals) for vals in move_lines],
                # Marca de período para detección de duplicados por fechas.
                "l10n_ar_tax_closing_date_from": self.date_from,
                "l10n_ar_tax_closing_date_to": self.date_to,
            }
        )

        # Trazabilidad: vinculamos el asiento a TODOS los Libros IVA del período
        # (ventas y compras), no solo al que lanzó el cierre, así desde cualquiera
        # se ve "Ver asiento de cierre" / "Pagar cierre".
        ledgers = self.env["account.vat.ledger"].search(
            [
                ("company_id", "=", self.company_id.id),
                ("date_from", "=", self.date_from),
                ("date_to", "=", self.date_to),
            ]
        )
        ledgers |= self.vat_ledger_id
        if ledgers:
            ledgers.tax_closing_move_id = move

        return {
            "type": "ir.actions.act_window",
            "name": _("Cierre de impuestos"),
            "res_model": "account.move",
            "res_id": move.id,
            "view_mode": "form",
            "target": "current",
        }
