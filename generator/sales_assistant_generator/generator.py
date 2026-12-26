"""Rule-based bilingual (ES/EN) personalization engine with sector-themed landings."""

from __future__ import annotations

import html
import os
import re
from typing import Any, Dict, List

from .models import LeadInput
from .templates import (
    DEFAULT_PAIN_POINTS,
    DEFAULT_PAIN_POINTS_ES,
    INDUSTRY_PROFILES,
    INDUSTRY_PROFILES_ES,
    PAIN_POINT_LIBRARY,
    PAIN_POINT_LIBRARY_ES,
    SECTOR_THEMES,
)

_SPANISH_MARKERS = (
    "malaga",
    "málaga",
    "madrid",
    "barcelona",
    "sevilla",
    "valencia",
    "bilbao",
    "zaragoza",
    "granada",
    "cordoba",
    "córdoba",
    "alicante",
    "murcia",
    "palma",
    "españa",
    "espana",
    "spain",
    "mexico",
    "méxico",
    "colombia",
    "argentina",
    "chile",
    "peru",
    "perú",
    "dentista",
    "clínica",
    "clinica",
    "fontanero",
    "fontanería",
    "electricista",
    "restaurante",
    "hostelería",
    "cafetería",
    "sin reserva",
    "sin formulario",
    "sin web",
    "urgencias",
    "presupuesto",
    "odontología",
    "ortodoncia",
)

_SPANISH_ACCENT_RE = re.compile(r"[áéíóúüñ¿¡]", re.IGNORECASE)


def detect_language(lead: LeadInput) -> str:
    """Return 'es' or 'en' based on explicit override or Spanish content markers."""
    if lead.language in ("es", "en"):
        return lead.language
    haystack = " ".join(
        [lead.company_name, lead.industry, lead.location, " ".join(lead.pain_points)]
    ).lower()
    if any(marker in haystack for marker in _SPANISH_MARKERS):
        return "es"
    if _SPANISH_ACCENT_RE.search(haystack):
        return "es"
    return "en"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _resolve_sector_key(industry: str) -> str:
    normalized = industry.lower().strip()
    aliases = {
        "hotel": "hospitality",
        "hostel": "hospitality",
        "restaurant": "hospitality",
        "restaurante": "hospitality",
        "cafe": "hospitality",
        "cafeter": "hospitality",
        "dentista": "dentist",
        "odont": "dentist",
        "ortodon": "dentist",
        "fontan": "plumber",
        "electric": "electrician",
        "tejad": "roofing",
    }
    for alias, target in aliases.items():
        if alias in normalized:
            return target
    for key in INDUSTRY_PROFILES:
        if key in normalized or normalized in key:
            return key
    return "local service"


def _profile_for(industry: str, lang: str = "en") -> Dict[str, object]:
    key = _resolve_sector_key(industry)
    table = INDUSTRY_PROFILES_ES if lang == "es" else INDUSTRY_PROFILES
    return table.get(key, table["local service"])


def _classify_pain_point(point: str) -> str:
    text = point.lower()
    keyword_map = {
        "booking": ["booking", "book", "schedule", "appointment", "quote form", "form", "reserva", "cita", "formulario", "presupuesto"],
        "mobile": ["mobile", "responsive", "phone layout", "small screen", "móvil", "movil", "viewport"],
        "cta": ["cta", "call to action", "button", "next step", "conversion", "emergency", "botón", "conversión", "urgencia"],
        "trust": ["trust", "review", "testimonial", "license", "proof", "guarantee", "reseña", "confianza", "garantía"],
        "speed": ["slow", "speed", "performance", "load", "lento", "lenta", "velocidad", "carga"],
        "email": ["email", "contact", "inbox", "correo", "contacto"],
    }
    for category, keywords in keyword_map.items():
        if any(keyword in text for keyword in keywords):
            return category
    return "cta"


def _dedupe(items: List[str]) -> List[str]:
    seen = set()
    result: List[str] = []
    for item in items:
        marker = item.lower().strip()
        if marker and marker not in seen:
            result.append(item)
            seen.add(marker)
    return result


