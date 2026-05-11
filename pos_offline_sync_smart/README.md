# Smart POS Offline Sync (Odoo 19 Community)

Production-focused offline synchronization addon for Odoo POS.

## Key Features

- Robust local sync session tracking (`draft`, `running`, `recovering`, `done`, `failed`)
- Order buffer queue for safe offline order staging
- Auto-recovery with retry pipeline (scheduled actions)
- Conflict handling strategy (`last_write_wins`, `quantity_guard`)
- Inventory cache API and background refresh
- Sync monitoring dashboard (sessions, logs, pending buffer, conflicts)
- JSON-RPC endpoints for push/pull/status/manual buffer processing

## Endpoints

- `POST /pos_offline_sync/push?db=<db_name>`
- `POST /pos_offline_sync/pull_inventory?db=<db_name>`
- `POST /pos_offline_sync/status?db=<db_name>`
- `POST /pos_offline_sync/process_buffer?db=<db_name>`

## Module Structure

- `models/offline_sync.py` : engine, queue, cache, dashboard
- `controllers/sync_controller.py` : JSON-RPC API routes
- `data/ir_cron.xml` : auto-recovery, buffer processing, cache refresh
- `views/*` : POS config options, monitoring UI

## Installation

1. Put module inside your custom addons path.
2. Update apps list.
3. Install `Smart POS Offline Sync`.
4. Configure POS:
   - Enable Offline Sync
   - Enable Auto Recovery
   - Set Conflict Strategy
   - Set Max Retry Count

## Quick Test (Happy Path)

1. Open a POS session.
2. Call `push` endpoint with new order UID.
3. Call `process_buffer` endpoint.
4. Verify:
   - Order Buffer -> `synced`
   - POS Orders -> order exists
   - Sync Logs -> no new error for that UID

## Security & Access

- Management views are intended for POS managers.
- API routes use authenticated user access (`auth='user'`).

## License

LGPL-3

## Support

For support/customization, contact the module author.
