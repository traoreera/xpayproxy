"""
Seed de paiement xpayproxy.

Au démarrage du plugin (on_load), on récupère le catalogue Stripe (produits
actifs + prix par défaut) et on persiste le mapping plan→Stripe dans la DB des
licences via IPC `xlicense.set_plan_mapping`. Rejoué à chaque redémarrage, donc
la DB reste toujours alignée sur Stripe même si elle a changé entre deux runs.

Correspondance plan↔produit par NOM : le nom du produit Stripe doit être
identique au nom du plan xlicense ("Basic Plan", "Pro Plan", ...).

Règle de mode (cohérente avec available_modes côté xlicense) :
- prix par défaut récurrent  → stripe_price_id (abonnement)
- prix par défaut one_time    → stripe_product_id (paiement unique)
"""

from xcore.sdk import get_logger

logger = get_logger("xpayproxy")


def _mapping_from_catalog(catalog: list[dict]) -> list[dict]:
    """Transforme le catalogue Stripe en mappings {name, price_id, product_id}."""
    mappings: list[dict] = []
    for item in catalog:
        name = item.get("name")
        price_type = item.get("price_type")
        if not name:
            continue
        if price_type == "recurring":
            mappings.append(
                {"name": name, "price_id": item.get("price_id"), "product_id": None}
            )
        elif price_type == "one_time":
            mappings.append(
                {"name": name, "price_id": None, "product_id": item.get("product_id")}
            )
        else:
            # Produit sans prix par défaut exploitable → ignoré.
            logger.warning(
                "[xpayproxy] seed: produit '%s' sans default_price exploitable (type=%s) — ignoré",
                name,
                price_type,
            )
    return mappings


async def seed_stripe_mapping(plugin) -> int:
    """Synchronise le mapping plan→Stripe dans xlicense. Renvoie le nb de plans mis à jour."""
    catalog = await plugin.xpay.list_catalog()
    mappings = _mapping_from_catalog(catalog)
    if not mappings:
        logger.info("[xpayproxy] seed: aucun mapping Stripe à synchroniser")
        return 0

    result = await plugin.ctx.caller(
        "xlicense", "xlicense.set_plan_mapping", {"mappings": mappings}
    )
    if not result or result.get("status") == "error":
        logger.warning(
            "[xpayproxy] seed: échec sync mapping Stripe : %s",
            (result or {}).get("message", "réponse vide"),
        )
        return 0

    updated = result.get("updated", 0)
    logger.info("[xpayproxy] seed: mapping Stripe synchronisé (%d plan(s))", updated)
    return updated
