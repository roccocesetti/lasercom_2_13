# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, SUPERUSER_ID, _
from odoo.tools.sql import column_exists, create_column
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.misc import formatLang, get_lang
from odoo.osv import expression
from odoo.tools import float_is_zero, float_compare
from datetime import datetime, timedelta
import logging
from collections import defaultdict
import base64
import json
import re
from lxml import etree
_logger = logging.getLogger(__name__)


class _SiQtyTouched(object):
    """Raccoglitore delle righe toccate durante SaleOrder.write, passato nel
    context: un oggetto (hashabile per identita') e non un dict, perche' il
    context deve restare hashabile."""

    def __init__(self):
        self.ids = defaultdict(set)


def _touch_si_qty_lines(lines):
    """Righe del Caricamento o prodotti in sottrazione creati/modificati
    dall'utente: SI richiede quantita' > 0. Dentro il salvataggio dell'ordine
    le righe si raccolgono e le controlla SaleOrder.write a fine scrittura;
    fuori (RPC, import) il controllo e' immediato. Le scritture interne in
    sudo (es. Modulo d'ordine) non vengono controllate."""
    if not lines or lines.env.su:
        return
    touched = lines.env.context.get('x_si_qty_touched')
    if isinstance(touched, _SiQtyTouched):
        touched.ids[lines._name].update(lines.ids)
    else:
        lines._check_si_qty_positive()


def _check_si_qty_positive(lines):
    wrong = lines._x_si_qty_not_positive()
    if not wrong:
        return
    raise UserError(_(
        "Le righe impostate a SI devono avere la quantita' maggiore di zero.\n\n"
        "Righe da correggere:\n%s"
    ) % "\n".join(
        "- %s: %s (Qta: %s)" % (
            l.order_id.display_name,
            l.product_id.display_name or l.name or _("Riga senza prodotto"),
            l.product_uom_qty,
        )
        for l in wrong
    ))




class ProductCategory(models.Model):
    _inherit = "product.category"

    x_lavorazione = fields.Boolean(string="Lavorazione")

class Producttemplate(models.Model):
    _inherit = "product.template"

    x_load_id = fields.Many2one(
        "x.product.load",
        string="Modulo Caricamento Prodotti",
    )


class Tag(models.Model):

    _name = "x.product.load.tag"
    _description = "product Tag"

    name = fields.Char('Tag Name', required=True, translate=True)
    color = fields.Integer('Color Index')

    _sql_constraints = [
        ('name_uniq', 'unique (name)', "Tag name already exists !"),
    ]



class ProductLoad(models.Model):
    _name = "x.product.load"
    _description = "Caricamento Prodotti"
    _order = "id desc"

    name = fields.Char(string="Riferimento", required=True, default=lambda self: self._default_name(), copy=True)
    note = fields.Text(string="Nota", copy=True)
    line_ids = fields.One2many("x.product.load.line", "load_id", string="Righe prodotti", copy=True)

    @api.model
    def _default_name(self):
        # semplice progressivo basato su sequenza; se non vuoi la sequenza, puoi mettere un default diverso
        return self.env["ir.sequence"].next_by_code("x.product.load") or "Nuovo"

    def action_add_section_line(self):
        self.ensure_one()
        max_seq = max(self.line_ids.mapped('sequence') or [0])
        self.write({
            'line_ids': [(0, 0, {
                'display_type': 'line_section',
                'name': '__________________________________________________',
                'sequence': max_seq + 10,
            })]
        })
        return True
    def copy(self, default=None):
        self.ensure_one()
        default = dict(default or {})

        # nome duplicato
        if not default.get("name"):
            default["name"] = _("%s (Copia)") % (self.name or "")

        return super(ProductLoad, self).copy(default)

    def action_duplicate(self):
        self.ensure_one()
        new_record = self.copy()
        return {
            "type": "ir.actions.act_window",
            "name": _("Duplicato"),
            "res_model": "x.product.load",
            "view_mode": "form",
            "res_id": new_record.id,
            "target": "current",
        }
class ProductLoadLine(models.Model):
    _name = "x.product.load.line"
    _description = "Riga Caricamento Prodotto"
    _order = "sequence,id asc"
    sequence = fields.Integer(string="Sequenza", default=10, index=True)
    load_id = fields.Many2one("x.product.load", string="Caricamento", required=True, ondelete="cascade")
    product_id = fields.Many2one("product.product", string="Prodotto", required=False)
    product_uom_height = fields.Float(string="Altezza", default=0.0)
    product_uom_length = fields.Float(string="Lunghezza", default=0.0)
    product_uom_width = fields.Float(string="Larghezza", default=0.0)
    product_uom_qty = fields.Float(string="Quantità", default=1.0)
    price_unit = fields.Float(string="Prezzo Unitario", digits=(16, 5))
    price_extra = fields.Float(string="Prezzo Extra", digits=(16, 5))
    supplier_id = fields.Many2one("res.partner", string="Fornitore", required=False)
    editable = fields.Boolean(string="Edit", default=True)
    # Nota riga (se serve anche per ogni prodotto)
    note = fields.Char(string="Nota riga")

    # Campi utili “related” per vedere info del prodotto senza duplicarle
    default_code = fields.Char(related="product_id.default_code", string="Rif. Interno", readonly=True, store=False)
    uom_id = fields.Many2one(related="product_id.uom_id", string="U.M.", readonly=True, store=False)
    tipo_vetrina = fields.Selection(
        [
            ('blank', 'Riga in bianco'),
            ('inside', 'Interna'),
            ('outside', 'Esterna'),

        ],
        string='Tipo vetrina',
    )
    display_type = fields.Selection([
        ('line_section', "Sezione"),

    ], default=False)
    name = fields.Char(string='Sezione')
    x_lavorazione = fields.Boolean(
        string="Lavorazione",
        related="product_id.categ_id.x_lavorazione",
        store=True,
        readonly=True,
    )
    tag_true = fields.Boolean(string="Etc", default=False,help="Etichetta obbligatoria")
    tag_ids = fields.Many2many('x.product.load.tag', 'x_product_load_line_rel', 'product_line_id', 'tag_id', string='Tags', help="Etichette")

    @api.onchange('uom_id', 'product_uom_height', 'product_uom_length')
    def product_uom_change(self):
        if not self.uom_id or not self.product_id:
            self.product_uom_qty = 0.0
            return
        self.product_uom_qty=self.product_uom_height*self.product_uom_length
        self.price_unit=self.product_id.standard_price

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("display_type") == "line_section":
                vals.update({
                    "product_id": False,
                    "product_uom_qty": 0.0,
                    "price_unit": 0.0,
                    "price_extra": 0.0,
                    "supplier_id": False,

                })
        return super().create(vals_list)

    def write(self, vals):
        if vals.get("display_type") == "line_section":
            vals.update({
                "product_id": False,
                "product_uom_qty": 0.0,
                "price_unit": 0.0,
                "price_extra": 0.0,
                "supplier_id": False,

            })
        return super().write(vals)


class ResCompany(models.Model):
    _inherit = "res.company"

    x_default_product_load_id = fields.Many2one(
        "x.product.load",
        string="Caricamento Prodotti predefinito (Vendite)"
    )


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    x_default_product_load_id = fields.Many2one(
        related="company_id.x_default_product_load_id",
        readonly=False,
        string="Caricamento Prodotti predefinito (Vendite)",
    )


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    x_load_id = fields.Many2one(
        comodel_name="x.product.load",
        string="Caricamento Prodotti",
    )

    @api.onchange("product_id", "product_uom_qty")
    def product_id_change(self):
        res = super(SaleOrderLine, self).product_id_change()

        for line in self:
            product_tmpl = line.product_id.product_tmpl_id if line.product_id else False
            if not product_tmpl:
                line.x_load_id = False
                continue

            optional_products = getattr(product_tmpl, "optional_product_ids", False)

            if optional_products and product_tmpl.x_load_id:
                line.x_load_id = product_tmpl.x_load_id
            else:
                line.x_load_id = False

        return res
