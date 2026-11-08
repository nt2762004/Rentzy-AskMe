"""Render Cron/one-off entry point for Rentzy catalog fingerprint sync."""

import json
import sys

from app.db.postgres import init_postgres_db
from app.services.catalog_sync import catalog_sync_service


def main() -> int:
    init_postgres_db()
    result = catalog_sync_service.sync_catalog()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    sys.exit(main())
