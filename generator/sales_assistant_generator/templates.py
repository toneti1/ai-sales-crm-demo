"""Industry, localization, theme, and pain-point templates for the generator."""

from __future__ import annotations

from typing import Dict, List


INDUSTRY_PROFILES: Dict[str, Dict[str, object]] = {
    "plumber": {
        "customer_need": "fast help for leaks, repairs, and emergency callouts",
        "primary_cta": "Request a plumbing quote",
        "secondary_cta": "Call for emergency service",
        "services": ["Emergency plumbing", "Leak detection", "Drain cleaning", "Water heater repair"],
    },
    "electrician": {
        "customer_need": "safe electrical repairs, upgrades, and urgent fault checks",
        "primary_cta": "Book an electrical inspection",
        "secondary_cta": "Call a licensed electrician",
        "services": ["Emergency repairs", "Panel upgrades", "Lighting installation", "Safety inspections"],
    },
    "roofing": {
        "customer_need": "clear estimates, storm-damage support, and trusted roof repairs",
        "primary_cta": "Get a roof estimate",
        "secondary_cta": "Schedule an inspection",
        "services": ["Roof repair", "Roof replacement", "Storm damage checks", "Gutter service"],
    },
    "dentist": {
        "customer_need": "easy appointment booking and confidence before visiting",
        "primary_cta": "Book an appointment",
        "secondary_cta": "Ask about availability",
        "services": ["General dentistry", "Emergency dental care", "Cleanings", "Cosmetic dentistry"],
    },
    "hospitality": {
        "customer_need": "direct reservations, clear photos, and instant answers on availability",
        "primary_cta": "Book directly",
        "secondary_cta": "Check availability",
        "services": ["Direct bookings", "Group inquiries", "Location & directions", "Guest support"],
    },
    "local service": {
        "customer_need": "a clear reason to trust the business and a quick way to make contact",
        "primary_cta": "Request a quote",
        "secondary_cta": "Contact the team",
        "services": ["Consultation", "Service quote", "Scheduling", "Customer support"],
    },
}


INDUSTRY_PROFILES_ES: Dict[str, Dict[str, object]] = {
    "plumber": {
        "label": "fontanería",
        "customer_need": "atención rápida para fugas, averías y urgencias",
        "primary_cta": "Pedir presupuesto ahora",
        "secondary_cta": "Llamar por urgencia",
        "services": ["Fontanería urgente", "Detección de fugas", "Desatascos", "Calentadores y calderas"],
    },
    "electrician": {
        "label": "electricidad",
        "customer_need": "reparaciones eléctricas seguras, boletines y atención urgente",
        "primary_cta": "Solicitar revisión eléctrica",
        "secondary_cta": "Hablar con un técnico",
        "services": ["Averías urgentes", "Cuadros eléctricos", "Iluminación", "Certificados y revisiones"],
    },
    "roofing": {
        "label": "cubiertas y tejados",
        "customer_need": "presupuestos claros, reparación de filtraciones y garantías",
        "primary_cta": "Solicitar presupuesto",
        "secondary_cta": "Agendar inspección",
        "services": ["Reparación de tejados", "Impermeabilización", "Daños por lluvia", "Canalones"],
    },
    "dentist": {
        "label": "clínica dental",
        "customer_need": "pedir cita en segundos y sentir confianza antes de la visita",
        "primary_cta": "Pedir cita online",
        "secondary_cta": "Consultar disponibilidad",
        "services": ["Odontología general", "Urgencias dentales", "Limpieza y prevención", "Estética dental"],
    },
    "hospitality": {
        "label": "hostelería y alojamiento",
        "customer_need": "reservar directo sin comisiones y resolver dudas al instante",
        "primary_cta": "Reservar directo",
        "secondary_cta": "Ver disponibilidad",
        "services": ["Reservas directas", "Grupos y eventos", "Ubicación y mapa", "Atención al huésped"],
    },
    "local service": {
        "label": "servicios locales",
        "customer_need": "motivos claros para confiar y una forma rápida de contactar",
        "primary_cta": "Pedir presupuesto",
        "secondary_cta": "Contactar ahora",
        "services": ["Asesoramiento", "Presupuesto rápido", "Reserva de cita", "Soporte directo"],
    },
}


