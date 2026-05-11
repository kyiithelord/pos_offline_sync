{
    "name": "Smart POS Offline Sync",
    "version": "19.0.1.0.1",
    "summary": "Robust offline sync engine for Odoo POS",
    "description": """
Smart POS Offline Sync Module
=============================

Features
--------
- Robust local sync engine
- Conflict resolution
- Auto-recovery and retry pipeline
- Inventory cache for offline checkout
- Sync monitoring dashboard
""",
    "author": "thetzin",
    "category": "Point of Sale",
    "license": "LGPL-3",
    "depends": ["point_of_sale", "stock", "web"],
    "data": [
        "security/ir.model.access.csv",
        "data/ir_cron.xml",
        "views/offline_sync_views.xml",
        "views/menu.xml"
    ],
    "application": False,
    "installable": True,
}