def _score_label(score: int | None, lang: str = "en") -> str:
    if lang == "es":
        if score is None:
            return "sin evaluar"
        if score >= 80:
            return "sólida"
        if score >= 60:
            return "mejorable"
        if score >= 40:
            return "oportunidad clara"
        return "alta prioridad"
    if score is None:
        return "unknown"
    if score >= 80:
        return "strong"
    if score >= 60:
        return "workable"
    if score >= 40:
        return "needs improvement"
    return "high priority"


def build_audit(lead: LeadInput, lang: str | None = None) -> Dict[str, Any]:
    resolved_lang = lang or detect_language(lead)
    profile = _profile_for(lead.industry, resolved_lang)
    lib = PAIN_POINT_LIBRARY_ES if resolved_lang == "es" else PAIN_POINT_LIBRARY
    default_points = DEFAULT_PAIN_POINTS_ES if resolved_lang == "es" else DEFAULT_PAIN_POINTS
    pain_points = lead.pain_points or default_points
    categories = [_classify_pain_point(point) for point in pain_points]

    bottlenecks = [lib[c]["bottleneck"] for c in categories if c in lib]
    automation_ideas = [lib[c]["automation"] for c in categories if c in lib]
    quick_wins = [lib[c]["quick_win"] for c in categories if c in lib]

    services = ", ".join(profile["services"][:3])  # type: ignore[index]
    score = _score_label(lead.website_score, resolved_lang)
    location = lead.location or ("tu zona local" if resolved_lang == "es" else "your local market")

    if resolved_lang == "es":
        sector_label = profile.get("label", lead.industry)
        return {
            "summary": (
                f"{lead.company_name} es un negocio de {sector_label} en {location}. "
                f"La señal actual de su web es {score}, y la mayor oportunidad está en facilitar "
                f"que quienes buscan {profile['customer_need']} actúen en segundos."
            ),
            "observed_pain_points": pain_points,
            "bottlenecks": _dedupe(bottlenecks),
            "automation_opportunities": _dedupe(automation_ideas),
            "quick_wins": _dedupe(quick_wins),
            "business_impact": [
                "Más solicitudes de presupuesto o cita de visitantes que ya comparan opciones.",
                "Menos llamadas repetitivas al capturar los datos clave desde el primer contacto.",
                f"Camino más claro hacia la reserva en servicios como {services}.",
            ],
        }

    return {
        "summary": (
            f"{lead.company_name} appears to be a {lead.industry} business serving {location}. "
            f"The website signal is {score}, and the biggest opportunity is to make it easier "
            f"for customers who need {profile['customer_need']} to take action quickly."
        ),
        "observed_pain_points": pain_points,
        "bottlenecks": _dedupe(bottlenecks),
        "automation_opportunities": _dedupe(automation_ideas),
        "quick_wins": _dedupe(quick_wins),
        "business_impact": [
            "More quote requests from visitors who are already comparing providers.",
            "Less manual back-and-forth because intake details are captured upfront.",
            f"A clearer path from interest to booked work for services like {services}.",
        ],
    }