PAIN_POINT_LIBRARY: Dict[str, Dict[str, str]] = {
    "booking": {
        "bottleneck": "Visitors have no simple way to book or request service without calling.",
        "automation": "Add an online booking or quote form that routes requests into the CRM automatically.",
        "quick_win": "Place a short request form above the fold and repeat the booking CTA after service sections.",
        "website_section": "A booking block with service type, preferred time, address, and urgency fields.",
    },
    "mobile": {
        "bottleneck": "Mobile visitors may struggle to understand the offer or contact the company quickly.",
        "automation": "Use a mobile-first landing page with sticky call and quote actions.",
        "quick_win": "Prioritize tap-friendly buttons, shorter copy, and a visible phone CTA on small screens.",
        "website_section": "A compact mobile hero with one clear promise and two action buttons.",
    },
    "cta": {
        "bottleneck": "The site does not make the next step obvious enough for ready-to-buy visitors.",
        "automation": "Trigger follow-up reminders for visitors who submit a form but do not schedule.",
        "quick_win": "Use one primary CTA across the page and connect it to the most valuable conversion.",
        "website_section": "A repeated CTA strip that explains exactly what happens after the request.",
    },
    "trust": {
        "bottleneck": "The site may not show enough proof to make a new customer feel safe choosing them.",
        "automation": "Collect reviews after completed jobs and surface the best ones on the website.",
        "quick_win": "Add review highlights, licenses, guarantees, and recent project examples.",
        "website_section": "A trust section with reviews, credentials, service guarantees, and local proof.",
    },
    "speed": {
        "bottleneck": "Slow loading can reduce calls and form submissions, especially on mobile.",
        "automation": "Monitor page speed and alert the team when key pages become slower.",
        "quick_win": "Compress images, remove unused scripts, and keep the landing page lightweight.",
        "website_section": "A fast-loading service page focused on essential content and conversion.",
    },
    "email": {
        "bottleneck": "The business is missing an easy public email/contact path for lower-urgency leads.",
        "automation": "Route email and form inquiries into a shared lead inbox with status tracking.",
        "quick_win": "Add a dedicated contact block with phone, email, service area, and response-time promise.",
        "website_section": "A contact block that explains when to call, email, or request a quote.",
    },
}


PAIN_POINT_LIBRARY_ES: Dict[str, Dict[str, str]] = {
    "booking": {
        "bottleneck": "Los visitantes no tienen una forma simple de pedir cita o presupuesto sin llamar.",
        "automation": "Añadir un formulario breve que envíe cada solicitud directamente al CRM.",
        "quick_win": "Colocar un formulario corto visible al entrar y repetir el botón de reserva tras los servicios.",
        "website_section": "Un bloque de reserva con servicio, franja horaria y nivel de urgencia.",
    },
    "mobile": {
        "bottleneck": "Desde el móvil cuesta entender la oferta y contactar rápido con el negocio.",
        "automation": "Publicar una landing mobile-first con barra fija de llamada y reserva.",
        "quick_win": "Priorizar botones grandes, textos breves y acción de contacto visible en pantalla pequeña.",
        "website_section": "Una cabecera móvil compacta con promesa clara y dos botones de acción.",
    },
    "cta": {
        "bottleneck": "La web no deja claro el siguiente paso para quien ya quiere contratar.",
        "automation": "Activar recordatorios automáticos para consultas que aún no han cerrado cita.",
        "quick_win": "Unificar un único CTA principal visible en toda la página.",
        "website_section": "Una franja de llamada a la acción que explique qué pasa tras enviar la solicitud.",
    },
    "trust": {
        "bottleneck": "Falta prueba social visible para que un cliente nuevo decida con seguridad.",
        "automation": "Solicitar reseñas tras cada servicio y destacar las mejores en la portada.",
        "quick_win": "Mostrar valoraciones reales, garantías, credenciales y zona de atención.",
        "website_section": "Una sección de confianza con reseñas, certificaciones y garantía local.",
    },
    "speed": {
        "bottleneck": "La carga lenta hace perder llamadas y formularios, sobre todo en móvil.",
        "automation": "Monitorizar velocidad y recibir avisos si una página clave pierde rendimiento.",
        "quick_win": "Optimizar imágenes, quitar scripts innecesarios y aligerar la página de aterrizaje.",
        "website_section": "Una página ultraligera enfocada en conversión inmediata.",
    },
    "email": {
        "bottleneck": "No hay un canal de email/contacto cómodo para consultas menos urgentes.",
        "automation": "Centralizar formularios y correos en un panel común con seguimiento de estado.",
        "quick_win": "Añadir un bloque de contacto con teléfono, email, horario y tiempo de respuesta.",
        "website_section": "Un bloque de contacto claro con promesa de respuesta rápida.",
    },
}


