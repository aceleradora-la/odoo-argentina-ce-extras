/** @odoo-module **/
// Pantalla de los reportes financieros interactivos (Odoo Community).
// Client action "l10n_ar_financial_report": debe coincidir con el tag que
// devuelve action_generate() del wizard.

import { registry } from "@web/core/registry";
import {
    Component, useState, onWillStart, onMounted, onPatched, onWillUnmount, useRef,
} from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";

const WIZARD_MODEL = "l10n_ar.financial.report.wizard";
const RIGHT_TYPES = ["monetary", "text_right", "percent"];
// Lo que se estaba viendo, por pestaña del navegador. Sirve para volver desde
// el detalle: Odoo puede reabrir la pantalla sin ningún parámetro (cuando
// reconstruye la ruta de navegación a partir de la dirección).
const VIEW_KEY = "arfr_view";
const TITLE_KEY = "arfr_title";

function readSavedView() {
    try {
        return JSON.parse(window.sessionStorage.getItem(VIEW_KEY)) || {};
    } catch {
        return {};
    }
}

const MENU_WIDTHS = { period: 330, comparison: 360, analytic: 260, row: 220, structure: 300 };

export class ArFinancialReport extends Component {
    static template = "l10n_ar_financial_reports_ce.Report";
    static props = ["*"];
    // Nombre en la ruta de navegación antes de que cargue la pantalla; sin
    // esto Odoo muestra "Sin nombre".
    static get displayName() {
        return window.sessionStorage.getItem(TITLE_KEY) || "Reporte contable";
    }

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.rootRef = useRef("root");
        // El thead sticky de 2 filas necesita la altura REAL de la fila 1:
        // se mide tras cada render (ver skill odoo-community-report).
        onMounted(() => this._updateStickyOffsets());
        onPatched(() => this._updateStickyOffsets());

