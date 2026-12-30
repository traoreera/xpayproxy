# xpay

Paiements et abonnements Stripe pour xcore, synchronisés avec `xlicense`.

## Prérequis

- Plugins : `auth` et `xlicense`, chargés avant celui-ci.
- Services : `db`, `cache` et `ext.xpay` (extension `extensions/xpay`, qui porte la configuration Stripe).
- `ext.websocket` est optionnel : sans lui, pas de notification temps réel.

## Configuration

| Variable | Rôle |
|---|---|
| `XPAY_WEB_REDIRECT_ORIGINS` | Origines https autorisées après paiement, séparées par des virgules. Vide par défaut. |

## Permissions

- `xpay:billing:read` : consulter la facturation et les abonnements.
- `xpay:billing:manage` : lancer des paiements et gérer les abonnements.

## Routes principales

| Méthode | Chemin |
|---|---|
| POST | `/billing/checkout` |
| GET | `/billing/overview` |
| POST | `/checkout`, `/subscribe`, `/portal` |
| GET, DELETE | `/subscription`, `/subscription/{subscription_id}` |
| GET | `/history/{tenant_id}`, `/verify/{session_id}` |
| POST | `/webhook` (appelé par Stripe) |