SECTOR_THEMES: Dict[str, Dict[str, str]] = {
    "dentist": {
        "sector_key": "dentist",
        "accent": "#0d9488",
        "accent_dark": "#0f766e",
        "accent_soft": "#ccfbf1",
        "hero_bg": "linear-gradient(135deg, #f0fdfa 0%, #f8fafc 55%, #ecfeff 100%)",
        "ink": "#0f172a",
    },
    "plumber": {
        "sector_key": "plumber",
        "accent": "#2563eb",
        "accent_dark": "#1d4ed8",
        "accent_soft": "#dbeafe",
        "hero_bg": "linear-gradient(135deg, #eff6ff 0%, #f8fafc 55%, #e0f2fe 100%)",
        "ink": "#0f172a",
    },
    "electrician": {
        "sector_key": "electrician",
        "accent": "#0284c7",
        "accent_dark": "#0369a1",
        "accent_soft": "#e0f2fe",
        "hero_bg": "linear-gradient(135deg, #f0f9ff 0%, #f8fafc 55%, #fef9c3 100%)",
        "ink": "#0f172a",
    },
    "roofing": {
        "sector_key": "roofing",
        "accent": "#334155",
        "accent_dark": "#1e293b",
        "accent_soft": "#e2e8f0",
        "hero_bg": "linear-gradient(135deg, #f1f5f9 0%, #f8fafc 55%, #e2e8f0 100%)",
        "ink": "#0f172a",
    },
    "hospitality": {
        "sector_key": "hospitality",
        "accent": "#c2410c",
        "accent_dark": "#9a3412",
        "accent_soft": "#ffedd5",
        "hero_bg": "linear-gradient(135deg, #fff7ed 0%, #fafaf9 55%, #fef3c7 100%)",
        "ink": "#1c1917",
    },
    "local service": {
        "sector_key": "local-service",
        "accent": "#4f46e5",
        "accent_dark": "#4338ca",
        "accent_soft": "#e0e7ff",
        "hero_bg": "linear-gradient(135deg, #eef2ff 0%, #f8fafc 55%, #f5f3ff 100%)",
        "ink": "#0f172a",
    },
}


DEFAULT_PAIN_POINTS: List[str] = [
    "No clear conversion path for visitors",
    "Weak proof of trust for first-time buyers",
    "Manual follow-up likely depends on phone calls or inbox memory",
]

DEFAULT_PAIN_POINTS_ES: List[str] = [
    "Falta un camino claro de conversión para los visitantes",
    "Poca prueba social visible para clientes que visitan por primera vez",
    "El seguimiento depende de llamadas sueltas o revisar la bandeja manualmente",
]