class SaleOrder(models.Model):
    _inherit = "sale.order"

    def _default_validity_date_2(self):
        if self.env['ir.config_parameter'].sudo().get_param('sale.use_quotation_validity_days'):
            days = self.env.company.quotation_validity_days
            if days > 0:
                return fields.Date.to_string(datetime.now() + timedelta(days))
        return False

    @api.depends(
        'x_load_line_ids',
        'x_load_line_ids.etichetta_si',
        'x_load_line_ids.price_subtotal',
        'x_load_line_ids.product_uom_qty',
        'x_load_line_ids.price_unit',
        'x_load_line_ids.price_extra',
        'x_load_line_deduction_ids.etichetta_si',
        'x_load_line_deduction_ids.price_subtotal',
        'x_load_line_deduction_ids.product_uom_qty',
        'x_load_line_deduction_ids.price_unit',
    )
    def _compute_amount_lav(self):
        """
        Compute the amounts of the SO line.
        """
        for order in self:
            price_subtotal_lav=0.00
            for line in order.x_load_line_ids:
                if line.etichetta_si=="yes":
                        price_subtotal_lav+=line.price_subtotal

            # Si sottraggono solo i prodotti in sottrazione impostati a SI.
            price_subtotal_lav -= sum(
                order.x_load_line_deduction_ids.filtered(
                    lambda l: l.etichetta_si == 'yes'
                ).mapped('price_subtotal')
            )

            order.price_subtotal_lav = price_subtotal_lav

    x_load_ids = fields.Many2many(
        comodel_name="x.product.load",
        relation="sale_order_x_product_load_rel",
        column1="sale_order_id",
        column2="product_load_id",
        string="Caricamenti Prodotti",

    )
    note_modulo_agente = fields.Char(string='Note agente ', required=False, copy=False, readonly=False, default='', )
    note_modulo_installazione = fields.Char(string='Note installazione ', required=False, copy=False, readonly=False, default='', )

    x_show_manager_fields = fields.Boolean(
        string="Mostra campi riservati al manager",
        compute="_compute_x_show_manager_fields",
    )

    def _compute_x_show_manager_fields(self):
        is_manager = (
            self.env.user.has_group('sales_team.group_sale_manager')
            or self.env.user.has_group('lasercom_2_13.group_admin_lav')
        )
        for order in self:
            order.x_show_manager_fields = is_manager

    x_note_installazione_editable = fields.Boolean(
        string="Note installazione modificabile",
        compute="_compute_x_note_installazione_editable",
    )

    def _compute_x_note_installazione_editable(self):
        can_edit = (
            self.env.user.has_group('sales_team.group_sale_salesman_all_leads')
            or self.env.user.has_group('lasercom_2_13.group_admin_lav')
        )
        for order in self:
            order.x_note_installazione_editable = can_edit

    # Campi della tab Caricamento Prodotti che l'utente normale non puo' piu'
    # toccare dopo la conferma del modulo.
    # x_load_ids resta fuori: e' derivato dalle righe ordine tramite
    # _onchange_order_line_sync_x_load_ids, quindi bloccarlo lato server
    # impedirebbe anche le normali modifiche alle righe dell'ordine
    # confermato. In vista e' comunque readonly quando il modulo e' confermato.
    _X_LOAD_LOCKED_FIELDS = {
        'x_load_line_ids',
        'x_load_line_deduction_ids',
        'x_load_line_deduction_si_ids',
        'note_modulo_installazione',
        'note_modulo_agente',
        'date_module',
        'date_installation',
        'price_aggiunt_inst',
        'sale_val_usage_text',
    }

    # Campi che restano governati dal blocco del Caricamento (x_load_locked)
    # anche a ordine confermato: il venditore li compila dopo la conferma
    # dell'ordine, fino alla Conferma Modulo. 'state' resta fuori perche' lo
    # scrivono i flussi standard (Blocca, Annulla, auto-blocco alla conferma).
    _X_ORDER_LOCK_EXEMPT_FIELDS = _X_LOAD_LOCKED_FIELDS | {
        'x_load_ids',
        'x_modulo_confermato',
        'state',
    }

    x_modulo_confermato = fields.Boolean(
        string="Modulo confermato",
        readonly=True,
        copy=False,
        help="Impostato dal tasto Conferma Modulo dopo i controlli sul "
             "Caricamento Prodotti e la generazione del PDF del Modulo "
             "Installazione.",
    )

    x_load_locked = fields.Boolean(
        string="Caricamento bloccato",
        compute="_compute_x_load_locked",
        help="Vero quando il modulo e' gia' confermato e l'utente non e' "
             "Sales Manager ne' Admin LAV: la tab Caricamento Prodotti "
             "diventa di sola lettura. La conferma dell'ordine non blocca: "
             "il venditore deve poter applicare il caricamento e compilare "
             "SI/NO prima di confermare il modulo.",
    )

    @api.depends('x_modulo_confermato')
    def _compute_x_load_locked(self):
        can_edit_confirmed = (
            self.env.user.has_group('sales_team.group_sale_manager')
            or self.env.user.has_group('lasercom_2_13.group_admin_lav')
        )
        for order in self:
            order.x_load_locked = (
                not can_edit_confirmed and order.x_modulo_confermato
            )

    x_order_lines_locked = fields.Boolean(
        string="Ordine bloccato",
        compute="_compute_x_order_lines_locked",
        help="Vero quando l'ordine e' confermato e l'utente non e' Sales "
             "Manager ne' Admin LAV: l'ordine diventa di sola lettura, "
             "tranne il Caricamento Prodotti fino alla Conferma Modulo.",
    )

    @api.depends('state')
    @api.depends_context('uid')
    def _compute_x_order_lines_locked(self):
        can_edit_confirmed = (
            self.env.user.has_group('sales_team.group_sale_manager')
            or self.env.user.has_group('lasercom_2_13.group_admin_lav')
        )
        for order in self:
            order.x_order_lines_locked = (
                not can_edit_confirmed and order.state in ('sale', 'done')
            )

    def _check_order_lines_not_locked(self):
        """Ordine confermato: l'utente normale non puo' modificare,
        aggiungere o togliere righe salvando l'ordine. Le scritture interne
        (sudo) non vengono bloccate."""
        if self.env.su:
            return

        locked = self.filtered(lambda o: o.x_order_lines_locked)
        if locked:
            raise UserError(_(
                "L'ordine e' confermato: le righe dell'ordine possono essere "
                "modificate solo da un Sales Manager o da un Admin LAV.\n\n"
                "Ordini: %s"
            ) % ", ".join(locked.mapped('display_name')))

    def _check_order_not_locked_fields(self, vals):
        """Ordine confermato: l'utente normale non puo' modificare i campi
        dell'ordine visibili nel form. Si bloccano solo i campi che la vista
        mette in sola lettura (vedi fields_view_get): i campi tecnici scritti
        dai flussi standard (es. procurement_group_id alla conferma) passano."""
        if self.env.su:
            return

        locked = self.filtered(lambda o: o.x_order_lines_locked)
        if not locked:
            return

        arch = self.fields_view_get(view_type='form')['arch']
        locked_fields = set(etree.XML(arch).xpath("//field[@x_order_lock='1']/@name"))
        forbidden = set(vals) & locked_fields
        if not forbidden:
            return

        raise UserError(_(
            "L'ordine e' confermato: e' in sola lettura e puo' essere "
            "modificato solo da un Sales Manager o da un Admin LAV.\n\n"
            "Ordini: %s\nCampi: %s"
        ) % (
            ", ".join(locked.mapped('display_name')),
            ", ".join(sorted(self._fields[f].string for f in forbidden)),
        ))

    def _check_x_load_not_locked(self):
        """Blocca le modifiche al Caricamento Prodotti a modulo confermato.

        Il controllo lato vista (readonly) copre l'interfaccia, questo copre
        import, chiamate RPC e ogni altra scrittura fatta dall'utente. Le
        scritture interne del modulo girano in sudo (env.su) e non vengono
        bloccate."""
        if self.env.su or self.env.context.get('skip_x_load_lock'):
            return

        locked = self.filtered(lambda o: o.x_load_locked)

        if not locked:
            return

        raise UserError(_(
            "Modulo gia' confermato: il Caricamento Prodotti non e' piu' "
            "modificabile.\n\n"
            "Ordini interessati:\n%s\n\n"
            "Per variazioni rivolgersi a un Sales Manager o a un Admin LAV."
        ) % "\n".join("- %s" % order.display_name for order in locked))

    def _sync_x_load_ids_from_order_lines(self):
        for order in self:
            load_ids = []

            for line in order.order_line:
                if line.display_type:
                    continue

                load = line.x_load_id

                if not load and line.product_id:
                    load = line.product_id.product_tmpl_id.x_load_id
                    line.x_load_id = load

                if load:
                    load_ids.append(load.id)

            load_ids = list(dict.fromkeys(load_ids))

            if load_ids:
                order.x_load_ids = [(6, 0, load_ids)]
            else:
                order.x_load_ids = [(5, 0, 0)]

    @api.onchange("order_line")
    def _onchange_order_line_sync_x_load_ids(self):
        self._sync_x_load_ids_from_order_lines()
        #self.action_apply_product_load()

    def _get_pricelist_extra(self, product, qty=1.0):
        """Prezzo extra del modulo: Prezzo fisso (fixed_price) della regola
        del listino dell'ordine che si applica al prodotto; 0 senza regola o
        se la regola non e' a prezzo fisso."""
        self.ensure_one()
        if not product or not self.pricelist_id:
            return 0.0
        res = self.pricelist_id._compute_price_rule(
            [(product, qty or 1.0, self.partner_id)],
            date=self.date_order,
        )
        rule = self.env['product.pricelist.item'].browse(res[product.id][1])
        if rule and rule.compute_price == 'fixed':
            return rule.fixed_price or 0.0
        return 0.0

    def _rebuild_x_load_lines_from_loads(self):
        for order in self:
            commands = [(5, 0, 0)]
            sequence = 10

            lines = order.order_line.filtered(
                lambda l: not l.display_type and l.x_load_id
            )

            # Raggruppo per modulo x_load_id, sommando le quantità
            qty_by_load = {}

            for so_line in lines:
                load = so_line.x_load_id
                if not load:
                    continue

                if load.id not in qty_by_load:
                    qty_by_load[load.id] = {
                        "load": load,
                        "qty": 0.0,
                        "first_sale_line": so_line,
                    }

                qty_by_load[load.id]["qty"] += so_line.product_uom_qty or 0.0

            for data in qty_by_load.values():
                load = data["load"]
                qta_multi = data["qty"]
                first_sale_line = data["first_sale_line"]

                # Riga di testata derivata dalla riga ordine
                commands.append((0, 0, {
                    "x_load_id": load.id,
                    "sequence": sequence,
                    "product_id": first_sale_line.product_id.id if first_sale_line.product_id else False,
                    "product_uom_qty": qta_multi,
                    "price_unit": first_sale_line.purchase_price or 0.0,
                    "name": first_sale_line.name,
                }))
                sequence += 10

                # Righe del modulo caricamento prodotti
                for ll in load.line_ids.sorted(key=lambda l: (l.sequence, l.id)):
                    commands.append((0, 0, {
                        "x_load_id": load.id,
                        "sequence": sequence,
                        "display_type": ll.display_type,
                        "name": ll.name or (ll.product_id.display_name if ll.product_id else False),
                        "name": ll.name or (ll.product_id.display_name if ll.product_id else False),
                        "tag_true": ll.tag_true,
                        "tag_ids": [(6, 0, ll.tag_ids.ids)],
                        "editable": ll.editable,
                        "tipo_vetrina": ll.tipo_vetrina,
                        "product_id": ll.product_id.id if ll.product_id else False,
                        "x_lavorazione": ll.x_lavorazione,
                        "product_uom_height": ll.product_uom_height,
                        "product_uom_length": ll.product_uom_length,
                        "product_uom_width": ll.product_uom_width,
                        "product_uom_qty": 0.0 if ll.display_type else (ll.product_uom_qty or 0.0) * qta_multi,
                        "price_unit": 0.0 if ll.display_type else (ll.product_id.standard_price or 0.0),
                        "price_extra": 0.0 if ll.display_type else order._get_pricelist_extra(ll.product_id, ll.product_uom_qty),
                        "supplier_id": ll.supplier_id.id if ll.supplier_id and not ll.display_type else False,
                        "note": ll.note,
                    }))
                    sequence += 10

            order.x_load_line_ids = commands

    def action_apply_product_load_if_empty(self):
        """Bottone "Applica Caricamento" nell'header, usato dai venditori.

        Se le righe di caricamento sono gia' valorizzate salta la generazione,
        cosi' il venditore non puo' sovrascrivere il lavoro fatto sulle righe.
        La sostituzione resta possibile agli amministratori con i bottoni
        della tab Caricamento Prodotti, che chiamano direttamente
        action_apply_product_load."""
        self._check_x_load_not_locked()

        for order in self:
            if order.x_load_line_ids:
                _logger.info(
                    "Applica Caricamento saltato per l'ordine %s: righe di caricamento gia' presenti.",
                    order.display_name,
                )
                continue
            order.action_apply_product_load()
        return True

    def action_apply_product_load(self, replace=True):
        # Esegue in sudo: il venditore deve poter lanciare il caricamento
        # anche se non ha (piu') accesso in scrittura ai moduli
        # x.product.load / x.product.load.line, che restano di sola lettura
        # per il suo gruppo.
        self = self.sudo()
        SaleOrderXLoadLine = self.env["sale.order.x_load_line"].sudo()

        for order in self:
            if not order.id or not isinstance(order.id, int):
                raise UserError(_("Salva prima il preventivo prima di applicare il caricamento prodotti."))

            order_lines = order.order_line.filtered(
                lambda l: not l.display_type and l.product_id
            ).sorted(key=lambda l: (l.sequence, l.id))

            if not order_lines:
                raise UserError(_("Non sono presenti righe prodotto nell'ordine."))

            def _get_optional_products(line):
                template = line.product_id.product_tmpl_id if line.product_id else False
                if not template:
                    return self.env["product.product"]
                return getattr(template, "optional_product_ids", self.env["product.product"])

            def _get_line_load(line):
                if line.x_load_id:
                    return line.x_load_id

                template = line.product_id.product_tmpl_id if line.product_id else False
                if template and template.x_load_id:
                    return template.x_load_id

                return self.env["x.product.load"]

            def _is_main_line(line):
                return bool(_get_optional_products(line) and _get_line_load(line))

            main_lines = order_lines.filtered(lambda l: _is_main_line(l))
            if not main_lines:
                raise UserError(_("Nessuna riga ordine contiene un prodotto principale con modulo di caricamento."))

            if replace and order.x_load_line_ids:
                order.x_load_line_ids.unlink()

            # Con piu' distributori (moduli) nel contratto: dal secondo modulo
            # le etichette prendono il suffisso _2, _3, ... e gli articoli del
            # contratto non vanno a SI (a SI resta solo il prodotto principale).
            multi_module = len(main_lines) > 1
            module_index = 0
            tag_cache = {}

            sequence = 10
            current_main_line = False
            current_generated_by_product = {}
            current_optional_counter = defaultdict(int)

            for so_line in order_lines:
                product = so_line.product_id
                qty = so_line.product_uom_qty or 0.0

                if qty <= 0.0:
                    raise UserError(
                        _("La quantità del prodotto '%s' deve essere maggiore di zero.") % product.display_name)

                if _is_main_line(so_line):
                    module_index += 1
                    current_main_line = so_line
                    current_generated_by_product = {}
                    current_optional_counter = defaultdict(int)

                    load = _get_line_load(so_line)

                    if not load.line_ids:
                        raise UserError(_(
                            "Il modulo di caricamento '%s' collegato al prodotto '%s' non contiene righe."
                        ) % (
                                            load.display_name,
                                            product.display_name,
                                        ))

                    # Riga testata prodotto principale
                    SaleOrderXLoadLine.create({
                        "order_id": order.id,
                        "x_load_id": load.id,
                        "sequence": sequence,
                        "product_id": product.id,
                        "product_uom_qty": qty,
                        "price_unit": so_line.purchase_price or 0.0,
                        "price_extra": 0.0,
                        "name": so_line.name,
                        "editable": False,
                        "etichetta_si": "yes",
                        "product_cassetti_slave": False
                    })
                    sequence += 10

                    # Righe modulo caricamento
                    for ll in load.line_ids.sorted(key=lambda l: (l.sequence, l.id)):
                        vals = {
                            "order_id": order.id,
                            "x_load_id": load.id,
                            "sequence": sequence,
                            "display_type": ll.display_type,
                            "name": ll.name or (ll.product_id.display_name if ll.product_id else False),
                            "product_id": ll.product_id.id if ll.product_id and not ll.display_type else False,
                            "product_uom_height": ll.product_uom_height,
                            "product_uom_length": ll.product_uom_length,
                            "product_uom_width": ll.product_uom_width,
                            "product_uom_qty": 0.0 if ll.display_type else (ll.product_uom_qty or 0.0) * qty,
                            # Il prezzo unitario arriva sempre dal costo del
                            # prodotto (standard_price) e il prezzo extra dal
                            # listino dell'ordine, non dalla riga del modulo
                            # di caricamento.
                            "price_unit": 0.0 if ll.display_type else (ll.product_id.standard_price or 0.0),
                            "price_extra": 0.0 if ll.display_type else order._get_pricelist_extra(ll.product_id, ll.product_uom_qty),
                            "supplier_id": ll.supplier_id.id if ll.supplier_id and not ll.display_type else False,
                            "editable": ll.editable,
                            "tipo_vetrina": ll.tipo_vetrina,
                            "note": ll.note,
                            "x_lavorazione": ll.x_lavorazione,
                            "tag_true": ll.tag_true,
                            "tag_ids": [(6, 0, order._get_module_tags(
                                ll.tag_ids, module_index, tag_cache).ids)],
                            "product_cassetti_slave": False
                        }

                        created_line = SaleOrderXLoadLine.create(vals)

                        if created_line.product_id and not created_line.display_type:
                            current_generated_by_product.setdefault(
                                created_line.product_id.product_tmpl_id.id,
                                created_line
                            )

                        sequence += 10

                    continue

                # Riga accessoria/successiva
                if not current_main_line:
                    continue

                product_key = product.product_tmpl_id.id

                current_optional_counter[product_key] += 1
                if current_optional_counter[product_key] > 1:
                    raise UserError(_(
                        "Nel blocco del prodotto principale '%s' il prodotto '%s' "
                        "è stato inserito più di una volta."
                    ) % (
                                        current_main_line.product_id.display_name,
                                        product.display_name,
                                    ))

                target_line = current_generated_by_product.get(product_key)

                if target_line:
                    target_vals = {
                        "product_uom_qty": (target_line.product_uom_qty or 0.0) * qty,
                        "tipo_vetrina": False,
                        "editable": True,
                    }
                    if not multi_module:
                        target_vals["etichetta_si"] = "yes"
                    target_line.write(target_vals)

            order._apply_deduction_templates(replace=replace)
            order._sync_deduction_with_load_lines()

            order._compute_amount_lav()
        return True

    def _get_module_tags(self, tags, module_index, cache=None):
        """Etichette per il modulo numero module_index del contratto: il
        primo usa quelle del caricamento, dal secondo si usa l'etichetta con
        il suffisso _<numero> (es. VETRINA_2), creata se non esiste."""
        if module_index <= 1 or not tags:
            return tags
        cache = {} if cache is None else cache
        Tag = self.env['x.product.load.tag'].sudo().with_context(lang=False)
        result = Tag.browse()
        for tag in tags.with_context(lang=False):
            name = '%s_%d' % (tag.name, module_index)
            if name not in cache:
                cache[name] = (Tag.search([('name', '=', name)], limit=1)
                               or Tag.create({'name': name, 'color': tag.color}))
            result |= cache[name]
        return result

    def _sync_deduction_with_load_lines(self):
        """Al salvataggio e alla Conferma Modulo le righe in sottrazione dei
        prodotti a SI nel Caricamento Prodotti vengono forzate a SI e marcate
        (x_hidden_by_load): sono le sole visibili. Se il prodotto non e' piu'
        a SI nel caricamento la riga torna con SI/NO vuoto."""
        for order in self.sudo():
            si_products = order.x_load_line_ids.filtered(
                lambda l: l.etichetta_si == 'yes'
                          and not l.display_type
                          and l.product_id
            ).mapped('product_id')

            deductions = order.with_context(active_test=False).x_load_line_deduction_ids
            order._sync_deduction_si(deductions, si_products)

    def _sync_deduction_si(self, deductions, si_products):
        to_si = deductions.filtered(
            lambda d: d.product_id and d.product_id in si_products
                      and not (d.active and d.x_hidden_by_load
                               and d.etichetta_si == 'yes')
        )
        to_reset = deductions.filtered(
            lambda d: d.x_hidden_by_load and d.product_id not in si_products
        )

        if to_si:
            to_si.write({
                'active': True,
                'x_hidden_by_load': True,
                'etichetta_si': 'yes',
            })
            # Senza quantita' prende quella del prodotto a SI nel caricamento.
            si_lines = self.x_load_line_ids.filtered(
                lambda l: l.etichetta_si == 'yes' and not l.display_type
            )
            for deduction in to_si.filtered(
                lambda d: float_compare(d.product_uom_qty, 0.0, precision_digits=4) <= 0
            ):
                deduction.product_uom_qty = sum(si_lines.filtered(
                    lambda l: l.product_id == deduction.product_id
                ).mapped('product_uom_qty'))
        if to_reset:
            to_reset.write({
                'active': True,
                'x_hidden_by_load': False,
                'etichetta_si': False,
            })

    def _apply_deduction_templates(self, replace=True):
        """Aggiunge ai Prodotti in sottrazione dell'ordine le righe del
        template Prodotti in Sottrazione (x.product.load.deduction).

        Le righe manuali non vengono toccate. Con replace le righe gia'
        generate dal template vengono ricreate, altrimenti si aggiungono solo
        quelle del template non ancora presenti sull'ordine."""
        templates = self.env["x.product.load.deduction"].sudo().search([])
        Deduction = self.env["sale.order.x_load_line_deduction"].sudo()

        for order in self:
            # Anche le righe archiviate (prodotto a SI nel caricamento):
            # altrimenti verrebbero ricreate dal template.
            all_deductions = order.with_context(active_test=False).x_load_line_deduction_ids
            from_template = all_deductions.filtered(
                lambda l: l.deduction_template_id
            )

            if replace:
                from_template.unlink()
                existing_templates = self.env["x.product.load.deduction"]
            else:
                existing_templates = from_template.mapped("deduction_template_id")

            sequence = max(
                (all_deductions.exists().mapped("sequence") or [0])
            ) + 10

            for template in templates - existing_templates:
                Deduction.create({
                    "order_id": order.id,
                    "deduction_template_id": template.id,
                    "sequence": sequence,
                    "product_id": template.product_id.id,
                    "name": template.name or template.product_id.display_name,
                    "product_uom_qty": template.product_uom_qty,
                    "price_unit": template.product_id.standard_price or 0.0,
                })
                sequence += 10




    def _check_optional_product_blocks(self):
        """
        Controlla le righe ordine per blocchi.

        Un blocco inizia quando viene incontrato un prodotto che ha optional_product_ids.
        Le righe successive, fino al prossimo prodotto con optional_product_ids,
        sono considerate prodotti opzionali del prodotto principale precedente.

        Regole:
        - il prodotto opzionale deve appartenere agli optional_product_ids del prodotto principale;
        - lo stesso prodotto opzionale non può comparire più di una volta nello stesso blocco.
        """
        for order in self:
            current_main_line = False
            current_allowed_optional_ids = set()
            current_optional_counter = defaultdict(int)

            def flush_current_block():
                """
                Valida il blocco corrente prima di aprirne uno nuovo.
                """
                if not current_main_line:
                    return

                duplicated_ids = [
                    product_id
                    for product_id, count in current_optional_counter.items()
                    if count > 1
                ]

                if duplicated_ids:
                    duplicated_products = self.env["product.product"].browse(duplicated_ids)
                    duplicated_names = "\n".join(
                        "- %s" % product.display_name
                        for product in duplicated_products
                    )
                    raise UserError(_(
                        "Nel blocco del prodotto principale '%s' ci sono prodotti opzionali ripetuti:\n%s"
                    ) % (current_main_line.product_id.display_name, duplicated_names))

            order_lines = order.order_line.filtered(
                lambda l: not l.display_type and l.product_id
            ).sorted(key=lambda l: (l.sequence, l.id))

            for so_line in order_lines:
                product = so_line.product_id
                template = product.product_tmpl_id

                optional_products = getattr(template, "optional_product_ids", False)

                # Nuovo prodotto principale: chiudo il blocco precedente e apro il nuovo.
                if optional_products:
                    flush_current_block()

                    current_main_line = so_line
                    current_allowed_optional_ids = set(optional_products.ids)
                    current_optional_counter = defaultdict(int)
                    continue

                # Se non c'è ancora un prodotto principale, ignoro il prodotto.
                # In alternativa si può bloccare, ma per ora lo lasciamo passare.
                if not current_main_line:
                    continue


                current_optional_counter[product.id] += 1

            # Valido anche l'ultimo blocco
            flush_current_block()
    x_load_line_ids = fields.One2many(
        "sale.order.x_load_line",
        "order_id",
        string="Righe Caricamento (in ordine)",
        copy=False,
    )

    x_load_line_deduction_ids = fields.One2many(
        "sale.order.x_load_line_deduction",
        "order_id",
        string="Righe Sottrazione Caricamento",
        copy=False,
    )

    # A modulo confermato la vista mostra solo i prodotti in sottrazione a SI.
    x_load_line_deduction_si_ids = fields.One2many(
        "sale.order.x_load_line_deduction",
        "order_id",
        string="Prodotti in sottrazione a SI",
        # Solo quelle forzate a SI dai prodotti a SI del caricamento.
        domain=[('etichetta_si', '=', 'yes'), ('x_hidden_by_load', '=', True)],
        copy=False,
    )

    x_has_load_line = fields.Boolean(
        string='Caricamento gia valorizzato',
        compute='_compute_x_has_load_line',
        store=False,
        help="Usato per nascondere il bottone Applica Caricamento nell'header "
             "quando le righe di caricamento sono gia' presenti."
    )

    @api.depends('x_load_line_ids')
    def _compute_x_has_load_line(self):
        for order in self:
            order.x_has_load_line = bool(order.x_load_line_ids)


    price_subtotal_lav = fields.Monetary(compute='_compute_amount_lav', compute_sudo=True, string='Totale costi installazione', readonly=True, store=True)
    price_aggiunt_inst = fields.Monetary(string='Costo aggiuntivo installazione', digits='Product Price', default=0.0)
    date_module = fields.Date(string='Consegna Richiesta dal Cliente',  copy=False,
                                default=_default_validity_date_2)
    date_installation = fields.Date(string='Installazione prevista il',  copy=False,
                                default=_default_validity_date_2)



    date_installation_display = fields.Char(
        string="Mese previsto per l'installazione",
        compute="_compute_date_installation_display",
    )

    @api.depends("date_installation_display","date_installation")
    def _compute_date_installation_display(self):
        for record in self:
            record.date_installation_display = (
                record.date_installation.strftime("%m/%Y")
                if record.date_installation
                else False
            )

    date_module_display = fields.Char(
        string="Mese previsto per la consegna",
        compute="_compute_date_module_display",
    )

    @api.onchange("date_module")
    def _onchange_period_date(self):
        if self.date_module:
            self.date_module = self.date_module.replace(day=1)


    @api.depends("date_module_display","date_module")
    def _compute_date_module_display(self):
        for record in self:
            record.date_module_display = (
                record.date_module.strftime("%m/%Y")
                if record.date_module
                else False
            )

    #@api.onchange("company_id")
    #def _onchange_company_id_set_default_load(self):
    #    for order in self:
    #        if not order.x_load_ids and order.company_id.x_default_product_load_id:
    #            order.x_load_ids = [(6, 0, [order.company_id.x_default_product_load_id.id])]
    def action_open_import_load_lines_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Seleziona righe da Caricamento"),
            "res_model": "x.sale.order.import.load.lines.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_order_id": self.id,
                "default_load_id": self.x_load_id.id,
            },
        }

    def _check_unique_si_per_tag_group_on_order(self):
        """
        Controlla che, per ogni gruppo tag, esista una sola riga con etichetta_si = 'yes'.
        Controllo da eseguire sul salvataggio dell'ordine, non come constraint globale.
        """
        for order in self:
            checked_tags = set()

            lines = order.x_load_line_ids.filtered(
                lambda l: not l.display_type
                          and l.etichetta_si == 'yes'
                          and l.tag_ids
            )

            for line in lines:
                for tag in line.tag_ids:
                    if tag.id in checked_tags:
                        continue

                    same_tag_yes_lines = lines.filtered(
                        lambda l: tag in l.tag_ids
                    )

                    if len(same_tag_yes_lines) > 1:
                        product_names = "\n".join(
                            "- %s" % (l.product_id.display_name or l.name or _("Riga senza prodotto"))
                            for l in same_tag_yes_lines
                        )

                        raise ValidationError(_(
                            "Attenzione: per questo gruppo di etichette c'e' gia' un SI.\n\n"
                            "Etichetta: %s\n"
                            "Righe in conflitto:\n%s"
                        ) % (
                                                  tag.name,
                                                  product_names,
                                              ))

                    checked_tags.add(tag.id)








    x_filter_tag_id = fields.Many2one(
        'x.product.load.tag',
        string='Filtra per etichetta'
    )
    x_load_line_filtered_ids = fields.Many2many(
        'sale.order.x_load_line',
        compute='_compute_x_load_line_filtered_ids',
        string='Righe filtrate'
    )
    @api.depends('x_load_line_ids', 'x_load_line_ids.tag_ids', 'x_filter_tag_id')
    def _compute_x_load_line_filtered_ids(self):
        for order in self:
            if order.x_filter_tag_id:
                order.x_load_line_filtered_ids = order.x_load_line_ids.filtered(
                    lambda l: order.x_filter_tag_id in l.tag_ids
                )
            else:
                order.x_load_line_filtered_ids = order.x_load_line_ids
    def action_refresh_tag_filter(self):
        self._compute_x_load_line_filtered_ids()
        return True
    x_tag_warning_visible = fields.Boolean(
        string='Mostra warning etichette',
        compute='_compute_x_tag_warning',
        store=False
    )

    x_tag_warning_message = fields.Html(
        string='Messaggio warning etichette',
        compute='_compute_x_tag_warning',
        sanitize=False,
        store=False
    )


    @api.depends(
        'x_load_line_ids',
        'x_load_line_ids.tag_ids',
        'x_load_line_ids.etichetta_si',
        'x_load_line_ids.display_type',
    )
    def _compute_x_tag_warning(self):
        for order in self:
            order.x_tag_warning_visible = False
            order.x_tag_warning_message = False

            conflicts = []
            lines = order.x_load_line_ids.filtered(lambda l: not l.display_type and l.tag_ids)

            yes_lines = lines.filtered(lambda l: l.etichetta_si == 'yes')

            for line in yes_lines:
                same_group_yes = yes_lines.filtered(
                    lambda l: l.id != line.id and bool(l.tag_ids & line.tag_ids)
                )
                if same_group_yes:
                    tags = ', '.join(line.tag_ids.mapped('name'))
                    conflicts.append(tags)

            if conflicts:
                unique_conflicts = sorted(set(conflicts))
                order.x_tag_warning_visible = True
                order.x_tag_warning_message = _(
                    "<div class='alert alert-danger' role='alert'>"
                    "<strong>Attenzione:</strong> esistono più righe con valore SI per lo stesso gruppo etichetta: %s"
                    "</div>"
                ) % ', '.join(unique_conflicts)

    def action_open_product_load_fullscreen(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': 'Caricamento Prodotti',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'view_id': self.env.ref(
                'lasercom_2_13.view_sale_order_product_load_fullscreen_form'
            ).id,
            'target': 'current',
            'context': dict(
                self.env.context,
                form_view_initial_mode='edit',
            ),
        }

    def action_open_sale_order_standard_form(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': 'Ordine di vendita',
            'res_model': 'sale.order',
            'res_id': self.id,
            'view_mode': 'form',
            'view_id': self.env.ref('sale.view_order_form').id,
            'target': 'current',
            'context': dict(
                self.env.context,
                form_view_initial_mode='edit',
            ),
        }

    def action_open_sale_order_standard_form_note_modello(self):
        self.ensure_one()

        action = self.action_open_sale_order_standard_form()
        action['context'] = dict(action['context'], open_notebook_tab='Note modello')
        return action

    def write(self, vals):
        if set(vals) & self._X_LOAD_LOCKED_FIELDS:
            self._check_x_load_not_locked()

        if 'order_line' in vals:
            self._check_order_lines_not_locked()

        self._check_order_not_locked_fields(vals)

        # Il controllo SI per gruppo etichetta si fa una volta sola a fine
        # salvataggio: riga per riga fallirebbe se nello stesso salvataggio
        # l'utente mette a NO la vecchia riga SI dopo aver messo a SI la nuova.
        # Lo stesso vale per SI con quantita' > 0: le righe toccate
        # dall'utente si raccolgono in x_si_qty_touched e si controllano a
        # fine salvataggio (es. SI e misure della lavorazione insieme).
        touched = _SiQtyTouched()
        res = super(SaleOrder, self.with_context(
            x_defer_si_tag_check=True,
            x_si_qty_touched=touched,
        )).write(vals)

        # Scadenza del preventivo = data preventivo + 30 giorni.
        if 'date_order' in vals and 'validity_date' not in vals:
            self._set_validity_date_from_date_order()

        if 'x_load_line_ids' in vals and not self.env.context.get('skip_unique_si_tag_check'):
            self._check_unique_si_per_tag_group_on_order()

        # Al salvataggio dall'ordine anche gli ordini gia' esistenti
        # allineano le sottrazioni al caricamento.
        if not self.env.su:
            self._sync_deduction_with_load_lines()

        for model, ids in touched.ids.items():
            self.env[model].browse(ids).exists()._check_si_qty_positive()

        return res


    @api.model
    def fields_view_get(self, view_id=None, view_type='form', toolbar=False, submenu=False):
        """Per chi non e' Sales Manager ne' Admin LAV toglie i tasti
        aggiungi/elimina dalle liste delle righe di caricamento e dei
        prodotti in sottrazione: il venditore puo' solo modificare le righe
        generate da Applica Caricamento."""
        res = super(SaleOrder, self).fields_view_get(
            view_id=view_id, view_type=view_type, toolbar=toolbar, submenu=submenu
        )

        if view_type != 'form':
            return res

        if (self.env.user.has_group('sales_team.group_sale_manager')
                or self.env.user.has_group('lasercom_2_13.group_admin_lav')):
            return res

        locked_fields = ('x_load_line_ids', 'x_load_line_deduction_ids', 'x_load_line_deduction_si_ids')

        def _lock_tree(tree):
            tree.set('create', 'false')
            tree.set('delete', 'false')
            for control in tree.xpath("./control"):
                tree.remove(control)

        doc = etree.XML(res['arch'])
        for field_name in locked_fields:
            for tree in doc.xpath("//field[@name='%s']/tree" % field_name):
                _lock_tree(tree)
        self._x_apply_order_lock_readonly(doc)
        res['arch'] = etree.tostring(doc, encoding='unicode')

        for field_name in locked_fields:
            tree_view = res.get('fields', {}).get(field_name, {}).get('views', {}).get('tree')
            if tree_view:
                sub_doc = etree.XML(tree_view['arch'])
                _lock_tree(sub_doc)
                tree_view['arch'] = etree.tostring(sub_doc, encoding='unicode')

        return res

    @api.model
    def _x_apply_order_lock_readonly(self, doc):
        """Ordine confermato: rende di sola lettura per il venditore tutti i
        campi del form (x_order_lines_locked), tranne quelli del Caricamento
        Prodotti, che seguono x_load_locked, e quelli del chatter.

        Lavora sui modifiers gia' calcolati da Odoo e marca i campi bloccati
        con x_order_lock="1", usato anche dal controllo lato server in write."""
        if not doc.xpath("//field[@name='x_order_lines_locked']"):
            return

        lock_leaf = ['x_order_lines_locked', '=', True]

        for node in doc.xpath("//field[not(ancestor::field)]"):
            name = node.get('name')
            if (name in self._X_ORDER_LOCK_EXEMPT_FIELDS
                    or name == 'x_order_lines_locked'
                    or name.startswith(('message_', 'activity_'))):
                continue

            modifiers = json.loads(node.get('modifiers') or '{}')
            if modifiers.get('invisible') is True:
                continue

            readonly = modifiers.get('readonly', False)
            if readonly is True:
                continue
            if readonly:
                readonly = ['|', lock_leaf] + expression.normalize_domain(readonly)
            else:
                readonly = [lock_leaf]

            modifiers['readonly'] = readonly
            node.set('modifiers', json.dumps(modifiers))
            node.set('x_order_lock', '1')

    def action_conferma_modulo(self):
        """
        Tasto Conferma Modulo: controlla il Caricamento Prodotti, genera il
        PDF del Modulo Installazione e blocca il caricamento per gli utenti
        non manager. Non cambia lo stato dell'ordine: la conferma
        dell'ordine resta al tasto Conferma standard.
        """
        self._check_conferma_modulo_allowed()
        self._check_etichetta_si_on_editable_load_lines()
        self._check_lavorazione_si_price_subtotal()
        for order in self:
            order.x_load_line_ids._check_si_qty_positive()

        # Le sottrazioni dei prodotti a SI nel caricamento vanno a SI; il
        # controllo della Qta vale anche per loro.
        self._sync_deduction_with_load_lines()
        for order in self:
            order.x_load_line_deduction_ids._check_si_qty_positive()

        for order in self:
            order._generate_installation_module_pdf()

        self.write({'x_modulo_confermato': True})

        return True

    def action_sblocca_modulo(self):
        """Tasto Sblocca Modulo (solo Sales Manager e Admin LAV): toglie la
        Conferma Modulo, il Caricamento Prodotti torna modificabile anche per
        il venditore e il modulo va confermato di nuovo (nuovi controlli e
        nuovo PDF)."""
        user = self.env.user
        if not (user.has_group('sales_team.group_sale_manager')
                or user.has_group('lasercom_2_13.group_admin_lav')):
            raise UserError(_(
                "Solo un Sales Manager o un Admin LAV puo' sbloccare il modulo."))

        orders = self.filtered('x_modulo_confermato')
        if not orders:
            raise UserError(_("Il modulo non e' confermato."))

        orders.sudo().write({'x_modulo_confermato': False})
        for order in orders:
            order.message_post(body=_(
                "Modulo d'ordine sbloccato da %s: il Caricamento Prodotti e' "
                "di nuovo modificabile e il modulo va confermato di nuovo."
            ) % user.name)
        return True

    def _check_conferma_modulo_allowed(self):
        """
        Stesse condizioni della visibilita' del tasto Conferma Modulo, ripetute
        lato server per le chiamate RPC: ordine non annullato, modulo non
        ancora confermato e Caricamento Prodotti gia' applicato.
        """
        errors = []

        for order in self:
            if order.state == 'cancel':
                errors.append(_("- %s: ordine annullato") % order.display_name)
            elif order.x_modulo_confermato:
                errors.append(_("- %s: modulo gia' confermato") % order.display_name)
            elif not order.x_load_line_ids:
                errors.append(_("- %s: Caricamento Prodotti non applicato") % order.display_name)

        if not errors:
            return

        raise UserError(_(
            "Impossibile confermare il modulo.\n\n%s"
        ) % "\n".join(errors))

    def action_confirm(self):
        self._check_data_contratto()
        self._check_validity_date()
        return super(SaleOrder, self).action_confirm()

    # ------------------------------------------------------------------
    # Scadenza del preventivo e aggiornamento prezzi
    # ------------------------------------------------------------------
    _QUOTATION_VALIDITY_DAYS = 30

    validity_date = fields.Date(
        default=lambda self: self._get_quotation_validity_date())

    def _get_quotation_validity_date(self, date_order=None):
        """Scadenza del preventivo: data del preventivo (nel fuso
        dell'utente) + 30 giorni."""
        date_order = fields.Datetime.to_datetime(
            date_order or (self[:1].date_order if self else False)
            or fields.Datetime.now())
        local_date = fields.Datetime.context_timestamp(self, date_order).date()
        return local_date + timedelta(days=self._QUOTATION_VALIDITY_DAYS)

    @api.onchange('date_order')
    def _onchange_date_order_validity_date(self):
        for order in self:
            if order.state in (False, 'draft', 'sent'):
                order.validity_date = order._get_quotation_validity_date(order.date_order)

    @api.model
    def create(self, vals):
        if vals.get('date_order') and not vals.get('validity_date'):
            vals['validity_date'] = self._get_quotation_validity_date(vals['date_order'])
        return super(SaleOrder, self).create(vals)

    def _set_validity_date_from_date_order(self):
        for order in self.filtered(lambda o: o.state in ('draft', 'sent') and o.date_order):
            validity = order._get_quotation_validity_date(order.date_order)
            if order.validity_date != validity:
                super(SaleOrder, order).write({'validity_date': validity})

    def _check_validity_date(self):
        """Un preventivo scaduto (oggi oltre la data di scadenza) non si
        puo' confermare."""
        expired = self.filtered(
            lambda o: o.validity_date
                      and fields.Date.context_today(o) > o.validity_date
        )
        if not expired:
            return
        raise UserError(_(
            "Il preventivo e' scaduto e non puo' essere confermato.\n\n%s\n\n"
            "Duplicare il preventivo per aggiornare prezzi e costi alla data "
            "odierna."
        ) % "\n".join(
            "- %s: scaduto il %s" % (
                o.display_name,
                o.validity_date.strftime('%d/%m/%Y'),
            ) for o in expired
        ))

    def copy(self, default=None):
        """Il preventivo duplicato prende la data odierna: prezzi e costi
        vengono aggiornati al listino e ai costi di oggi."""
        new_order = super(SaleOrder, self).copy(default)
        new_order.action_update_prices()
        return new_order

    def action_update_prices(self):
        """Aggiorna prezzi e costi del preventivo con quelli validi alla
        data del preventivo:
        - righe ordine: prezzo dal listino dell'ordine (piu' il costo degli
          attributi) e costo dal prodotto;
        - righe del modulo d'ordine: prezzo unitario dal costo del prodotto
          (prodotto principale: costo della riga ordine) e prezzo extra dal
          listino; righe in sottrazione: costo del prodotto."""
        not_quotation = self.filtered(lambda o: o.state not in ('draft', 'sent'))
        if not_quotation:
            raise UserError(_(
                "L'aggiornamento prezzi e' possibile solo sui preventivi.\n\n%s"
            ) % "\n".join("- %s" % o.display_name for o in not_quotation))

        for order in self:
            for line in order.order_line.filtered(
                lambda l: l.product_id and not l.display_type
            ):
                # Prezzo dal listino alla data del preventivo (date_order).
                line.product_uom_change()
                line.product_attribute_cost_total()
                line.purchase_price = line._compute_margin(
                    order, line.product_id, line.product_uom)

            for line in order.x_load_line_ids.filtered(
                lambda l: l.product_id and not l.display_type
            ):
                if line._is_modulo_main_line():
                    so_line = order.order_line.filtered(
                        lambda l: l.product_id == line.product_id)[:1]
                    vals = {'price_unit': so_line.purchase_price if so_line
                            else line.product_id.standard_price}
                else:
                    vals = {
                        'price_unit': line.product_id.standard_price or 0.0,
                        'price_extra': order._get_pricelist_extra(
                            line.product_id, line.product_uom_qty),
                    }
                line.write(vals)

            deductions = order.with_context(active_test=False).x_load_line_deduction_ids
            for deduction in deductions.filtered(lambda d: d.product_id):
                deduction.price_unit = deduction.product_id.standard_price or 0.0

            order.message_post(body=_(
                "Prezzi e costi aggiornati alla data del preventivo (%s).")
                % fields.Datetime.context_timestamp(
                    order, order.date_order).strftime('%d/%m/%Y'))
        return True

    def _check_data_contratto(self):
        """
        Alla conferma dell'ordine la Data contratto deve essere valorizzata:
        il campo diventa readonly appena l'ordine esce dagli stati
        bozza/inviato, quindi se la conferma passasse senza data non sarebbe
        piu' possibile inserirla.
        """
        missing = self.filtered(lambda o: not o.data_contratto)

        if not missing:
            return

        raise UserError(_(
            "Inserire la Data contratto prima di confermare l'ordine.\n\n"
            "Ordini senza Data contratto:\n%s"
        ) % "\n".join("- %s" % order.display_name for order in missing))

    def _check_etichetta_si_on_editable_load_lines(self):
        """
        Alla conferma del modulo ogni riga editabile del Caricamento Prodotti
        deve avere il campo SI/NO valorizzato: il venditore deve aver deciso
        esplicitamente se la riga va installata (SI) oppure no (NO).
        """
        for order in self:
            missing = order.x_load_line_ids.filtered(
                lambda l: not l.display_type
                          and l.editable
                          and l.etichetta_si not in ('yes', 'no')
            )

            if not missing:
                continue

            product_names = "\n".join(
                "- %s" % (l.product_id.display_name or l.name or _("Riga senza prodotto"))
                for l in missing
            )

            raise UserError(_(
                "Tutte le righe editabili del Caricamento Prodotti devono avere "
                "il campo SI/NO valorizzato prima di confermare il modulo.\n\n"
                "Ordine: %s\n"
                "Righe da completare:\n%s"
            ) % (
                order.display_name,
                product_names,
            ))

    def _check_lavorazione_si_price_subtotal(self):
        """
        Alla conferma del modulo ogni riga di lavorazione con SI deve avere
        il Tot.riga maggiore di zero: una lavorazione da eseguire non puo'
        restare senza importo.
        """
        for order in self:
            rounding = order.currency_id.rounding or 0.01

            missing = order.x_load_line_ids.filtered(
                lambda l: not l.display_type
                          and l.x_lavorazione
                          and l.etichetta_si == 'yes'
                          and float_compare(
                              l.price_subtotal, 0.0, precision_rounding=rounding
                          ) <= 0
            )

            if not missing:
                continue

            product_names = "\n".join(
                "- %s (Tot.riga: %s)" % (
                    l.product_id.display_name or l.name or _("Riga senza prodotto"),
                    l.price_subtotal,
                )
                for l in missing
            )

            raise UserError(_(
                "Tutte le lavorazioni con SI devono avere il Tot.riga maggiore "
                "di zero prima di confermare il modulo.\n\n"
                "Ordine: %s\n"
                "Righe da completare:\n%s"
            ) % (
                order.display_name,
                product_names,
            ))

    # Campi su cui si puo' ordinare la stampa del Modulo Installazione
    # (wizard di stampa): sono le colonne presenti nel modulo.
    _MODULO_SORT_FIELDS = [
        ('description', 'Descrizione'),
        ('product_uom_qty', 'Quantità'),
        ('product_cassetti_slave', 'Config.'),
        ('product_uom_height', 'LARG'),
        ('product_uom_length', 'AL/PR'),
        ('note', 'Note'),
        ('supplier_id', 'Fornitore'),
    ]

    def _get_modulo_installazione_lines(self, sort_field=False, sort_desc=False):
        """
        Righe da stampare sul Modulo Installazione: le righe di caricamento
        con SI e quantita' valorizzata (delle Righe in bianco, tipo vetrina
        'blank', si stampa solo il nome del prodotto), piu' le righe Sezione
        che le contengono. Le sezioni senza righe da stampare vengono omesse.

        Con sort_field (uno dei _MODULO_SORT_FIELDS) le righe vengono
        ordinate su quel campo e le Sezioni non si stampano: l'ordinamento
        mescola le righe di sezioni diverse.
        """
        self.ensure_one()

        lines = self.x_load_line_ids.sorted(key=lambda l: (l.sequence, l.id))

        if sort_field in dict(self._MODULO_SORT_FIELDS):
            to_print = lines.filtered(
                lambda l: not l.display_type
                          and l.etichetta_si == 'yes'
                          and l.product_uom_qty
            )

            def _key(line):
                if sort_field == 'description':
                    value = (
                        line.product_id.with_context(display_default_code=False).display_name
                        if line.product_id else line.name
                    )
                elif sort_field == 'supplier_id':
                    value = line._get_supplier_note_code()
                else:
                    value = line[sort_field]
                if isinstance(value, str) or sort_field in ('product_cassetti_slave', 'note', 'supplier_id'):
                    value = (value or '').lower()
                else:
                    value = value or 0.0
                return value

            # sorted e' stabile: a parita' di valore resta l'ordine del modulo.
            return to_print.sorted(key=_key, reverse=bool(sort_desc))

        line_ids = []
        pending_section_id = False

        for line in lines:
            if line.display_type == 'line_section':
                pending_section_id = line.id
                continue

            if line.etichetta_si != 'yes' or not line.product_uom_qty:
                continue

            if pending_section_id:
                line_ids.append(pending_section_id)
                pending_section_id = False

            line_ids.append(line.id)

        return self.env['sale.order.x_load_line'].browse(line_ids)

    def _group_modulo_lines_by_supplier(self, lines):
        """Stampa con il fornitore: righe raggruppate per fornitore (codice tra
        ## ## delle note, in ordine alfabetico), Righe in bianco comprese.
        In testa gli articoli distributore (prodotto principale), poi i
        gruppi dei fornitori; dentro ogni gruppo resta l'ordine ricevuto; le
        Sezioni non si stampano. In fondo le righe senza codice."""
        articles = lines.filtered(lambda l: not l.display_type)

        def _key(line):
            if line._is_modulo_main_line():
                return (-1, '')
            code = line._get_supplier_note_code()
            if not code:
                return (1, '')
            return (0, code.lower())

        # sorted e' stabile: a parita' di fornitore resta l'ordine ricevuto.
        return articles.sorted(key=_key)

    def _get_modulo_print_blocks(self, sort_field=False, sort_desc=False, show_supplier=False):
        """Blocchi di righe del PDF del Modulo Installazione.

        - stampa normale: un blocco per distributore, nell'ordine del modulo;
        - con Stampa Fornitore: un blocco per distributore e dentro il blocco
          il distributore in testa e le righe raggruppate per fornitore
          (con un ordinamento, dentro ogni fornitore vale quell'ordine);
        - con un ordinamento senza fornitore: un solo blocco ordinato."""
        self.ensure_one()
        if sort_field and not show_supplier:
            return [self._get_modulo_installazione_lines(sort_field, sort_desc)]

        blocks = self._split_modulo_lines_by_distributor(
            self._get_modulo_installazione_lines())
        if not show_supplier:
            return blocks

        position = {}
        if sort_field:
            ordered = self._get_modulo_installazione_lines(sort_field, sort_desc)
            position = {line_id: i for i, line_id in enumerate(ordered.ids)}

        result = []
        for block in blocks:
            if position:
                block = block.sorted(key=lambda l: position.get(l.id, -1))
            result.append(self._group_modulo_lines_by_supplier(block))
        return result

    def _get_modulo_distributor_lines(self, lines):
        """Righe dei distributori (prodotto principale) tra quelle date."""
        return lines.filtered(lambda l: l._is_modulo_main_line())

    def _split_modulo_lines_by_distributor(self, lines):
        """Righe del Modulo Installazione divise per distributore: un nuovo
        blocco comincia a ogni prodotto principale (testata del modulo).
        Nel PDF ogni blocco resta intero sulla stessa pagina."""
        blocks = []
        current = lines.browse()
        for line in lines:
            if current and line._is_modulo_main_line():
                blocks.append(current)
                current = lines.browse()
            current |= line
        if current:
            blocks.append(current)
        return blocks or [lines]

    def _get_modulo_supplier_headers(self, lines):
        """Fornitore da stampare sopra gli articoli del Modulo Installazione:
        {id riga: codice} per la prima riga di ogni gruppo di righe
        consecutive con lo stesso fornitore (testo tra ## ## delle note). Una
        Sezione fa ricominciare il gruppo; le righe senza codice non hanno
        intestazione. Le Righe in bianco contano come le altre; gli articoli
        distributore non hanno intestazione."""
        headers = {}
        previous = None

        for line in lines:
            if line.display_type or line._is_modulo_main_line():
                previous = None
                continue

            code = line._get_supplier_note_code()
            if code != previous and code:
                headers[line.id] = code
            previous = code

        return headers

    def _generate_installation_module_pdf(self):
        self.ensure_one()

        report = self.env.ref(
            'lasercom_2_13.action_report_saleorder_laser_modulo'
        )


        pdf_content, content_type = report.render_qweb_pdf([self.id])

        filename = 'Modulo Installazione - %s.pdf' % self.name

        # Cerca un eventuale allegato già esistente
        attachment = self.env['ir.attachment'].search([
            ('res_model', '=', 'sale.order'),
            ('res_id', '=', self.id),
            ('name', '=', filename),
        ], limit=1)

        vals = {
            'name': filename,
            'type': 'binary',
            'datas': base64.b64encode(pdf_content),
            'mimetype': 'application/pdf',
            'res_model': 'sale.order',
            'res_id': self.id,
        }

        if attachment:
            attachment.write(vals)
        else:
            self.env['ir.attachment'].create(vals)

        return True

