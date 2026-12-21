"""Switch storage domains or restore a backup while the backend is stopped."""

import argparse
from pathlib import Path

from backend.db.core import Database
from backend.db.accounts_domain import ACCOUNTS
from backend.db.queue_domain import QUEUE
from backend.db.library_domains import PHONE_LIBRARY, PAGE_LIBRARY
from backend.db.cutover import cutover_settings, export_settings
from backend.db.domain_cutover import export_domain, import_domain
from backend.db.migrate import application_migrations, migrate
from backend.runtime_service import exclusive_backend


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    order = (ACCOUNTS, QUEUE, PHONE_LIBRARY, PAGE_LIBRARY)
    domains = {domain.name: domain for domain in order}
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("import", "export"):
        actions.add_parser(action).add_argument("domain", choices=("settings", *domains))
    actions.add_parser("restore").add_argument("backup", type=Path)
    args = parser.parse_args()
    with exclusive_backend() as data_dir:
        from backend.db.reconcile import RESTORE_MARKER, restore

        if args.action == "restore":
            restore(data_dir, args.backup)
            return
        if (data_dir / RESTORE_MARKER).exists():
            raise RuntimeError("Finish the interrupted database restore before switching domains")
        database = Database(data_dir / "app.sqlite3")
        if args.action == "export" and not database.path.is_file():
            return
        migrate(database, application_migrations())
        if args.domain in domains:
            from backend.db.quiesce import require_quiescent

            require_quiescent(data_dir, database)
            if args.action == "export":
                index = order.index(domains[args.domain])
                dependencies = tuple(domain.name for domain in order[index + 1:])
                export_domain(data_dir.parent, database, domains[args.domain], dependencies)
            else:
                result = import_domain(data_dir.parent, database, domains[args.domain])
                if result is not None:
                    print(result)
        elif args.action == "export":
            export_settings(database)
        else:
            cutover_settings(database)


if __name__ == "__main__":
    main()