def build_website_draft(lead: LeadInput, lang: str | None = None) -> Dict[str, Any]:
    resolved_lang = lang or detect_language(lead)
    profile = _profile_for(lead.industry, resolved_lang)
    lib = PAIN_POINT_LIBRARY_ES if resolved_lang == "es" else PAIN_POINT_LIBRARY
    default_points = DEFAULT_PAIN_POINTS_ES if resolved_lang == "es" else DEFAULT_PAIN_POINTS
    pain_points = lead.pain_points or default_points
    categories = _dedupe([_classify_pain_point(point) for point in pain_points])
    services = list(profile["services"])  # type: ignore[arg-type]

    if resolved_lang == "es":
        improvement_sections = [
            {
                "title": "Reserva o consulta rápida",
                "goal": "Convertir visitas en clientes cualificados sin obligar a llamar.",
                "content": "Un formulario corto recoge servicio, zona, urgencia y contacto en un paso.",
            },
            {
                "title": "Prueba social local",
                "goal": "Generar confianza inmediata antes del primer contacto.",
                "content": "Reseñas verificadas, credenciales y tiempos de respuesta reducen dudas.",
            },
        ]
        for category in categories:
            detail = lib.get(category)
            if detail:
                improvement_sections.append(
                    {
                        "title": detail["website_section"].split(" con ")[0].rstrip("."),
                        "goal": detail["quick_win"],
                        "content": detail["website_section"],
                    }
                )
        location = lead.location or "tu ciudad"
        return {
            "page_slug": _slug(f"{lead.company_name} improved landing page"),
            "headline": f"{lead.company_name}: más clientes en {location} con una web pensada para convertir",
            "subheadline": (
                f"Propuesta visual diseñada para clientes de {location} que buscan "
                f"{profile['customer_need']}."
            ),
            "primary_cta": profile["primary_cta"],
            "secondary_cta": profile["secondary_cta"],
            "recommended_sections": _dedupe_dicts(improvement_sections),
            "service_blocks": [
                {
                    "name": service,
                    "copy": f"Proceso claro, respuesta rápida y garantías de {lead.company_name}.",
                }
                for service in services
            ],
            "form_fields": ["Nombre", "Teléfono", "Email", "Servicio"],
        }

    improvement_sections = [
        {
            "title": "Fast request flow",
            "goal": "Turn interested visitors into qualified leads without forcing a phone call.",
            "content": "A short form captures service type, location, urgency, and contact details.",
        },
        {
            "title": "Local trust proof",
            "goal": "Make new visitors feel confident before they reach out.",
            "content": "Reviews, guarantees, licenses, and service-area messaging reduce hesitation.",
        },
    ]

    for category in categories:
        detail = lib.get(category)
        if detail:
            improvement_sections.append(
                {
                    "title": detail["website_section"].split(" with ")[0].rstrip("."),
                    "goal": detail["quick_win"],
                    "content": detail["website_section"],
                }
            )

    return {
        "page_slug": _slug(f"{lead.company_name} improved landing page"),
        "headline": f"{lead.company_name}: a clearer, faster way to win {lead.industry} leads",
        "subheadline": (
            f"A focused website concept for {lead.display_location()} customers who need "
            f"{profile['customer_need']}."
        ),
        "primary_cta": profile["primary_cta"],
        "secondary_cta": profile["secondary_cta"],
        "recommended_sections": _dedupe_dicts(improvement_sections),
        "service_blocks": [
            {
                "name": service,
                "copy": f"Explain the process, expected response time, and why {lead.company_name} is a safe choice.",
            }
            for service in services
        ],
        "form_fields": ["Name", "Phone", "Email", "Service needed"],
    }