class SaleOrderXLoadLine(models.Model):
    _name = "sale.order.x_load_line"
    _description = "Righe Caricamento su Ordine di Vendita"
    _order = "sequence,id asc"

    # Campi che, modificati dall'utente, fanno ricontrollare SI con Qta > 0.
    _SI_QTY_FIELDS = {
        'etichetta_si', 'product_uom_qty', 'product_uom_height',
        'product_uom_length', 'product_id', 'display_type',
    }

    @api.depends('product_uom_qty', 'price_unit', 'price_extra')
    def _compute_amount(self):
        """
        Compute the amounts of the SO line.
        """
        for line in self:
                line.price_subtotal = (
                        (line.price_unit or 0.0) * (line.product_uom_qty or 0.0)
                        + (line.price_extra or 0.0)
                )

    @api.depends('product_id', 'order_id.state', 'qty_invoiced', 'qty_delivered')
    def _compute_product_updatable(self):
        for line in self:
            if line.state in ['done', 'cancel'] or (line.state == 'sale' and (line.qty_invoiced > 0 or line.qty_delivered > 0)):
                line.product_updatable = False
            else:
                line.product_updatable = True

    def _is_modulo_main_line(self):
        """Riga del prodotto principale del contratto (testata del modulo):
        come in action_apply_product_load, il suo prodotto ha prodotti
        opzionali e un modulo di caricamento."""
        self.ensure_one()
        template = self.product_id.product_tmpl_id
        return bool(
            not self.display_type
            and template
            and template.x_load_id
            and getattr(template, 'optional_product_ids', False)
        )

    def _get_supplier_note_code(self):
        """Testo da stampare nella colonna Fornitore del Modulo
        Installazione: il contenuto tra "##" e "##" nelle Note interne del
        fornitore (piu' blocchi separati da spazio), non il suo nome."""
        self.ensure_one()
        comment = self.supplier_id.sudo().comment or ''
        return ' '.join(
            part.strip() for part in re.findall(r'##(.*?)##', comment, re.S)
            if part.strip()
        )

    x_load_id = fields.Many2one("x.product.load", required=False, ondelete="cascade")
    sequence = fields.Integer(string="Sequenza", default=10, index=True)
    order_id = fields.Many2one("sale.order", required=True, ondelete="cascade")
    currency_id = fields.Many2one(
        'res.currency',
        related='order_id.currency_id',
        store=True,
        readonly=True
    )
    product_id = fields.Many2one("product.product", string="Prodotto", required=False)
    product_uom_height = fields.Float(string="LARG", default=0.0)
    product_uom_length = fields.Float(string="AL/PR", default=0.0)
    product_uom_width = fields.Float(string="Prof", default=0.0)
    product_uom_qty = fields.Float(string="Qta", default=1.0)
    price_unit = fields.Float(string="P.Unitario", digits=(16, 5))
    price_extra = fields.Float(string="P.Extra", digits=(16, 5))
    note = fields.Char(string="Nota")
    supplier_id = fields.Many2one("res.partner", string="For", required=False)
    default_code = fields.Char(related="product_id.default_code", string="Codice", readonly=True, store=False)
    uom_id = fields.Many2one(related="product_id.uom_id", string="U.M.", readonly=True, store=False)
    price_subtotal = fields.Monetary(compute='_compute_amount', string='Tot.riga', readonly=True, store=True)
    product_cassetti_slave = fields.Char(string="Config.")
    sale_line_id = fields.Many2one(
        "sale.order.line",
        compute="_compute_sale_line_id",
        store=False,
        string="Riga Ordine (mappata)",
    )
    editable = fields.Boolean(string="Edit", default=True)
    tipo_vetrina = fields.Selection(
        [
            ('blank', 'Riga in bianco'),
            ('inside', 'Interna'),
            ('outside', 'Esterna'),

        ],
        string='T.vetr.',
    )
    x_lavorazione = fields.Boolean(
        string="Lav",
        related="product_id.categ_id.x_lavorazione",
        store=True,
        readonly=True,
    )
    tag_true = fields.Boolean(string="Etc", default=False,help="Etichetta obbligatoria")
    tag_ids = fields.Many2many('x.product.load.tag', 'sale_order_x_load_line_rel', 'product_line_id', 'tag_id', string='Tags', help="Etichette")


    x_tag_visible = fields.Boolean(
        string='Visibile filtro tag',
        compute='_compute_x_tag_visible',
        store=False
    )
    etichetta_si = fields.Selection(
        [
            ('yes', 'SI'),
            ('no', 'NO'),

        ],
        string='SI/NO',default=''
    )
    attachment_product = fields.Binary("Allegato", Copy=False)
    # Nome del file: serve al widget binary per scaricare l'allegato con
    # nome ed estensione corretti.
    attachment_product_name = fields.Char("Nome allegato", copy=False)
    # Stesso file mostrato come miniatura in una colonna separata: un campo
    # a parte permette di attivare/nascondere le due colonne indipendentemente.
    attachment_product_preview = fields.Binary(
        related="attachment_product", string="Anteprima", readonly=True
    )
    x_locked_by_tag = fields.Boolean(
        string='Bloccata da etichetta',
        compute='_compute_x_locked_by_tag',
        store=False
    )

    @api.depends('tag_ids', 'order_id.x_filter_tag_id')
    def _compute_x_tag_visible(self):
        for line in self:
            if not line.order_id.x_filter_tag_id:
                line.x_tag_visible = True
            else:
                line.x_tag_visible = line.order_id.x_filter_tag_id in line.tag_ids


    @api.constrains('tag_true', 'tag_ids')
    def _check_tag_ids_required(self):
        for rec in self:
            if rec.tag_true and not rec.tag_ids:
                raise ValidationError(_("Il campo Tags è obbligatorio quando Edit è attivo."))

    @api.onchange('uom_id', 'product_uom_height', 'product_uom_length','x_lavorazione')
    def product_uom_change(self):
        if not self.uom_id or not self.product_id:
            self.product_uom_qty = 0.0
            return

        if self.x_lavorazione:
            self.product_uom_qty=self.product_uom_height*self.product_uom_length

        # Il prezzo si tocca solo se la riga non ne ha ancora uno: altrimenti
        # ogni modifica di Altezza/Lunghezza lo riportava a standard_price,
        # azzerando il prezzo che arriva dal modulo di caricamento (o messo a
        # mano) e con esso il Tot.riga. Stessa regola di _onchange_product_id.
        if not self.price_unit:
            self.price_unit=self.product_id.standard_price
    @api.onchange("product_id")
    def _onchange_product_id(self):
            for line in self:
                if not line.product_id:
                    # reset “soft”
                    line.supplier_id = False
                    if not line.product_uom_qty:
                        line.product_uom_qty = 1.0
                    return

                # qty default
                if not line.product_uom_qty:
                    line.product_uom_qty = 1.0

                # fornitore suggerito (primo vendor)
                # (Odoo 13: seller_ids è su product.template, ma su product.product esiste via related)
                seller = False
                # prova su product_id.seller_ids (di solito ok) altrimenti su template
                sellers = getattr(line.product_id, "seller_ids", False) or line.product_id.product_tmpl_id.seller_ids
                if sellers:
                    # prendi il primo vendor “utile” (puoi migliorare filtrando per company, qty, ecc.)
                    seller = sellers[0]
                line.supplier_id = seller.name if seller else False

                # prezzo: se l'utente lo ha già messo, non lo sovrascrivo
                if not line.price_unit:
                    order = line.order_id
                    qty = line.product_uom_qty or 1.0
                    product = line.product_id

                    # fallback: list_price
                    price = product.standard_price

                    # se ho un ordine con listino, provo a prendere il prezzo dal listino
                    if order and getattr(order, "pricelist_id", False):
                        pricelist = order.pricelist_id
                        partner = order.partner_id

                        # Tentativo 1: API moderna (get_product_price_rule)
                        if hasattr(pricelist, "get_product_price_rule"):
                            # ritorna (price, rule_id) o (rule_id, price) a seconda di implementazioni
                            res = pricelist.get_product_price_rule(product, qty, partner)
                            # gestisco entrambe le forme in modo safe
                            if isinstance(res, (list, tuple)) and len(res) >= 1:
                                # alcuni moduli: (price, rule_id)
                                if isinstance(res[0], (int, float)):
                                    price = res[0]
                                # altri: (rule_id, price)
                                elif len(res) > 1 and isinstance(res[1], (int, float)):
                                    price = res[1]

                        # Tentativo 2: API vecchia (price_get)
                        elif hasattr(pricelist, "price_get"):
                            # price_get ritorna dict {pricelist_id: price}
                            d = pricelist.price_get(product.id, qty, partner=partner.id if partner else False)
                            if isinstance(d, dict) and d.get(pricelist.id) is not None:
                                price = d[pricelist.id]

                    line.price_unit = product.standard_price

                # prezzo extra: se vuoi che si azzeri al cambio prodotto (opzionale)
                if line.price_extra is False:
                    line.price_extra = 0.0
            # line.note = line.note  # non tocco la nota

    @api.depends("order_id", "order_id.order_line.product_id", "product_id")
    def _compute_sale_line_id(self):
        for line in self:
            if not line.order_id or not line.product_id:
                line.sale_line_id = False
                continue
            so_line = line.order_id.order_line.filtered(lambda l: l.product_id == line.product_id)[:1]
            line.sale_line_id = so_line
            #if so_line:
            #    line.etichetta_si="yes"
    def write(self, vals):
        #only_toggle = set(vals.keys()) <= {"editable"}

        #if 'editable' in vals.keys() and vals['editable']==True:
        #    locked = self.filtered(lambda r: not r.editable)
        #    if locked:
        #        raise UserError(_("Riga bloccata: abilita 'Edit' sulla singola riga per modificarla."))

        return super().write(vals)
    def unlink(self):
        #locked = self.filtered(lambda r: not r.editable)
        #if locked:
        #    raise UserError(_("Riga bloccata: abilita 'Edit' sulla singola riga per eliminarla."))
        self._check_order_not_locked()
        orders = self.mapped("order_id")
        res = super().unlink()
        orders._sync_deduction_with_load_lines()
        return res

    def _check_order_not_locked(self):
        """Nessuna modifica alle righe di caricamento con modulo gia' confermato
        per chi non e' Sales Manager o Admin LAV."""
        self.mapped("order_id")._check_x_load_not_locked()




    display_type = fields.Selection([
        ('line_section', "Sezione"),

    ], default=False)
    name = fields.Char(string='S.')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            # Fallback: se x_load_id non arriva ma c'è il prodotto,
            # lo recupero dal template prodotto.
            if not vals.get("x_load_id") and vals.get("product_id"):
                product = self.env["product.product"].browse(vals["product_id"])
                if product and product.product_tmpl_id.x_load_id:
                    vals["x_load_id"] = product.product_tmpl_id.x_load_id.id

            if vals.get("display_type") == "line_section":
                vals.update({
                    "product_id": False,
                    "product_uom_qty": 0.0,
                    "price_unit": 0.0,
                    "price_extra": 0.0,
                    "supplier_id": False,
                    "editable": False,
                })
            else:
                self._apply_lavorazione_qty_on_vals(vals)

        self._set_sequence_at_end_on_vals(vals_list)

        order_ids = [vals["order_id"] for vals in vals_list if vals.get("order_id")]
        if order_ids:
            self.env["sale.order"].browse(set(order_ids))._check_x_load_not_locked()

        lines = super().create(vals_list)
        _touch_si_qty_lines(lines)
        lines._check_unique_si_per_tag_group_by_user()
        lines.mapped("order_id")._sync_deduction_with_load_lines()
        return lines

    def _check_unique_si_per_tag_group_by_user(self):
        """Scritture dell'utente fuori dal salvataggio dell'ordine (RPC,
        import): se nel gruppo etichetta c'e' gia' un SI si blocca. Il
        salvataggio dall'ordine lo controlla SaleOrder.write a fine scrittura;
        le scritture interne in sudo (Applica Caricamento) mettono invece a
        NO le altre righe del gruppo."""
        if self.env.su or self.env.context.get('x_defer_si_tag_check'):
            return
        self.mapped('order_id')._check_unique_si_per_tag_group_on_order()

    @api.model
    def _apply_lavorazione_qty_on_vals(self, vals):
        """Quantita' delle lavorazioni = Altezza * Lunghezza, calcolata qui in
        creazione.

        L'onchange product_uom_change fa lo stesso calcolo in interfaccia, ma
        per chi non e' manager il campo Quantita' e' readonly (vista
        Caricamento Prodotti) e il client non invia i campi readonly al
        salvataggio: la riga finiva salvata con il default 1 al posto del
        valore calcolato. Se la quantita' arriva esplicitamente nei vals la
        rispetto, cosi' il manager puo' ancora forzarla a mano."""
        if "product_uom_qty" in vals:
            return

        if not vals.get("product_id"):
            return

        product = self.env["product.product"].browse(vals["product_id"])
        if not product.categ_id.x_lavorazione:
            return

        qty = (vals.get("product_uom_height") or 0.0) * (vals.get("product_uom_length") or 0.0)
        if qty:
            vals["product_uom_qty"] = qty

    def _sync_lavorazione_qty_after_write(self, vals):
        """Riallinea Quantita' = Altezza * Lunghezza sulle righe di lavorazione
        quando vengono modificate le dimensioni.

        Stesso motivo di _apply_lavorazione_qty_on_vals: la Quantita' e'
        readonly per chi non e' manager e non arriva dal client. Se la
        quantita' e' nei vals non tocco niente, cosi' resta forzabile a mano.
        La write annidata contiene solo product_uom_qty, quindi esce subito da
        questo metodo e non ricorre."""
        if "product_uom_qty" in vals:
            return

        if "product_uom_height" not in vals and "product_uom_length" not in vals:
            return

        for line in self:
            if line.display_type or not line.x_lavorazione:
                continue

            qty = (line.product_uom_height or 0.0) * (line.product_uom_length or 0.0)

            if qty and float_compare(qty, line.product_uom_qty, precision_rounding=0.01) != 0:
                line.write({"product_uom_qty": qty})

    @api.model
    def _set_sequence_at_end_on_vals(self, vals_list):
        """La sequenza delle righe la decide Applica Caricamento (in sudo).
        Le righe aggiunte a mano vanno sempre in fondo all'ordine, qualunque
        sequenza arrivi dal client."""
        if self.env.su:
            return

        next_sequence = {}

        for vals in vals_list:
            order_id = vals.get("order_id")
            if not order_id:
                continue

            if order_id not in next_sequence:
                existing = self.sudo().search(
                    [("order_id", "=", order_id)], order="sequence desc", limit=1
                )
                next_sequence[order_id] = (existing.sequence or 0) + 10

            vals["sequence"] = next_sequence[order_id]
            next_sequence[order_id] += 10

    def _check_sequence_not_changed(self, vals):
        """La sequenza delle righe di caricamento non e' modificabile: resta
        quella generata da Applica Caricamento."""
        if "sequence" not in vals or self.env.su:
            return

        if any(line.sequence != vals["sequence"] for line in self):
            raise UserError(_(
                "La sequenza delle righe di caricamento non e' modificabile."
            ))

    def _check_product_not_changed_by_salesman(self, vals):
        """Il prodotto delle righe di caricamento lo decide Applica
        Caricamento (in sudo): chi non e' Sales Manager o Admin LAV non puo'
        cambiarlo."""
        if "product_id" not in vals or self.env.su:
            return

        if (self.env.user.has_group('sales_team.group_sale_manager')
                or self.env.user.has_group('lasercom_2_13.group_admin_lav')):
            return

        new_product_id = vals["product_id"] or False
        if any(line.product_id.id != new_product_id for line in self):
            raise UserError(_(
                "Il prodotto delle righe di caricamento non e' modificabile."
            ))

    def write(self, vals):
        self._check_order_not_locked()
        self._check_product_not_changed_by_salesman(vals)
        self._check_sequence_not_changed(vals)

        if vals.get("display_type") == "line_section":
            vals.update({
                "product_id": False,
                "product_uom_qty": 0.0,
                "price_unit": 0.0,
                "price_extra": 0.0,
                "supplier_id": False,
                "editable": False,
            })
        else:
            protected_fields = {
                'tag_ids',
                'etichetta_si',
                'product_id',
                'product_uom_qty',
                'price_unit',
                'discount',
                'price_extra'
            }

        res = super(SaleOrderXLoadLine, self).write(vals)

        self._sync_lavorazione_qty_after_write(vals)

        if self._SI_QTY_FIELDS & set(vals):
            _touch_si_qty_lines(self)

        if {'etichetta_si', 'product_id', 'display_type'} & set(vals):
            self.mapped("order_id")._sync_deduction_with_load_lines()

        if self.env.context.get("skip_force_same_tag_no"):
            return res

        if vals.get("etichetta_si") != "yes":
            return res

        # Per l'utente niente NO automatico: se nel gruppo c'e' gia' un SI
        # il salvataggio si blocca con un errore.
        if not self.env.su:
            self._check_unique_si_per_tag_group_by_user()
            return res

        selected_lines = self.filtered(
            lambda l: l.etichetta_si == "yes"
                      and l.order_id
                      and not l.display_type
                      and l.tag_ids
        )

        if not selected_lines:
            return res

        for order in selected_lines.mapped("order_id"):
            order_selected_lines = selected_lines.filtered(lambda l: l.order_id == order)

            selected_line_ids = set(order_selected_lines.ids)

            selected_tag_ids = set()
            for selected_line in order_selected_lines:
                selected_tag_ids.update(selected_line.tag_ids.ids)

            if not selected_tag_ids:
                continue

            lines_to_set_no = order.x_load_line_ids.filtered(
                lambda other:
                other.id not in selected_line_ids
                and not other.display_type
                and other.tag_ids
                and bool(set(other.tag_ids.ids) & selected_tag_ids)
            )

            if lines_to_set_no:
                lines_to_set_no.with_context(
                    skip_force_same_tag_no=True,
                    skip_unique_si_tag_check=True,
                ).write({
                    "etichetta_si": "no"
                })

        return res



    def _x_si_qty_not_positive(self):
        return self.filtered(
            lambda l: not l.display_type
                      and l.etichetta_si == 'yes'
                      and float_compare(l.product_uom_qty, 0.0, precision_digits=4) <= 0
        )

    def _check_si_qty_positive(self):
        _check_si_qty_positive(self)

    def _tag_signature(self):
        self.ensure_one()
        return tuple(sorted(self.tag_ids.ids))



    @api.depends(
        'etichetta_si',
        'tag_ids',
        'display_type',
        'order_id.x_load_line_ids.etichetta_si',
        'order_id.x_load_line_ids.tag_ids',
        'order_id.x_load_line_ids.display_type',
    )
    def _compute_x_locked_by_tag(self):
        for rec in self:
            rec.x_locked_by_tag = False

            if rec.display_type or not rec.order_id or not rec.tag_ids:
                continue

            gruppo = rec.order_id.x_load_line_ids.filtered(
                lambda l: l.id != rec.id
                and not l.display_type
                and l.tag_ids
                and bool(l.tag_ids & rec.tag_ids)
            )

            has_si = any(l.etichetta_si == 'yes' for l in gruppo)

            rec.x_locked_by_tag = (
                rec.etichetta_si != 'yes'
                and has_si
            )

    @api.constrains('etichetta_si', 'tag_ids', 'order_id', 'display_type')
    def _check_unique_si_per_tag_group(self):

        return True
        if not self.env.context.get('check_unique_si_tag_group'):
            return

        for rec in self:
            if rec.display_type or not rec.order_id or not rec.tag_ids:
                continue

            if rec.etichetta_si != 'yes':
                continue

            righe_conflitto = rec.order_id.x_load_line_ids.filtered(
                lambda l: l.id != rec.id
                and not l.display_type
                and l.etichetta_si == 'yes'
                and l.tag_ids
                and bool(l.tag_ids & rec.tag_ids)
            )

            if righe_conflitto:
                raise ValidationError(
                    _("Può esistere una sola riga SI per gruppo con la stessa etichetta.")  )


