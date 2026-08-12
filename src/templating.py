from __future__ import annotations

from pathlib import Path

_TEMPLATES_DIR = Path(__file__).parent.parent / "data" / "templates"


def render(template_name: str, context: dict) -> str:
    """Rend un template Jinja2 HTML depuis data/templates/.

    Même moteur que `xauth/services/email/base.py` — autoescape HTML actif,
    utilisé pour toute page générée côté serveur (jamais de concaténation de
    chaînes f-string pour du HTML/JS). Pour un contexte JavaScript (ex.
    `<script>var x = {{ val | tojson }}</script>`), utiliser explicitement le
    filtre `tojson` : l'autoescape HTML seul ne protège pas un literal JS.
    """
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape(["html"]),
    )
    tpl = env.get_template(f"{template_name}.html")
    return tpl.render(**context)
