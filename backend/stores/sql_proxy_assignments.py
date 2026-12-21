"""Phase 3 proxy assignment rules for the SQLite account store."""

import json

from backend.db.core import Database


class AssignmentRefused(ValueError):
    pass


def assign(database: Database, profile_id: str, proxy_id: str, *, confirmed_owner: str | None = None) -> None:
    """Assign under the same write transaction as admission and holder counts."""
    with database.transaction() as db:
        account = db.execute("SELECT * FROM accounts WHERE profile_id=?", (profile_id,)).fetchone()
        if account is None or account["status"] not in ("active", "on_hold"):
            raise AssignmentRefused("The account is unavailable for assignment")
        if account["proxy_id"] == proxy_id:
            return
        proxy = db.execute("SELECT * FROM proxies WHERE id=?", (proxy_id,)).fetchone()
        if (proxy is None or proxy["status"] != "active" or proxy["lease_ended"]
                or proxy["held_by_phone"] or proxy["replaced_by"]):
            raise AssignmentRefused("The proxy is unavailable for new assignments")
        settings = {key: json.loads(value) for key, value in db.execute(
            "SELECT key,value FROM settings WHERE key IN ('proxy_settings','proxy_sources')"
        )}
        sources = settings.get("proxy_sources", {}).get("sources", [])
        source_id = proxy["source_id"] or "default"
        default = next((source for source in sources if source.get("id") == "default"), {})
        source = next((source for source in sources if source.get("id") == source_id), default)
        if source.get("use_on", "both") not in ("both", account["surface"]):
            raise AssignmentRefused("The proxy source cannot be used on this account's surface")
        if json.loads(proxy["extra"]).get("central_down"):
            raise AssignmentRefused("The central proxy is currently unavailable")

        if confirmed_owner is not None:
            owner = db.execute("SELECT * FROM accounts WHERE profile_id=?", (confirmed_owner,)).fetchone()
            if (owner is None or owner["status"] not in ("active", "on_hold")
                    or account["surface"] != "phone" or not account["facebook_uid"]
                    or owner["facebook_uid"] != account["facebook_uid"] or owner["proxy_id"] != proxy_id
                    or owner["device_id"] == account["device_id"]):
                raise AssignmentRefused("Identity sharing requires the verified owner's proxy on another device")
        else:
            fallback = _limit(settings.get("proxy_settings", {}).get("accounts_per_proxy"), 1)
            cap = _limit(source.get("accounts_per_proxy"), fallback)
            used = db.execute("SELECT used FROM proxy_usage WHERE proxy_id=?", (proxy_id,)).fetchone()[0]
            if used >= cap:
                raise AssignmentRefused("The proxy reached its account limit")

        db.execute("UPDATE accounts SET proxy_id=?, shares_identity_with=? WHERE profile_id=?",
                   (proxy_id, confirmed_owner, profile_id))
        database.changed("accounts", profile_id)
        database.changed("proxies", proxy_id)
        if account["proxy_id"] is not None:
            database.changed("proxies", account["proxy_id"])


def _limit(value, default: int) -> int:
    return value if type(value) is int and 1 <= value <= 20 else default