class SaleOrderXLoadLineDeduction(models.Model):
    _name = "sale.order.x_load_line_deduction"
    _description = "Righe Sottrazione Caricamento su Ordine di Vendita"
    _order = "sequence,id asc"

    order_id = fields.Many2one("sale.order", required=True, ondelete="cascade")
    active = fields.Boolean(default=True)
    # Lo stesso prodotto e' a SI nel Caricamento Prodotti: la riga e' forzata
    # a SI ed e' visibile (le righe archiviate vengono dalla vecchia regola).
    x_hidden_by_load = fields.Boolean(
        string="Nascosta dal caricamento", readonly=True, copy=False,
    )
    deduction_template_id = fields.Many2one(
        "x.product.load.deduction",
        string="Da template",
        ondelete="set null",
        readonly=True,
        help="Valorizzato quando la riga e' stata generata da Applica "
             "Caricamento a partire dal template Prodotti in Sottrazione.",
    )
    sequence = fields.Integer(string="Sequenza", default=10, index=True)
    product_id = fields.Many2one("product.product", string="Prodotto", required=False)
    default_code = fields.Char(related="product_id.default_code", string="Codice", readonly=True, store=False)
    name = fields.Char(string="Descrizione")
    product_uom_qty = fields.Float(string="Qta", default=1.0)
    price_unit = fields.Float(string="P.Unitario", digits='Product Price')
    currency_id = fields.Many2one(
        'res.currency',
        related='order_id.currency_id',
        store=True,
        readonly=True,
    )
    price_subtotal = fields.Monetary(compute='_compute_amount', string='Costo', store=True)
    # Vuoto di default: il venditore sceglie esplicitamente SI o NO.
    etichetta_si = fields.Selection(
        [
            ('yes', 'SI'),
            ('no', 'NO'),
        ],
        string='SI/NO',
        help="Solo le righe impostate a SI vengono sottratte dal Totale "
             "costi installazione.",
    )

    @api.depends('product_uom_qty', 'price_unit')
    def _compute_amount(self):
        for line in self:
            line.price_subtotal = (line.price_unit or 0.0) * (line.product_uom_qty or 0.0)

    # Unici campi che il venditore puo' modificare sui prodotti in sottrazione.
    _SALESMAN_WRITABLE_FIELDS = {'product_uom_qty', 'etichetta_si'}

    def write(self, vals):
        """Il venditore puo' modificare solo Qta e SI/NO. Creazione ed
        eliminazione sono gia' negate dai permessi d'accesso."""
        is_manager = (
            self.env.su
            or self.env.user.has_group('sales_team.group_sale_manager')
            or self.env.user.has_group('lasercom_2_13.group_admin_lav')
        )

        if not is_manager and set(vals) - self._SALESMAN_WRITABLE_FIELDS:
            raise UserError(_(
                "Sui prodotti in sottrazione si puo' modificare solo la Qta."
            ))

        res = super(SaleOrderXLoadLineDeduction, self).write(vals)

        if {'etichetta_si', 'product_uom_qty'} & set(vals):
            _touch_si_qty_lines(self)

        return res

    @api.model_create_multi
    def create(self, vals_list):
        lines = super(SaleOrderXLoadLineDeduction, self).create(vals_list)
        _touch_si_qty_lines(lines)
        return lines

    def _x_si_qty_not_positive(self):
        """Solo le righe visibili: quelle archiviate dal caricamento non
        contano."""
        return self.filtered(
            lambda l: l.active
                      and l.etichetta_si == 'yes'
                      and float_compare(l.product_uom_qty, 0.0, precision_digits=4) <= 0
        )

    def _check_si_qty_positive(self):
        _check_si_qty_positive(self)

    @api.onchange('product_id')
    def _onchange_product_id(self):
        for line in self:
            if not line.product_id:
                continue
            if not line.name:
                line.name = line.product_id.display_name
            if not line.price_unit:
                line.price_unit = line.product_id.standard_price


class ProductLoadDeduction(models.Model):
    """Template dei prodotti in sottrazione: elenco dei prodotti che possono
    essere sottratti dal Caricamento Prodotti sull'ordine."""
    _name = "x.product.load.deduction"
    _description = "Template Prodotti in Sottrazione"
    _order = "sequence,id asc"

    sequence = fields.Integer(string="Sequenza", default=10, index=True)
    active = fields.Boolean(default=True)
    product_id = fields.Many2one("product.product", string="Prodotto", required=True)
    default_code = fields.Char(related="product_id.default_code", string="Codice", readonly=True, store=False)
    name = fields.Char(string="Descrizione")
    product_uom_qty = fields.Float(string="Qta", default=1.0)
    price_unit = fields.Float(string="Costo", digits='Product Price')
    note = fields.Char(string="Nota")

    @api.onchange('product_id')
    def _onchange_product_id(self):
        for line in self:
            if not line.product_id:
                continue
            if not line.name:
                line.name = line.product_id.display_name
            if not line.price_unit:
                line.price_unit = line.product_id.standard_price

