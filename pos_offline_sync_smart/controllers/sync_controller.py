from odoo import http
from odoo.http import request


class PosOfflineSyncController(http.Controller):

    @http.route("/pos_offline_sync/push", type="jsonrpc", auth="user", methods=["POST"], csrf=False)
    def push(self, config_id, device_uid, client_sequence, payload=None):
        engine = request.env["pos.offline.sync.engine"].sudo()
        return engine.apply_sync(config_id, device_uid, client_sequence, payload or {})

    @http.route("/pos_offline_sync/pull_inventory", type="jsonrpc", auth="user", methods=["POST"], csrf=False)
    def pull_inventory(self, config_id):
        cache_model = request.env["pos.offline.inventory.cache"].sudo()
        cache_model.refresh_cache(config_id)

        records = cache_model.search([("config_id", "=", config_id)])
        return {
            "status": "ok",
            "count": len(records),
            "items": [
                {
                    "product_id": rec.product_id.id,
                    "product_name": rec.product_id.display_name,
                    "qty_available": rec.qty_available,
                    "snapshot": rec.write_date_snapshot,
                }
                for rec in records
            ],
        }

    @http.route("/pos_offline_sync/status", type="jsonrpc", auth="user", methods=["POST"], csrf=False)
    def status(self, config_id, device_uid):
        session = request.env["pos.offline.sync.session"].sudo().search(
            [("config_id", "=", config_id), ("device_uid", "=", device_uid)], limit=1
        )
        if not session:
            return {"status": "not_found"}

        pending_count = request.env["pos.offline.order.buffer"].sudo().search_count(
            [("config_id", "=", config_id), ("state", "=", "pending")]
        )
        return {
            "status": "ok",
            "session_id": session.id,
            "state": session.state,
            "last_client_sequence": session.last_client_sequence,
            "last_server_sequence": session.last_server_sequence,
            "retry_count": session.retry_count,
            "pending_buffer_count": pending_count,
            "last_error": session.last_error,
        }

    @http.route("/pos_offline_sync/process_buffer", type="jsonrpc", auth="user", methods=["POST"], csrf=False)
    def process_buffer(self, config_id=None):
        buffer_model = request.env["pos.offline.order.buffer"].sudo()
        domain = [("state", "=", "pending")]
        if config_id:
            domain.append(("config_id", "=", config_id))

        before_count = buffer_model.search_count(domain)
        buffer_model.cron_process_pending_buffer()
        after_count = buffer_model.search_count(domain)
        return {
            "status": "ok",
            "config_id": config_id,
            "pending_before": before_count,
            "pending_after": after_count,
            "processed": max(before_count - after_count, 0),
        }