def _dedupe_dicts(items: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen = set()
    result: List[Dict[str, str]] = []
    for item in items:
        marker = (item.get("title", "") + item.get("content", "")).lower()
        if marker not in seen:
            result.append(item)
            seen.add(marker)
    return result


def _sender_sign_off(lang: str = "en") -> str:
    """Return the configured sender sign-off for generated emails."""
    name = os.environ.get("SENDER_NAME", "Tu Nombre" if lang == "es" else "Your Name")
    signature = os.environ.get("SENDER_SIGNATURE")
    if signature:
        return signature
    return f"Un saludo,\n{name}" if lang == "es" else f"Best,\n{name}"


def build_cold_email(
    lead: LeadInput,
    audit: Dict[str, Any],
    website_draft: Dict[str, Any],
    lang: str | None = None,
) -> Dict[str, str]:
    resolved_lang = lang or detect_language(lead)
    first_pain = (
        audit["observed_pain_points"][0]
        if audit["observed_pain_points"]
        else ("la web podría convertir más visitantes" if resolved_lang == "es" else "the site could convert more visitors")
    )
    first_pain = str(first_pain).rstrip(".").strip()
    first_win = (
        audit["quick_wins"][0]
        if audit["quick_wins"]
        else ("hacer más claro el siguiente paso para el visitante" if resolved_lang == "es" else "make the next step clearer for visitors")
    )
    first_win_sentence = str(first_win).rstrip(".").strip()
    location_phrase = f" en {lead.location}" if lead.location else ""
    sign_off = _sender_sign_off(resolved_lang)

    if resolved_lang == "es":
        opt_out_footer = (
            "---\n"
            "Aviso de privacidad (RGPD / LSSI-CE): Contacto comercial B2B obtenido de información "
            "pública de empresa. Si no deseas recibir más mensajes, responde con \"BAJA\" y "
            "eliminaremos tu dirección de inmediato."
        )
        subject = f"Idea rápida para la web de {lead.company_name}"
        body = (
            f"Hola equipo de {lead.company_name},\n\n"
            f"Estuve revisando vuestra presencia online y vi una oportunidad muy concreta: {first_pain}.\n\n"
            f"Para un negocio{location_phrase}, eso suele traducirse en clientes potenciales que "
            f"se marchan antes de pedir cita o presupuesto. Un primer paso sencillo es "
            f"{first_win_sentence[0].lower() + first_win_sentence[1:]}.\n\n"
            f"He preparado una propuesta visual de cómo podría verse una página orientada a "
            f"convertir mejor esas visitas desde móvil y escritorio.\n\n"
            f"Si os parece útil, os envío la auditoría de 1 página y la demo interactiva sin compromiso.\n\n"
            f"{sign_off}\n\n"
            f"{opt_out_footer}"
        )
        return {"subject": subject, "body": body}

    en_loc = f" in {lead.location}" if lead.location else ""
    opt_out_footer_en = (
        "---\n"
        "Privacy notice (GDPR / CAN-SPAM): This B2B outreach uses publicly listed business "
        "contact info. Reply \"STOP\" or \"opt out\" anytime and we will remove your address immediately."
    )
    subject = f"Quick idea for {lead.company_name}'s website"
    body = (
        f"Hi {lead.company_name} team,\n\n"
        f"I was looking at your website and noticed one practical opportunity: {first_pain}.\n\n"
        f"For a {lead.industry} business{en_loc}, that can mean ready-to-buy visitors leave "
        f"before they request help. A good starting point is to "
        f"{first_win_sentence[0].lower() + first_win_sentence[1:]}.\n\n"
        f"I sketched a possible website concept I thought you might be interested in. "
        f"The idea is to remove that friction so more visitors actually reach out, "
        f"instead of leaving to compare elsewhere.\n\n"
        f"If you're interested, I can send over the 1-page audit with the full breakdown.\n\n"
        f"{sign_off}\n\n"
        f"{opt_out_footer_en}"
    )

    return {"subject": subject, "body": body}


def render_landing_page_html(
    lead: LeadInput,
    website_draft: Dict[str, Any],
    lang: str | None = None,
    audit: Dict[str, Any] | None = None,
) -> str:
    resolved_lang = lang or detect_language(lead)
    sector_key = _resolve_sector_key(lead.industry)
    theme = SECTOR_THEMES.get(sector_key, SECTOR_THEMES["local service"])

    company = html.escape(lead.company_name)
    headline = html.escape(website_draft["headline"])
    subheadline = html.escape(website_draft["subheadline"])
    primary_cta = html.escape(str(website_draft["primary_cta"]))
    secondary_cta = html.escape(str(website_draft["secondary_cta"]))
    location = html.escape(lead.location or ("tu zona" if resolved_lang == "es" else "your area"))
    form_fields = website_draft.get("form_fields") or (
        ["Nombre", "Teléfono", "Email", "Servicio"]
        if resolved_lang == "es"
        else ["Name", "Phone", "Email", "Service needed"]
    )
    inputs_html = "\n".join(
        f'          <input class="field" placeholder="{html.escape(str(label))}">'
        for label in form_fields
    )

    if resolved_lang == "es":
        eyebrow = f"Concepto web · {location}"
        view_services = "Ver servicios"
        form_title = "Solicitar atención"
        form_sub = "Respuesta habitual en menos de 2 horas laborables."
        trust_items = ["Valoración local 4.9/5", "Optimizada para móvil", "Contacto directo en 1 clic"]
        compare_title = "Antes vs. Propuesta optimizada"
        before_label = "Situación actual detectada"
        after_label = "Mejora propuesta"
        services_heading = "Servicios presentados con claridad"
        footer_text = "Concepto interactivo generado para demostración comercial. Sin rastreadores ni scripts externos."
        before_items = (audit or {}).get("observed_pain_points") or DEFAULT_PAIN_POINTS_ES[:3]
        after_items = (audit or {}).get("quick_wins") or [
            "Formulario visible sobre el pliegue con CTA único.",
            "Diseño mobile-first con botón de contacto siempre accesible.",
            "Bloque de reseñas y garantías para acelerar la decisión.",
        ]
    else:
        eyebrow = f"Website Concept · {location}"
        view_services = "View services"
        form_title = "Request service"
        form_sub = "Typical response under 2 business hours."
        trust_items = ["4.9/5 local trust layout", "Mobile-first experience", "One-click contact flow"]
        compare_title = "Before vs. Proposed Upgrade"
        before_label = "Current gaps observed"
        after_label = "Proposed upgrade"
        services_heading = "Services customers can understand quickly"
        footer_text = "Interactive concept generated for demo purposes. Zero external trackers or scripts."
        before_items = (audit or {}).get("observed_pain_points") or DEFAULT_PAIN_POINTS[:3]
        after_items = (audit or {}).get("quick_wins") or [
            "Above-the-fold request form with a single clear CTA.",
            "Mobile-first layout with sticky quick-contact action bar.",
            "Dedicated trust strip with reviews and guarantees.",
        ]

    trust_html = "\n".join(
        f'        <div class="trust-item"><span class="dot"></span>{html.escape(t)}</div>'
        for t in trust_items
    )
    before_html = "\n".join(f"            <li>{html.escape(str(i))}</li>" for i in before_items[:3])
    after_html = "\n".join(f"            <li>{html.escape(str(i))}</li>" for i in after_items[:3])

    sections = "\n".join(
        f"""        <section class="panel">
          <div class="panel-tag">{index:02d}</div>
          <h2>{html.escape(section['title'])}</h2>
          <p class="goal">{html.escape(section['goal'])}</p>
          <p>{html.escape(section['content'])}</p>
        </section>"""
        for index, section in enumerate(website_draft["recommended_sections"][:4], start=1)
    )

    services = "\n".join(
        f"""        <article class="service">
          <h3>{html.escape(service['name'])}</h3>
          <p>{html.escape(service['copy'])}</p>
        </article>"""
        for service in website_draft["service_blocks"]
    )

    score_badge = ""
    if lead.website_score is not None:
        score_text = f"Score actual: {lead.website_score}/100" if resolved_lang == "es" else f"Current score: {lead.website_score}/100"
        score_badge = f'<span class="pill score-pill">{html.escape(score_text)}</span>'

    return f"""<!doctype html>
<html lang="{resolved_lang}" data-sector="{theme['sector_key']}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{company}</title>
  <style>
    :root {{
      color-scheme: light;
      --ink: {theme['ink']};
      --muted: #526071;
      --paper: #f8fafc;
      --surface: #ffffff;
      --line: rgba(15, 23, 42, 0.09);
      --accent: {theme['accent']};
      --accent-dark: {theme['accent_dark']};
      --accent-soft: {theme['accent_soft']};
      --hero-bg: {theme['hero_bg']};
      --danger-soft: #fef2f2;
      --danger-ink: #b91c1c;
      --ok-soft: #ecfdf5;
      --ok-ink: #047857;
    }}
    * {{ box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, system-ui, sans-serif;
      color: var(--ink);
      background: var(--paper);
      line-height: 1.55;
      -webkit-font-smoothing: antialiased;
    }}
    .hero-shell {{ background: var(--hero-bg); border-bottom: 1px solid var(--line); }}
    .wrap {{ max-width: 1120px; margin: 0 auto; padding: 0 24px; }}
    header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 16px;
      padding: 20px 0;
    }}
    .brand {{
      display: inline-flex;
      align-items: center;
      gap: 10px;
      font-weight: 700;
      font-size: 17px;
      letter-spacing: -0.02em;
    }}
    .brand-mark {{
      width: 28px;
      height: 28px;
      border-radius: 8px;
      background: var(--accent);
      color: #fff;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-size: 14px;
      font-weight: 800;
    }}
    .hero {{
      display: grid;
      grid-template-columns: minmax(0, 1.2fr) minmax(300px, 0.8fr);
      gap: 40px;
      align-items: center;
      padding: 40px 0 56px;
    }}
    .pills {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; }}
    .pill {{
      display: inline-flex;
      align-items: center;
      padding: 5px 12px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
      background: var(--accent-soft);
      color: var(--accent-dark);
    }}
    .score-pill {{ background: #fff; border: 1px solid var(--line); color: var(--muted); }}
    h1 {{
      font-size: clamp(32px, 4.5vw, 52px);
      line-height: 1.06;
      letter-spacing: -0.03em;
      margin: 0 0 18px;
    }}
    h2 {{ margin: 0 0 10px; font-size: 20px; letter-spacing: -0.02em; }}
    h3 {{ margin: 0 0 8px; font-size: 17px; letter-spacing: -0.015em; }}
    p {{ margin: 0; }}
    .lead {{ color: var(--muted); font-size: 18px; max-width: 600px; }}
    .actions {{ display: flex; gap: 12px; flex-wrap: wrap; margin-top: 26px; }}
    .btn {{
      appearance: none;
      border: 1px solid var(--accent);
      background: var(--accent);
      color: #fff;
      padding: 12px 20px;
      border-radius: 10px;
      font-weight: 600;
      font-size: 14px;
      text-decoration: none;
      display: inline-flex;
      min-height: 46px;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      box-shadow: 0 8px 20px -6px rgba(15, 23, 42, 0.25);
    }}
    .btn:hover {{ background: var(--accent-dark); border-color: var(--accent-dark); }}
    .btn.secondary {{
      background: rgba(255, 255, 255, 0.85);
      color: var(--ink);
      border-color: var(--line);
      box-shadow: none;
    }}
    .intake {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 18px;
      padding: 24px;
      box-shadow: 0 24px 48px -18px rgba(15, 23, 42, 0.16);
    }}
    .intake-sub {{ font-size: 13px; color: var(--muted); margin-bottom: 14px; }}
    .field {{
      display: block;
      width: 100%;
      margin: 10px 0;
      padding: 12px 14px;
      border: 1px solid var(--line);
      border-radius: 10px;
      background: #f8fafc;
      font: inherit;
      font-size: 14px;
    }}
    .field:focus {{ outline: 2px solid var(--accent-soft); border-color: var(--accent); background: #fff; }}
    .intake .btn {{ width: 100%; margin-top: 8px; }}
    .trust-bar {{
      display: flex;
      flex-wrap: wrap;
      gap: 20px;
      padding: 18px 0;
      border-bottom: 1px solid var(--line);
    }}
    .trust-item {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-size: 13px;
      font-weight: 600;
      color: var(--muted);
    }}
    .dot {{ width: 8px; height: 8px; border-radius: 999px; background: var(--accent); }}
    .band {{ padding: 40px 0; }}
    .section-title {{ font-size: 26px; letter-spacing: -0.025em; margin-bottom: 18px; }}
    .comparison {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 16px;
    }}
    .cmp-card {{
      border-radius: 16px;
      padding: 22px;
      border: 1px solid var(--line);
    }}
    .cmp-before {{ background: var(--danger-soft); }}
    .cmp-after {{ background: var(--ok-soft); }}
    .cmp-card h3 {{ margin-bottom: 10px; }}
    .cmp-before h3 {{ color: var(--danger-ink); }}
    .cmp-after h3 {{ color: var(--ok-ink); }}
    .cmp-card ul {{ margin: 0; padding-left: 18px; font-size: 14px; color: var(--ink); }}
    .cmp-card li {{ margin: 6px 0; }}
    .grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }}
    .panel, .service {{
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 16px;
      padding: 22px;
      box-shadow: 0 4px 20px -10px rgba(15, 23, 42, 0.08);
    }}
    .panel-tag {{
      display: inline-flex;
      font-size: 11px;
      font-weight: 700;
      color: var(--accent-dark);
      background: var(--accent-soft);
      padding: 3px 8px;
      border-radius: 999px;
      margin-bottom: 10px;
    }}
    .goal {{ color: var(--accent-dark); font-weight: 600; font-size: 14px; margin-bottom: 8px; }}
    .panel p:last-child, .service p {{ font-size: 14px; color: var(--muted); }}
    footer {{
      color: var(--muted);
      font-size: 13px;
      padding: 28px 0 88px;
      border-top: 1px solid var(--line);
      margin-top: 24px;
    }}
    .sticky-cta {{
      display: none;
      position: fixed;
      left: 12px;
      right: 12px;
      bottom: 12px;
      z-index: 20;
      padding: 10px;
      border-radius: 14px;
      background: rgba(255, 255, 255, 0.92);
      backdrop-filter: blur(14px);
      border: 1px solid var(--line);
      box-shadow: 0 16px 36px -10px rgba(15, 23, 42, 0.25);
    }}
    .sticky-cta .btn {{ width: 100%; }}
    @media (max-width: 780px) {{
      .wrap {{ padding: 0 16px; }}
      .hero, .grid, .comparison {{ grid-template-columns: 1fr; }}
      .hero {{ padding: 24px 0 36px; gap: 24px; }}
      .sticky-cta {{ display: block; }}
    }}
  </style>
</head>
<body>
  <div class="hero-shell">
    <div class="wrap">
      <header>
        <div class="brand">
          <span class="brand-mark">{company[:1].upper()}</span>
          <span>{company}</span>
        </div>
        <a class="btn secondary" href="#contact">{secondary_cta}</a>
      </header>
      <section class="hero">
        <div>
          <div class="pills">
            <span class="pill">{eyebrow}</span>
            {score_badge}
          </div>
          <h1>{headline}</h1>
          <p class="lead">{subheadline}</p>
          <div class="actions">
            <a class="btn" href="#contact">{primary_cta}</a>
            <a class="btn secondary" href="#services">{view_services}</a>
          </div>
        </div>
        <form id="contact" class="intake">
          <h2>{form_title}</h2>
          <p class="intake-sub">{form_sub}</p>
{inputs_html}
          <button class="btn" type="button">{primary_cta}</button>
        </form>
      </section>
    </div>
  </div>
  <main class="wrap">
    <div class="trust-bar">
{trust_html}
    </div>
    <section class="band">
      <h2 class="section-title">{compare_title}</h2>
      <div class="comparison">
        <div class="cmp-card cmp-before">
          <h3>{before_label}</h3>
          <ul>
{before_html}
          </ul>
        </div>
        <div class="cmp-card cmp-after">
          <h3>{after_label}</h3>
          <ul>
{after_html}
          </ul>
        </div>
      </div>
    </section>
    <section class="band">
      <div class="grid">
{sections}
      </div>
    </section>
    <section id="services" class="band">
      <h2 class="section-title">{services_heading}</h2>
      <div class="grid">
{services}
      </div>
    </section>
    <footer>{footer_text}</footer>
  </main>
  <div class="sticky-cta">
    <a class="btn" href="#contact">{primary_cta}</a>
  </div>
</body>
</html>"""


def generate_personalized_package(input_data: Dict[str, Any] | LeadInput) -> Dict[str, Any]:
    lead = input_data if isinstance(input_data, LeadInput) else LeadInput.from_dict(input_data)
    lang = detect_language(lead)
    audit = build_audit(lead, lang=lang)
    website_draft = build_website_draft(lead, lang=lang)
    cold_email = build_cold_email(lead, audit, website_draft, lang=lang)
    html_page = render_landing_page_html(lead, website_draft, lang=lang, audit=audit)

    return {
        "language": lang,
        "lead": {
            "companyName": lead.company_name,
            "industry": lead.industry,
            "location": lead.location,
            "website": lead.website,
            "email": lead.email,
            "websiteScore": lead.website_score,
            "companySize": lead.company_size,
        },
        "audit": audit,
        "coldEmail": cold_email,
        "websiteDraft": website_draft,
        "generatedWebsiteHtml": html_page,
    }
