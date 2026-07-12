"""Inline SVG icon set — the site's ONLY pictograms (no emojis, ever).

Minimal stroke icons (Lucide-style): 24-unit viewBox, stroke=currentColor,
no fill — they inherit text colour and read as engineered UI, not chat.
Used by web/build.py and web/catalog-explorer/render.py; the authored
deep-dive page embeds the same markup. Attributes are single-quoted so the
markup can sit inside double-quoted JS strings.
"""

from __future__ import annotations

ICON_PATHS: dict[str, str] = {
    "file-text": "<path d='M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z'/><path d='M14 2v6h6'/><path d='M8 13h8M8 17h5'/>",
    "mic": "<rect x='9' y='2' width='6' height='11' rx='3'/><path d='M5 10v1a7 7 0 0 0 14 0v-1'/><path d='M12 18v4'/>",
    "mail": "<rect x='3' y='5' width='18' height='14' rx='2'/><path d='m3 7 9 6 9-6'/>",
    "map": "<path d='M9 4 3 6v14l6-2 6 2 6-2V4l-6 2z'/><path d='M9 4v14M15 6v14'/>",
    "network": "<rect x='9' y='2' width='6' height='5' rx='1'/><rect x='2' y='17' width='6' height='5' rx='1'/><rect x='16' y='17' width='6' height='5' rx='1'/><path d='M12 7v5M12 12H5v5M12 12h7v5'/>",
    "target": "<circle cx='12' cy='12' r='9'/><circle cx='12' cy='12' r='4.5'/><circle cx='12' cy='12' r='.5'/>",
    "edit": "<path d='M12 20h9'/><path d='M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z'/>",
    "database": "<ellipse cx='12' cy='5' rx='8' ry='3'/><path d='M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5'/><path d='M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3'/>",
    "layers": "<path d='m12 2 9 5-9 5-9-5z'/><path d='m3 12 9 5 9-5'/><path d='m3 17 9 5 9-5'/>",
    "chart": "<path d='M3 3v18h18'/><path d='M8 17v-5M13 17V8M18 17v-7'/>",
    "compass": "<circle cx='12' cy='12' r='9'/><path d='m15 9-2 6-4 2 2-6z'/>",
    "lock": "<rect x='4' y='11' width='16' height='10' rx='2'/><path d='M8 11V7a4 4 0 0 1 8 0v4'/>",
    "help": "<circle cx='12' cy='12' r='9'/><path d='M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.8.4-1 .9-1 1.7'/><path d='M12 17h.01'/>",
    "check-circle": "<circle cx='12' cy='12' r='9'/><path d='m8.5 12.5 2.5 2.5 4.5-5'/>",
    "search": "<circle cx='11' cy='11' r='7'/><path d='m20 20-4-4'/>",
    "download": "<path d='M12 3v10'/><path d='m7 9 5 5 5-5'/><path d='M4 20h16'/>",
    "cpu": "<rect x='5' y='5' width='14' height='14' rx='2'/><rect x='10' y='10' width='4' height='4'/><path d='M12 2v3M12 19v3M2 12h3M19 12h3'/>",
    "gear": "<circle cx='12' cy='12' r='3'/><path d='M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.2 2.2M16.9 16.9l2.2 2.2M4.9 19.1l2.2-2.2M16.9 7.1l2.2-2.2'/>",
    "id-card": "<rect x='3' y='5' width='18' height='14' rx='2'/><circle cx='9' cy='11' r='2'/><path d='M6 16c.5-1.5 1.8-2 3-2s2.5.5 3 2'/><path d='M15 9h4M15 13h4'/>",
    "folder": "<path d='M3 6a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z'/>",
    "scale": "<path d='M12 3v18M8 21h8M4 7h16'/><path d='m6 7-3 6a3 3 0 0 0 6 0zM18 7l-3 6a3 3 0 0 0 6 0z'/>",
    "shuffle": "<path d='M3 6h4l10 12h4M3 18h4l3-3.6M14 9.6 17 6h4'/><path d='m18 3 3 3-3 3M18 15l3 3-3 3'/>",
    "link": "<path d='M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1.5 1.5'/><path d='M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7L12.5 19'/>",
    "cloud": "<path d='M17.5 18h-11a4 4 0 0 1-.4-8A6 6 0 0 1 17.7 8.3 4.5 4.5 0 0 1 17.5 18z'/>",
    "chat": "<path d='M21 11.5a8.5 8.5 0 0 1-8.5 8.5H3l2.2-3.3A8.5 8.5 0 1 1 21 11.5z'/>",
    "shield": "<path d='M12 2 4 5v6c0 5 3.4 9.4 8 11 4.6-1.6 8-6 8-11V5z'/>",
    "alert": "<path d='M10.3 3.8 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.8a2 2 0 0 0-3.4 0z'/><path d='M12 9v4M12 17h.01'/>",
    "star": "<path d='m12 3 2.7 5.6 6.3.9-4.5 4.4 1 6.1-5.5-2.9-5.5 2.9 1-6.1L3 9.5l6.3-.9z'/>",
    "arrow-up": "<path d='M12 19V5M5 12l7-7 7 7'/>",
}


def icon(name: str, size: int = 15, cls: str = "") -> str:
    """One inline SVG icon. Vertically centred against adjacent text."""
    body = ICON_PATHS[name]
    c = f" class='{cls}'" if cls else ""
    return (f"<svg{c} width='{size}' height='{size}' viewBox='0 0 24 24' fill='none' "
            f"stroke='currentColor' stroke-width='2' stroke-linecap='round' "
            f"stroke-linejoin='round' style='vertical-align:-2px'>{body}</svg>")
