from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

import hashlib
import json
import logging

_logger = logging.getLogger(__name__)


class PosConfig(models.Model):
    _inherit = "pos.config"

    offline_sync_enabled = fields.Boolean(
        string="Enable Offline Sync",
        default=True,
        help="Enables smart offline sync APIs for this POS configuration.",
    )
    offline_sync_conflict_strategy = fields.Selection(
        [
            ("last_write_wins", "Last Write Wins"),
            ("quantity_guard", "Quantity Guard"),
        ],
        string="Conflict Strategy",
        default="quantity_guard",
        required=True,
    )
    offline_sync_auto_recovery = fields.Boolean(
        string="Auto Recovery",
        default=True,
        help="Automatically retries failed sync jobs in background.",
    )
    offline_sync_max_retry_count = fields.Integer(
        string="Max Retry Count",
        default=5,
    )


class PosOfflineSyncSession(models.Model):
    _name = "pos.offline.sync.session"
    _description = "POS Offline Sync Session"
    _order = "write_date desc, id desc"

    name = fields.Char(required=True, default=lambda self: _("New Sync Session"))
    config_id = fields.Many2one("pos.config", required=True, ondelete="cascade")
    user_id = fields.Many2one("res.users", required=True, default=lambda self: self.env.user)
    device_uid = fields.Char(required=True, index=True)
    state = fields.Selection(
        [
            ("draft", "Draft"),
            ("running", "Running"),
            ("done", "Done"),
            ("failed", "Failed"),
            ("recovering", "Recovering"),
        ],
        default="draft",
        required=True,
    )
    last_client_sequence = fields.Integer(default=0)
    last_server_sequence = fields.Integer(default=0)
    pending_payload = fields.Text()
    last_error = fields.Text()
    retry_count = fields.Integer(default=0)
    max_retry_count = fields.Integer(default=5)
    line_ids = fields.One2many("pos.offline.sync.log", "session_id", string="Sync Logs")
    buffer_ids = fields.One2many("pos.offline.order.buffer", "session_id", string="Order Buffer")

    _sql_constraints = [
        (
            "device_uid_config_unique",
            "unique(device_uid, config_id)",
            "Device UID must be unique per POS config.",
        )
    ]

    @api.model
    def create_or_resume_session(self, config_id, device_uid, user_id=False):
        user_id = user_id or self.env.user.id
        session = self.search(
            [
                ("config_id", "=", config_id),
                ("device_uid", "=", device_uid),
                ("state", "in", ["draft", "running", "recovering", "failed"]),
            ],
            limit=1,
        )
        if session:
            session.write({"state": "running", "user_id": user_id})
            return session

        config = self.env["pos.config"].browse(config_id)
        if not config.exists() or not config.offline_sync_enabled:
            raise ValidationError(_("Offline sync is disabled for this POS configuration."))

        return self.create(
            {
                "config_id": config_id,
                "device_uid": device_uid,
                "user_id": user_id,
                "state": "running",
                "max_retry_count": config.offline_sync_max_retry_count,
                "name": f"Sync/{config.display_name}/{device_uid}",
            }
        )

    def mark_done(self):
        self.write({"state": "done", "last_error": False, "retry_count": 0})

    def mark_failed(self, error_message):
        self.write(
            {
                "state": "failed",
                "last_error": error_message,
                "retry_count": self.retry_count + 1,
            }
        )

    @api.model
    def cron_auto_recover(self):
        sessions = self.search(
            [
                ("state", "in", ["failed", "recovering"]),
                ("retry_count", "<", 100),
                ("config_id.offline_sync_auto_recovery", "=", True),
            ],
            limit=100,
        )
        engine = self.env["pos.offline.sync.engine"]
        for session in sessions:
            try:
                if session.retry_count >= session.max_retry_count:
                    continue

                session.write({"state": "recovering"})
                payload = json.loads(session.pending_payload or "{}")
                if not payload:
                    session.mark_done()
                    continue

                engine._apply_server_payload(session, payload)
                session.write(
                    {
                        "last_server_sequence": session.last_server_sequence + 1,
                        "pending_payload": False,
                    }
                )
                session.mark_done()
                self.env["pos.offline.sync.log"].create(
                    {
                        "session_id": session.id,
                        "event_type": "recovery",
                        "reference": f"session:{session.id}",
                        "details": _("Auto recovery completed."),
                        "status": "ok",
                    }
                )
            except Exception as exc:  # noqa: BLE001
                _logger.exception("Auto recovery failed for session %s", session.id)
                session.mark_failed(str(exc))