        // Al recargar (F5, cambio de compañía) los params del action se
        // pierden y el wizard transient puede haber sido aspirado: se
        // restaura o se crea uno nuevo con get_or_create_report_data.
        // Desde un menú llega un wizard nuevo (reporte con sus defaults);
        // sin parámetros se retoma el que se estaba viendo.
        const params = (this.props.action && this.props.action.params) || {};
        const saved = readSavedView();
        this.reportType = params.report_type ||
            window.sessionStorage.getItem("arfr_report_type") || null;
        const sameType = !params.report_type ||
            params.report_type === saved.reportType;
        this.wizardId = params.wizard_id ||
            (sameType && saved.wizardId) || null;
        this.restoreView =
            this.wizardId && saved.wizardId === this.wizardId ? saved : null;
        this.scrollTop = (this.restoreView && this.restoreView.scrollTop) || 0;
        this.state = useState({
            data: null,
            loading: true,
            error: null,
            filterText: "",
            expanded: {},   // group_key -> bool
            lines: {},      // group_key -> [line]
            loadingGroups: {},
            hiddenCols: {},
            // Menú flotante abierto: null | columns | analytic | period |
            // comparison | options | account | aged_date | aging | row
            openMenu: null,
            rowMenuItems: [],
            showCustomDates: false,
            periodAnchor: "",
            customFrom: "",
            customTo: "",
            cmpFrom: "",
            cmpTo: "",
            agedDate: "",
            analyticFilter: "",
            analyticPlanId: 0,
            pendingAnalyticIds: [],
            menuPos: { top: 0, left: 0 },
        });
        onMounted(() => {
            const content = this._contentEl();
            if (content && this.restoreView) {
                content.scrollTop = this.scrollTop;
            }
            this._saveView();
        });
        onPatched(() => this._saveView());
        onWillUnmount(() => this._saveView());
        onWillStart(async () => {
            try {
                await this._loadInitial();
                await this._restoreViewState();
            } catch (error) {
                this.state.error = this._errorMessage(error);
            } finally {
                this.state.loading = false;
            }
        });
    }

    async _loadInitial() {
        const load = (wizardId) => this.orm.call(
            WIZARD_MODEL, "get_or_create_report_data", [],
            { wizard_id: wizardId, report_type: this.reportType });
        let data;
        try {
            data = await load(this.wizardId);
        } catch (error) {
            if (!this.wizardId) {
                throw error;
            }
            // El reporte guardado ya no se puede usar (ej. otro usuario).
            this.restoreView = null;
            data = await load(null);
        }
        this._setData(data);
    }

    // --- lo que se estaba viendo ----------------------------------------
    /** Buscador, columnas ocultas y filas desplegadas. Los filtros (fechas,
     *  comparación, estructura...) ya viven en el wizard. */
    async _restoreViewState() {
        const saved = this.restoreView;
        if (!saved || saved.wizardId !== this.wizardId) {
            // Reporte recién abierto (o el guardado ya no existe): arranca
            // con las columnas que el usuario dejó ocultas la última vez.
            this.restoreView = null;
            this._applyRememberedColumns();
            return;
        }
        this.state.filterText = saved.filterText || "";
        this.state.hiddenCols = { ...(saved.hiddenCols || {}) };
        const present = new Set(this.groups.map((g) => g.key));
        const keys = (saved.expanded || []).filter((k) => present.has(k));
        if (keys.length) {
            this.state.lines = await this._callWizard("get_group_lines", [keys]);
            this.state.expanded = Object.fromEntries(keys.map((k) => [k, true]));
        }
    }

    // --- columnas recordadas entre sesiones -----------------------------
    /** El servidor recuerda, por usuario y reporte, las columnas ocultas
     *  (no en los estructurados: ahí dependen de los períodos comparados). */
    _applyRememberedColumns() {
        const hidden = {};
        const keys = (this.header && this.header.hidden_column_keys) || "";
        for (const key of keys.split(",")) {
            if (key) {
                hidden[key] = true;
            }
        }
        this.state.hiddenCols = hidden;
    }
    _rememberColumns() {
        if (this.isPl) {
            return;
        }
        const hidden = Object.keys(this.state.hiddenCols)
            .filter((k) => this.state.hiddenCols[k]);
        this._callWizard("set_hidden_columns", [hidden.join(",")])
            .catch((error) => this._notifyError(error));
    }

    _contentEl() {
        const root = this.rootRef.el;
        return root && root.querySelector(".o_content");
    }

    _saveView() {
        if (!this.state.data) {
            return;
        }
        const content = this._contentEl();
        if (content && content.isConnected !== false) {
            this.scrollTop = content.scrollTop || 0;
        }
        const keys = this.groups.map((g) => g.key)
            .filter((k) => this.state.expanded[k]);
        window.sessionStorage.setItem(VIEW_KEY, JSON.stringify({
            wizardId: this.wizardId,
            reportType: this.reportType,
            filterText: this.state.filterText,
            hiddenCols: { ...this.state.hiddenCols },
            expanded: keys,
            scrollTop: this.scrollTop,
        }));
    }

    _setData(data) {
        this.state.data = data;
        if (data.wizard_id) {
            this.wizardId = data.wizard_id;
        }
        this.reportType = data.header.report_type;
        window.sessionStorage.setItem("arfr_report_type", this.reportType);
        if (data.header.title) {
            window.sessionStorage.setItem(TITLE_KEY, data.header.title);
            const config = this.env && this.env.config;
            if (config && config.setDisplayName) {
                config.setDisplayName(data.header.title);
            }
        }
    }

    _errorMessage(error) {
        return (error && error.data && error.data.message) || String(error);
    }

    /** Errores de interacción: toast que no destruye la tabla en pantalla
     *  (state.error queda solo para la carga inicial). */
    _notifyError(error) {
        this.notification.add(this._errorMessage(error), { type: "danger" });
    }

    _isMissingWizard(error) {
        const name = (error && error.data && error.data.name) || "";
        const message = (error && error.data && error.data.message) || "";
        return name.indexOf("MissingError") !== -1 ||
            message.indexOf("Expected singleton") !== -1;
    }

    /** Llama un método del wizard; si el transient ya no existe, lo recrea
     *  con los defaults del tipo de reporte actual y reintenta una vez. */
    async _callWizard(method, args = []) {
        try {
            return await this.orm.call(
                WIZARD_MODEL, method, [this.wizardId, ...args]);
        } catch (error) {
            if (!this._isMissingWizard(error)) {
                throw error;
            }
            const data = await this.orm.call(
                WIZARD_MODEL, "get_or_create_report_data", [],
                { report_type: this.reportType });
            this._setData(data);
            this.state.lines = {};
            this.state.expanded = {};
            return await this.orm.call(
                WIZARD_MODEL, method, [this.wizardId, ...args]);
        }
    }

    _updateStickyOffsets() {
        const root = this.rootRef.el;
        if (!root) return;
        for (const table of root.querySelectorAll("table")) {
            const firstRow = table.querySelector("thead tr:first-child");
            if (firstRow) {
                table.style.setProperty(
                    "--arfr-thead-row1-h",
                    `${firstRow.getBoundingClientRect().height}px`);
            }
        }
    }

    get header() {
        return this.state.data ? this.state.data.header : null;
    }
    get groups() {
        return this.state.data ? this.state.data.groups : [];
    }
    get totals() {
        return this.state.data ? this.state.data.totals : {};
    }
    get visibleColumns() {
        if (!this.header) return [];
        return this.header.columns.filter((c) => !this.state.hiddenCols[c.key]);
    }
    get isPl() {
        // Reportes estructurados (Estado de resultados y Hoja de balance):
        // comparten buscador sobre detalle, menú de columnas por período, etc.
        return !!this.header && (this.header.is_structured ||
            this.header.report_type === "profit_loss");
    }
    get hasTotals() {
        return !!this.totals && Object.keys(this.totals).length > 0;
    }
    /** Corridas contiguas de col.group sobre las columnas VISIBLES, para la
     *  1ª fila del encabezado (ocultar columnas achica el colspan). */
    get visibleColumnGroups() {
        const groups = [];
        for (const col of this.visibleColumns) {
            const label = col.group || "";
            if (groups.length && groups[groups.length - 1].label === label) {
                groups[groups.length - 1].colspan++;
            } else {
                groups.push({ label, colspan: 1 });
            }
        }
        return groups;
    }
    get filteredGroups() {
        // En el Estado de resultados el buscador filtra solo el detalle
        // (visibleLines): sacar líneas de estructura rompería las fórmulas.
        if (this.isPl) return this.groups;
        const text = this.state.filterText.trim().toUpperCase();
        if (!text) return this.groups;
        return this.groups.filter((g) => (g.name || "").toUpperCase().includes(text));
    }
    visibleLines(g) {
        const lines = this.state.lines[g.key] || [];
        if (!this.isPl) return lines;
        const text = this.state.filterText.trim().toUpperCase();
        if (!text) return lines;
        return lines.filter((ln) => (ln.name || "").toUpperCase().includes(text));
    }

    // --- menús flotantes ------------------------------------------------
    _placeMenu(ev, width = 260) {
        // Menú con position:fixed: se ubica bajo el botón y no lo recorta
        // el overflow de la toolbar ni el de la tabla.
        const rect = ev.currentTarget.getBoundingClientRect();
        this.state.menuPos = {
            top: Math.round(rect.bottom + 4),
            left: Math.round(Math.max(8,
                Math.min(rect.left, window.innerWidth - width - 8))),
        };
    }
    toggleMenu(name, ev) {
        if (this.state.openMenu === name) {
            this.state.openMenu = null;
            return;
        }
        this._placeMenu(ev, MENU_WIDTHS[name] || 260);
        const h = this.header;
        if (name === "period") {
            this.state.periodAnchor = h.date_from || "";
            this.state.customFrom = h.date_from || "";
            this.state.customTo = h.date_to || "";
            this.state.showCustomDates = false;
        } else if (name === "analytic") {
            // Selección diferida: se edita local y se aplica con el botón.
            this.state.pendingAnalyticIds = [...(h.analytic_ids || [])];
        } else if (name === "comparison") {
            this.state.cmpFrom = h.comparison_date_from || "";
            this.state.cmpTo = h.comparison_date_to || "";
        } else if (name === "aged_date") {
            this.state.agedDate = h.date_at || "";
        }
        this.state.openMenu = name;
    }
    closeMenus() {
        this.state.openMenu = null;
    }

    // --- etiquetas de los botones de la toolbar -------------------------
    get comparisonLabel() {
        const h = this.header;
        const n = h.comparison_periods || 0;
        if (h.comparison_mode === "ytd") {
            return "Comparación: año a la fecha";
        }
        if (h.comparison_mode === "previous_period") {
            return `Comparación: ${n} ${n === 1 ? "período anterior" : "períodos anteriores"}`;
        }
        if (h.comparison_mode === "same_last_year") {
            return `Comparación: ${n} ${n === 1 ? "año anterior" : "años anteriores"}`;
        }
        if (h.comparison_mode === "custom") {
            return "Comparación: fechas personalizadas";
        }
        return "Comparación";
    }
    get structureLabel() {
        const current = (this.header.structure_options || []).find(
            (s) => s.id === this.header.structure_id);
        return current ? current.name : "Reporte";
    }
    async setStructure(structureId) {
        this.closeMenus();
        await this.updateFilter("structure_id", structureId);
    }
    get accountLabel() {
        return {
            both: "Cuenta: Contactos comerciales",
            receivable: "Cuenta: Por cobrar",
            payable: "Cuenta: Por pagar",
        }[this.header.account_type_filter] || "Cuenta";
    }
    get optionsLabel() {
        return this.header.target_move === "posted"
            ? "Asientos registrados" : "Todos los asientos";
    }
    get agingLabel() {
        const base = this.header.based_on === "date"
            ? "Según fecha de factura" : "Según fecha límite";
        return `${base} · ${this.header.period_length} días`;
    }
    get agedDateLabel() {
        return this.header.period_label;
    }
    checkIcon(active) {
        return "fa fa-fw me-2 " + (active ? "fa-check" : "");
    }

    // --- comparación ----------------------------------------------------
    async setComparison(mode) {
        if (mode === "custom") {
            return; // se aplica con el botón, cuando hay fechas
        }
        await this.updateFilter("comparison_mode", mode);
    }
    async applyComparisonDates() {
        if (!this.state.cmpFrom || !this.state.cmpTo) {
            return;
        }
        await this.updateFilters({
            comparison_mode: "custom",
            comparison_date_from: this.state.cmpFrom,
            comparison_date_to: this.state.cmpTo,
        });
    }
    async applyAgedDate() {
        if (!this.state.agedDate) {
            return;
        }
        this.closeMenus();
        await this.updateFilter("date_at", this.state.agedDate);
    }

    // --- menú por fila (⋮) ----------------------------------------------
    rowMenuItems(g, ln) {
        const items = [];
        const type = this.header.report_type;
        if (ln) {
            if (ln.move_id) {
                items.push({ id: "move", label: "Abrir asiento", icon: "fa-file-text-o" });
            }
            if (ln.line_key) {
                items.push({ id: "entries", label: "Ver apuntes contables", icon: "fa-list" });
                items.push({ id: "account", label: "Abrir cuenta", icon: "fa-book" });
            }
            return items;
        }
        if (g.is_title) {
            return items;
        }
        if (g.drillable !== false) {
            items.push({ id: "entries", label: "Ver apuntes contables", icon: "fa-list" });
        }
        if (g.key && (type === "partner_ledger" || this.header.is_aged)) {
            items.push({ id: "partner", label: "Abrir contacto", icon: "fa-user" });
        }
        if (g.key && type === "general_ledger") {
            items.push({ id: "account", label: "Abrir cuenta", icon: "fa-book" });
        }
        return items;
    }
    openRowMenu(g, ln, ev) {
        this._placeMenu(ev, 220);
        this.rowCtx = { g, ln };
        this.state.rowMenuItems = this.rowMenuItems(g, ln);
        this.state.openMenu = "row";
    }
    async onRowMenuItem(id) {
        const { g, ln } = this.rowCtx || {};
        this.closeMenus();
        if (!g) {
            return;
        }
        if (id === "move") {
            return this.openMove(ln);
        }
        if (id === "entries") {
            return this.openGroupCell(g, { key: null }, ln ? ln.line_key : null);
        }
        if (id === "partner") {
            return this._openRecord("res.partner", g.key);
        }
        if (id === "account") {
            return this._openRecord("account.account", ln ? ln.line_key : g.key);
        }
    }
    _openRecord(model, id) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    // --- niveles de jerarquía -------------------------------------------
    groupLevel(g) {
        return g.level === undefined || g.level === null ? 1 : g.level;
    }
    groupRowClass(g) {
        return "o_arfr_group_row o_arfr_lvl_" + Math.min(this.groupLevel(g), 3) +
            (g.style === "total" ? " o_arfr_row_total" : "") +
            (g.is_title ? " o_arfr_title_row" : "") +
            (g.has_lines === false ? " o_arfr_no_lines" : "");
    }
    groupIndent(g) {
        const extra = Math.max(this.groupLevel(g) - 1, 0) * 1.25;
        return extra ? `padding-left: ${extra}rem;` : "";
    }
    lineIndent(g) {
        const extra = Math.max(this.groupLevel(g) - 1, 0) * 1.25 + 1.5;
        return `padding-left: ${extra}rem;`;
    }
    /** Subtotal "Total X" al pie del detalle desplegado, como Enterprise. */
    showSubtotal(g) {
        return !!this.state.expanded[g.key] && this.visibleLines(g).length > 0;
    }
    onContentScroll(ev) {
        // Sombra de la columna fija solo cuando hay scroll horizontal.
        const root = this.rootRef.el;
        if (root) {
            root.classList.toggle("o_arfr_hscrolled", ev.target.scrollLeft > 0);
        }
    }

    /** Menú de columnas por GRUPO (períodos) para el Estado de resultados:
     *  con 13 períodos x analíticas la lista plana es inusable. */
    get columnMenuGroups() {
        const out = [];
        for (const col of (this.header ? this.header.columns : [])) {
            const label = col.group || "";
            let group = out.find((x) => x.label === label);
            if (!group) {
                group = { label, keys: [] };
                out.push(group);
            }
            group.keys.push(col.key);
        }
        return out;
    }
    isGroupVisible(group) {
        return group.keys.some((k) => !this.state.hiddenCols[k]);
    }
    toggleColumnGroup(group) {
        const hide = this.isGroupVisible(group);
        for (const key of group.keys) {
            this.state.hiddenCols[key] = hide;
        }
        this._rememberColumns();
    }
    /** Planes analíticos presentes en las opciones (para el filtro). */
    get analyticPlans() {
        const seen = {};
        const out = [];
        for (const an of (this.header ? this.header.analytic_options : [])) {
            const id = an.plan_id || 0;
            if (!seen[id]) {
                seen[id] = true;
                out.push({ id, name: an.plan_name || "Sin plan" });
            }
        }
        return out;
    }
    /** Cuentas analíticas agrupadas por plan, aplicando el buscador y el
     *  filtro de plan del menú. */
    get groupedAnalyticOptions() {
        const text = this.state.analyticFilter.trim().toUpperCase();
        const planId = this.state.analyticPlanId;
        const groups = [];
        for (const an of (this.header ? this.header.analytic_options : [])) {
            if (planId && (an.plan_id || 0) !== planId) {
                continue;
            }
            if (text && !(an.name || "").toUpperCase().includes(text)) {
                continue;
            }
            const label = an.plan_name || "Sin plan";
            let group = groups.find((x) => x.plan_name === label);
            if (!group) {
                group = { plan_name: label, options: [] };
                groups.push(group);
            }
            group.options.push(an);
        }
        return groups;
    }
    onAnalyticPlanChange(ev) {
        this.state.analyticPlanId = parseInt(ev.target.value, 10) || 0;
    }
    toggleAnalytic(id) {
        const ids = this.state.pendingAnalyticIds;
        const index = ids.indexOf(id);
        if (index === -1) {
            ids.push(id);
        } else {
            ids.splice(index, 1);
        }
    }
    get filteredAnalyticIds() {
        const ids = [];
        for (const group of this.groupedAnalyticOptions) {
            for (const an of group.options) {
                ids.push(an.id);
            }
        }
        return ids;
    }
    selectAllFilteredAnalytics() {
        const selected = new Set(this.state.pendingAnalyticIds);
        for (const id of this.filteredAnalyticIds) {
            selected.add(id);
        }
        this.state.pendingAnalyticIds = [...selected];
    }
    clearFilteredAnalytics() {
        const filtered = new Set(this.filteredAnalyticIds);
        this.state.pendingAnalyticIds =
            this.state.pendingAnalyticIds.filter((id) => !filtered.has(id));
    }
    get pendingAnalyticsChanged() {
        const current = new Set(this.header ? this.header.analytic_ids : []);
        const pending = this.state.pendingAnalyticIds;
        return pending.length !== current.size ||
            pending.some((id) => !current.has(id));
    }
    async applyAnalytics() {
        this.closeMenus();
        await this.updateFilter(
            "analytic_account_ids", this.state.pendingAnalyticIds);
    }

    toggleColumn(key) {
        this.state.hiddenCols[key] = !this.state.hiddenCols[key];
        this._rememberColumns();
    }
    showAllColumns() {
        this.state.hiddenCols = {};
        this._rememberColumns();
    }

    // --- celdas ---------------------------------------------------------
    getCell(row, col) {
        return (row.values || {})[col.key] || {};
    }
    _align(col) {
        if (RIGHT_TYPES.includes(col.type)) {
            return "text-end";
        }
        return col.type === "date" ? "text-center" : "";
    }
    cellClass(col, cell) {
        return `${this._align(col)} text-nowrap ${cell.class || ""}` +
            (col.type === "percent" ? " o_arfr_pct" : "");
    }
    thClass(col) {
        return this._align(col) + (col.type === "percent" ? " o_arfr_pct" : "");
    }

    // --- drilldown a los apuntes (estilo Enterprise) --------------------
    isDrillable(g, col, cell) {
        // Las filas fórmula del Estado de resultados no drillan.
        return g.drillable !== false && col.type === "monetary" &&
            cell && cell.display;
    }
    onGroupCellClick(g, col, ev) {
        const cell = this.getCell(g, col);
        if (!this.isDrillable(g, col, cell)) {
            return; // deja propagar: el click pliega/despliega la fila
        }
        ev.stopPropagation();
        this.openGroupCell(g, col);
    }
    onLineCellClick(g, ln, col, ev) {
        const cell = this.getCell(ln, col);
        if (!ln.line_key || col.type !== "monetary" || !cell.display) {
            return;
        }
        ev.stopPropagation();
        this.openGroupCell(g, col, ln.line_key);
    }
    async openGroupCell(g, col, lineKey = null) {
        this._saveView();
        try {
            const action = await this._callWizard(
                "action_open_cell", [g.key, col.key, lineKey]);
            await this.action.doAction(action);
        } catch (error) {
            this._notifyError(error);
        }
    }
    openMove(ln) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "account.move",
            res_id: ln.move_id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    // --- desplegar grupos ----------------------------------------------
    async toggleGroup(key) {
        const group = this.groups.find((g) => g.key === key);
        if (group && group.has_lines === false) {
            return;
        }
        if (this.state.expanded[key]) {
            this.state.expanded[key] = false;
            return;
        }
        if (!(key in this.state.lines)) {
            this.state.loadingGroups[key] = true;
            try {
                const res = await this._callWizard("get_group_lines", [[key]]);
                Object.assign(this.state.lines, res);
                if (!(key in this.state.lines)) {
                    this.state.lines[key] = [];
                }
            } catch (error) {
                this._notifyError(error);
                return;
            } finally {
                this.state.loadingGroups[key] = false;
            }
        }
        this.state.expanded[key] = true;
    }
    async expandAll() {
        this.state.loading = true;
        try {
            const res = await this._callWizard("get_group_lines", [null]);
            this.state.lines = res;
            const expanded = {};
            for (const g of this.groups) {
                if (g.has_lines !== false) {
                    expanded[g.key] = true;
                }
            }
            this.state.expanded = expanded;
        } catch (error) {
            this._notifyError(error);
        } finally {
            this.state.loading = false;
        }
    }
    collapseAll() {
        this.state.expanded = {};
    }

    // --- filtros --------------------------------------------------------
    async updateFilters(vals) {
        this.state.loading = true;
        this.state.error = null;
        try {
            const data = await this._callWizard("update_filters", [vals]);
            this._setData(data);
            this.state.lines = {};
            this.state.expanded = {};
        } catch (error) {
            this._notifyError(error);
        } finally {
            this.state.loading = false;
        }
    }
    async updateFilter(field, value) {
        return this.updateFilters({ [field]: value });
    }
    /** Olvida lo recordado para este reporte y vuelve a sus valores por
     *  defecto. */
    async resetFilters() {
        this.closeMenus();
        this.state.loading = true;
        try {
            const data = await this._callWizard("reset_filters", []);
            this._setData(data);
            this.state.lines = {};
            this.state.expanded = {};
            this.state.hiddenCols = {};
            this.state.filterText = "";
        } catch (error) {
            this._notifyError(error);
        } finally {
            this.state.loading = false;
        }
    }

    // --- selector de período (Mes / Trimestre / Año / Personalizado) ----
    _anchor() {
        const iso = this.state.periodAnchor ||
            (this.header && this.header.date_from) || "";
        const [y, m, d] = iso.split("-").map(Number);
        return y ? { y, m, d } : { y: 2000, m: 1, d: 1 };
    }
    _iso(y, m, d) {
        return `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
    }
    _daysInMonth(y, m) {
        return new Date(y, m, 0).getDate();
    }
    shiftAnchor(months) {
        const a = this._anchor();
        const total = a.y * 12 + (a.m - 1) + months;
        const y = Math.floor(total / 12);
        const m = (total % 12) + 1;
        this.state.periodAnchor = this._iso(y, m, 1);
    }
    get periodMonth() {
        const a = this._anchor();
        const MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
            "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];
        return {
            label: `${MONTHS[a.m - 1]} ${a.y}`,
            from: this._iso(a.y, a.m, 1),
            to: this._iso(a.y, a.m, this._daysInMonth(a.y, a.m)),
        };
    }
    get periodQuarter() {
        const a = this._anchor();
        const SHORT = ["ene", "feb", "mar", "abr", "may", "jun",
            "jul", "ago", "sept", "oct", "nov", "dic"];
        const q = Math.floor((a.m - 1) / 3);
        const m1 = q * 3 + 1;
        const m3 = q * 3 + 3;
        return {
            label: `${SHORT[m1 - 1]} - ${SHORT[m3 - 1]} ${a.y}`,
            from: this._iso(a.y, m1, 1),
            to: this._iso(a.y, m3, this._daysInMonth(a.y, m3)),
        };
    }
    get periodCalendarYear() {
        const a = this._anchor();
        return {
            label: String(a.y),
            from: this._iso(a.y, 1, 1),
            to: this._iso(a.y, 12, 31),
        };
    }
    get periodFiscalYear() {
        const a = this._anchor();
        const lm = (this.header && this.header.fy_last_month) || 12;
        const ld = (this.header && this.header.fy_last_day) || 31;
        // Fin del ejercicio que contiene el ancla.
        let endY = a.y;
        let endD = Math.min(ld, this._daysInMonth(endY, lm));
        if (a.m > lm || (a.m === lm && a.d > endD)) {
            endY += 1;
            endD = Math.min(ld, this._daysInMonth(endY, lm));
        }
        const start = new Date(endY - 1, lm - 1,
            Math.min(ld, this._daysInMonth(endY - 1, lm)));
        start.setDate(start.getDate() + 1);
        const isCalendar = lm === 12 && ld >= 31;
        return {
            label: isCalendar ? String(endY) : `AF ${endY}`,
            from: this._iso(start.getFullYear(), start.getMonth() + 1,
                start.getDate()),
            to: this._iso(endY, lm, endD),
        };
    }
    get periodRows() {
        const rows = [
            { name: "Mes", range: this.periodMonth, step: 1 },
            { name: "Trimestre", range: this.periodQuarter, step: 3 },
            { name: "Año Fiscal", range: this.periodFiscalYear, step: 12 },
        ];
        // Si el ejercicio fiscal coincide con el calendario, una sola fila.
        const fy = this.periodFiscalYear;
        const cy = this.periodCalendarYear;
        if (fy.from !== cy.from || fy.to !== cy.to) {
            rows.push({ name: "Año Calendario", range: cy, step: 12 });
        }
        return rows;
    }
    isActiveRange(range) {
        return !!this.header && this.header.date_from === range.from &&
            this.header.date_to === range.to;
    }
    get isCustomPeriod() {
        return !this.periodRows.some((row) => this.isActiveRange(row.range));
    }
    async selectPeriod(range) {
        this.closeMenus();
        await this.updateFilters({ date_from: range.from, date_to: range.to });
    }
    toggleCustomDates() {
        this.state.showCustomDates = !this.state.showCustomDates;
    }
    async applyCustomDates() {
        if (!this.state.customFrom || !this.state.customTo) {
            return;
        }
        this.closeMenus();
        await this.updateFilters({
            date_from: this.state.customFrom,
            date_to: this.state.customTo,
        });
    }
    onDateChange(field, ev) {
        if (ev.target.value) {
            this.updateFilter(field, ev.target.value);
        }
    }
    onPeriodLengthChange(ev) {
        const value = parseInt(ev.target.value, 10);
        if (value && value > 0) {
            this.updateFilter("period_length", value);
        }
    }
    onComparisonPeriodsChange(ev) {
        const value = parseInt(ev.target.value, 10);
        if (!isNaN(value) && value >= 0) {
            this.updateFilter("comparison_periods", value);
        }
    }

    // --- exportación ----------------------------------------------------
    /** Persiste el estado de la vista (buscador, columnas ocultas) para
     *  que el export refleje exactamente lo que se ve en pantalla. */
    async _syncViewState() {
        const hidden = Object.keys(this.state.hiddenCols)
            .filter((k) => this.state.hiddenCols[k]);
        await this._callWizard("set_view_state",
            [this.state.filterText || "", hidden.join(",")]);
    }
    async exportPdf() {
        try {
            await this._syncViewState();
            await this.action.doAction({
                type: "ir.actions.report",
                report_name: "l10n_ar_financial_reports_ce.report_pdf",
                report_type: "qweb-pdf",
                context: { active_ids: [this.wizardId] },
            });
        } catch (error) {
            this._notifyError(error);
        }
    }
    async exportXlsx() {
        try {
            await this._syncViewState();
            window.location = `/l10n_ar_financial_reports_ce/xlsx/${this.wizardId}`;
        } catch (error) {
            this._notifyError(error);
        }
    }
}

registry.category("actions").add("l10n_ar_financial_report", ArFinancialReport);