class PosOfflineSyncLog(models.Model):
    _name = "pos.offline.sync.log"
    _description = "POS Offline Sync Log"
    _order = "id desc"

    session_id = fields.Many2one("pos.offline.sync.session", required=True, ondelete="cascade")
    config_id = fields.Many2one(related="session_id.config_id", store=True)
    event_type = fields.Selection(
        [
            ("push", "Push"),
            ("pull", "Pull"),
            ("conflict", "Conflict"),
            ("recovery", "Recovery"),
            ("error", "Error"),
        ],
        required=True,
    )
    reference = fields.Char()
    details = fields.Text()
    status = fields.Selection(
        [("ok", "OK"), ("warning", "Warning"), ("failed", "Failed")],
        default="ok",
        required=True,
    )


class PosOfflineOrderBuffer(models.Model):
    _name = "pos.offline.order.buffer"
    _description = "POS Offline Order Buffer"
    _order = "id desc"

    session_id = fields.Many2one("pos.offline.sync.session", required=True, ondelete="cascade")
    config_id = fields.Many2one("pos.config", required=True, ondelete="cascade")
    order_uid = fields.Char(required=True, index=True)
    state = fields.Selection(
        [("pending", "Pending"), ("synced", "Synced"), ("failed", "Failed")],
        default="pending",
        required=True,
    )
    payload = fields.Text(required=True)
    payload_checksum = fields.Char(required=True, index=True)
    retry_count = fields.Integer(default=0)
    last_error = fields.Text()

    _sql_constraints = [
        (
            "order_uid_config_unique",
            "unique(order_uid, config_id)",
            "Order UID must be unique per POS config.",
        )
    ]

    def _get_open_pos_session(self):
        self.ensure_one()
        session = self.env["pos.session"].search(
            [
                ("config_id", "=", self.config_id.id),
                ("state", "in", ["opening_control", "opened"]),
            ],
            order="id desc",
            limit=1,
        )
        return session

    def _build_ui_order_payload(self):
        self.ensure_one()
        try:
            payload = json.loads(self.payload or "{}")
        except json.JSONDecodeError:
            payload = {}

        if payload.get("data"):
            return payload
        if payload.get("ui_order"):
            return {"id": self.order_uid, "data": payload.get("ui_order")}

        lines = payload.get("lines") or []
        amount_total = float(payload.get("amount_total", 0.0))
        amount_paid = float(payload.get("amount_paid", amount_total))
        amount_return = float(payload.get("amount_return", 0.0))
        partner_id = payload.get("partner_id")
        note = payload.get("note")

        return {
            "id": self.order_uid,
            "data": {
                "name": self.order_uid,
                "uid": self.order_uid,
                "pos_reference": self.order_uid,
                "sequence_number": int(payload.get("sequence_number", 1)),
                "creation_date": fields.Datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "amount_total": amount_total,
                "amount_paid": amount_paid,
                "amount_return": amount_return,
                "amount_tax": float(payload.get("amount_tax", 0.0)),
                "amount_tip": float(payload.get("amount_tip", 0.0)),
                "to_invoice": bool(payload.get("to_invoice", False)),
                "is_tipped": bool(payload.get("is_tipped", False)),
                "is_paid": bool(payload.get("is_paid", True)),
                "is_tax_included": bool(payload.get("is_tax_included", True)),
                "is_invoiced": bool(payload.get("is_invoiced", False)),
                "fiscal_position_id": payload.get("fiscal_position_id"),
                "pricelist_id": payload.get("pricelist_id"),
                "partner_id": partner_id,
                "user_id": self.session_id.user_id.id,
                "lines": lines,
                "statement_ids": payload.get("statement_ids", []),
                "note": note,
            },
        }

    def _create_real_pos_order(self):
        self.ensure_one()
        open_session = self._get_open_pos_session()
        if not open_session:
            raise ValidationError(
                _("No opened POS session found for config '%s'. Open POS session first.")
                % self.config_id.display_name
            )

        ui_order = self._build_ui_order_payload()
        payload = ui_order.get("data") if ui_order.get("data") else ui_order
        payload.setdefault("name", self.order_uid)
        payload.setdefault("uid", self.order_uid)
        payload.setdefault("uuid", payload.get("uid"))
        payload.pop("uid", None)
        payload.setdefault("pos_reference", self.order_uid)
        payload.setdefault("session_id", open_session.id)
        payload.setdefault("sequence_number", 1)
        payload.setdefault("date_order", fields.Datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        payload.pop("creation_date", None)
        if payload.get("statement_ids") and not payload.get("payment_ids"):
            payload["payment_ids"] = payload.get("statement_ids")
        payload.pop("statement_ids", None)
        # Odoo 19 pos.order sync API rejects several legacy UI-only keys.
        for legacy_key in (
            "amount_tip",
            "is_tipped",
            "is_paid",
            "is_tax_included",
            "is_invoiced",
            "to_invoice",
        ):
            payload.pop(legacy_key, None)

        pos_order_model = self.env["pos.order"].with_context(
            pos_session_id=open_session.id,
            device_identifier=self.session_id.device_uid or "offline-sync",
        )
        allowed_fields = set(self.env["pos.order"]._fields.keys())
        payload = {k: v for k, v in payload.items() if k in allowed_fields}
        if hasattr(pos_order_model, "sync_from_ui"):
            pos_order_model.sync_from_ui([payload])
        else:
            raise ValidationError(_("Unsupported Odoo POS API: 'sync_from_ui' not found."))

        order = self.env["pos.order"].search(
            [
                "|",
                ("pos_reference", "=", self.order_uid),
                ("uuid", "=", payload.get("uuid")),
                ("config_id", "=", self.config_id.id),
            ],
            order="id desc",
            limit=1,
        )
        if not order:
            raise ValidationError(_("POS order creation returned empty result for %s.") % self.order_uid)
        return order

    @api.model
    def cron_process_pending_buffer(self):
        pending = self.search([("state", "=", "pending")], limit=200)
        for line in pending:
            try:
                existing_order = self.env["pos.order"].search(
                    [
                        ("pos_reference", "=", line.order_uid),
                        ("config_id", "=", line.config_id.id),
                    ],
                    limit=1,
                )
                if existing_order:
                    line.write({"state": "synced", "last_error": False})
                    continue

                order = line._create_real_pos_order()
                line.write({"state": "synced", "last_error": False})
                line.session_id.write({"state": "done"})
                line.env["pos.offline.sync.log"].create(
                    {
                        "session_id": line.session_id.id,
                        "event_type": "recovery",
                        "reference": order.pos_reference or line.order_uid,
                        "details": _("Buffered order converted to real POS order (id=%s).") % order.id,
                        "status": "ok",
                    }
                )
            except Exception as exc:  # noqa: BLE001
                line.write(
                    {
                        "retry_count": line.retry_count + 1,
                        "last_error": str(exc),
                    }
                )
                line.session_id.write({"state": "recovering"})
                line.env["pos.offline.sync.log"].create(
                    {
                        "session_id": line.session_id.id,
                        "event_type": "error",
                        "reference": line.order_uid,
                        "details": _("Buffer processing failed: %s") % str(exc),
                        "status": "warning",
                    }
                )


class PosOfflineInventoryCache(models.Model):
    _name = "pos.offline.inventory.cache"
    _description = "POS Offline Inventory Cache"
    _rec_name = "product_id"
    _order = "product_id"

    config_id = fields.Many2one("pos.config", required=True, ondelete="cascade")
    product_id = fields.Many2one("product.product", required=True, ondelete="cascade")
    qty_available = fields.Float(required=True, digits="Product Unit of Measure")
    write_date_snapshot = fields.Datetime(required=True, default=fields.Datetime.now)

    _sql_constraints = [
        (
            "product_config_unique",
            "unique(config_id, product_id)",
            "Inventory cache must be unique per POS config and product.",
        )
    ]

    @api.model
    def refresh_cache(self, config_id):
        config = self.env["pos.config"].browse(config_id)
        if not config.exists():
            raise ValidationError(_("Invalid POS config."))

        products = self.env["product.product"].search([("available_in_pos", "=", True)])
        snapshot = fields.Datetime.now()
        for product in products:
            values = {
                "config_id": config.id,
                "product_id": product.id,
                "qty_available": product.qty_available,
                "write_date_snapshot": snapshot,
            }
            record = self.search(
                [("config_id", "=", config.id), ("product_id", "=", product.id)],
                limit=1,
            )
            if record:
                record.write(values)
            else:
                self.create(values)

    @api.model
    def cron_refresh_inventory_cache(self):
        for config in self.env["pos.config"].search([("offline_sync_enabled", "=", True)]):
            try:
                self.refresh_cache(config.id)
            except Exception as exc:  # noqa: BLE001
                _logger.exception("Inventory cache refresh failed for config %s", config.id)


class PosOfflineSyncDashboard(models.TransientModel):
    _name = "pos.offline.sync.dashboard"
    _description = "POS Offline Sync Dashboard"

    session_running_count = fields.Integer(compute="_compute_metrics")
    session_failed_count = fields.Integer(compute="_compute_metrics")
    pending_buffer_count = fields.Integer(compute="_compute_metrics")
    conflict_today_count = fields.Integer(compute="_compute_metrics")

    def _compute_metrics(self):
        today_start = fields.Datetime.to_string(fields.Datetime.now().replace(hour=0, minute=0, second=0, microsecond=0))
        Session = self.env["pos.offline.sync.session"]
        Buffer = self.env["pos.offline.order.buffer"]
        Log = self.env["pos.offline.sync.log"]
        for wizard in self:
            wizard.session_running_count = Session.search_count([("state", "=", "running")])
            wizard.session_failed_count = Session.search_count([("state", "=", "failed")])
            wizard.pending_buffer_count = Buffer.search_count([("state", "=", "pending")])
            wizard.conflict_today_count = Log.search_count(
                [("event_type", "=", "conflict"), ("create_date", ">=", today_start)]
            )

    def action_open_sessions(self):
        return {
            "type": "ir.actions.act_window",
            "name": _("Sync Sessions"),
            "res_model": "pos.offline.sync.session",
            "view_mode": "tree,form",
        }

    def action_open_logs(self):
        return {
            "type": "ir.actions.act_window",
            "name": _("Sync Logs"),
            "res_model": "pos.offline.sync.log",
            "view_mode": "tree,form",
        }


class PosOfflineSyncEngine(models.AbstractModel):
    _name = "pos.offline.sync.engine"
    _description = "POS Offline Sync Engine"

    @api.model
    def apply_sync(self, config_id, device_uid, client_sequence, payload):
        payload = payload or {}
        session = self.env["pos.offline.sync.session"].create_or_resume_session(config_id, device_uid)
        session.write(
            {
                "last_client_sequence": client_sequence,
                "pending_payload": json.dumps(payload),
            }
        )

        try:
            self._apply_server_payload(session, payload)
            session.write(
                {
                    "last_server_sequence": session.last_server_sequence + 1,
                    "pending_payload": False,
                }
            )
            session.mark_done()
            return {
                "status": "ok",
                "session_id": session.id,
                "server_sequence": session.last_server_sequence,
            }
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Sync apply failed for session %s", session.id)
            session.mark_failed(str(exc))
            self.env["pos.offline.sync.log"].create(
                {
                    "session_id": session.id,
                    "event_type": "error",
                    "reference": "apply_sync",
                    "details": str(exc),
                    "status": "failed",
                }
            )
            return {
                "status": "failed",
                "session_id": session.id,
                "error": str(exc),
            }

    @api.model
    def _apply_server_payload(self, session, payload):
        for order_payload in payload.get("orders", []):
            self._upsert_order(session, order_payload)

        for move_payload in payload.get("stock_moves", []):
            self._apply_stock_move(session, move_payload)

    @api.model
    def _resolve_conflict(self, session, model_name, record, incoming_vals, strategy="last_write_wins"):
        if strategy == "last_write_wins":
            return incoming_vals

        if strategy == "quantity_guard" and model_name == "product.product":
            incoming_qty = incoming_vals.get("qty_available", 0)
            current_qty = record.qty_available
            if incoming_qty < 0:
                self.env["pos.offline.sync.log"].create(
                    {
                        "session_id": session.id,
                        "event_type": "conflict",
                        "reference": f"{model_name},{record.id}",
                        "details": _("Negative qty prevented: incoming=%s, current=%s")
                        % (incoming_qty, current_qty),
                        "status": "warning",
                    }
                )
                return {}
        return incoming_vals

    @api.model
    def _upsert_order(self, session, order_payload):
        uid = order_payload.get("uid")
        if not uid:
            raise ValidationError(_("Order payload missing uid."))

        existing_order = self.env["pos.order"].search(
            [("pos_reference", "=", uid), ("config_id", "=", session.config_id.id)],
            limit=1,
        )
        if existing_order:
            return existing_order

        payload_text = json.dumps(order_payload, sort_keys=True)
        checksum = hashlib.sha1(payload_text.encode("utf-8")).hexdigest()

        buffer = self.env["pos.offline.order.buffer"].search(
            [("order_uid", "=", uid), ("config_id", "=", session.config_id.id)],
            limit=1,
        )
        vals = {
            "session_id": session.id,
            "config_id": session.config_id.id,
            "order_uid": uid,
            "payload": payload_text,
            "payload_checksum": checksum,
            "state": "pending",
        }
        if buffer:
            buffer.write(vals)
        else:
            buffer = self.env["pos.offline.order.buffer"].create(vals)

        self.env["pos.offline.sync.log"].create(
            {
                "session_id": session.id,
                "event_type": "push",
                "reference": uid,
                "details": _("Order staged in buffer (id=%s).") % buffer.id,
                "status": "ok",
            }
        )
        return buffer

    @api.model
    def _apply_stock_move(self, session, move_payload):
        product_id = move_payload.get("product_id")
        qty_delta = move_payload.get("qty_delta", 0)

        if not product_id:
            raise ValidationError(_("Stock move payload missing product_id."))

        product = self.env["product.product"].browse(product_id)
        if not product.exists():
            raise ValidationError(_("Product not found for stock sync."))

        incoming_qty = product.qty_available + qty_delta
        resolved = self._resolve_conflict(
            session,
            "product.product",
            product,
            {"qty_available": incoming_qty},
            strategy=session.config_id.offline_sync_conflict_strategy,
        )
        if not resolved:
            return

        self.env["pos.offline.sync.log"].create(
            {
                "session_id": session.id,
                "event_type": "pull",
                "reference": f"product:{product_id}",
                "details": _("Stock delta synced: %s") % qty_delta,
                "status": "ok",
            }
        )
