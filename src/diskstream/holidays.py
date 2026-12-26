"""Seasonal header art and decorative colors. Disk and warning colors stay unchanged."""

from typing import NamedTuple

from .i18n import tr


def theme_names():
    return {"neon": tr("Неон"), "christmas": tr("Рождество"), "new-year": tr("Новый год")}


def greeting(theme):
    return {"christmas": tr("С Рождеством!"), "new-year": tr("С Новым годом!")}.get(theme, "")


class Palette(NamedTuple):
    window: str
    button: str
    border: str
    hover: str
    accent: str
    selection: str
    progress: str
    editor: str
    focus: str


PALETTES = {
    "neon": Palette("#090e20", "#171b3b", "#485683", "#302358", "#c493ff", "#24f4dc", "#6440b5", "#101923", "#16ffe6"),
    "christmas": Palette("#071e1c", "#103630", "#47776a", "#503046", "#ffd67b", "#66f1c0", "#166752", "#0c2927", "#ffd67b"),
    "new-year": Palette("#100e2b", "#25204c", "#62589b", "#39306f", "#ffcb79", "#8eeaff", "#5542a0", "#181937", "#91eaff"),
}


def stylesheet(css, theme):
    for default, color in zip(PALETTES["neon"], PALETTES[theme]):
        css = css.replace(default, color)
    return css


def ribbon(theme):
    if theme == "christmas":
        lights = ("#ff657b", "#ffd67b", "#66f1c0", "#fff4d4")
        art = '<path d="M0 1 Q50 13 100 1 Q150 13 200 1" stroke="#56a88c" fill="none"/>'
        for i, x in enumerate(range(10, 200, 15)):
            t = (x % 100) / 100
            y = 1 + 24 * t * (1 - t)
            color = lights[i % len(lights)]
            art += (f'<g transform="translate({x} {y}) rotate({18 if i % 2 else -18})">'
                    f'<circle cy="4" r="5" fill="{color}" opacity=".18"/>'
                    f'<ellipse cy="4" rx="2.2" ry="3.3" fill="{color}"/></g>')
    else:
        art = ""
        for i, x in enumerate(range(10, 200, 15)):
            if i % 2:
                art += f'<circle cx="{x}" cy="8" r="1.5" fill="#ffc875"/>'
            else:
                color = "#89ecff" if i % 4 else "#ffa4ee"
                art += f'<g transform="translate({x} 8)" stroke="{color}" stroke-width="1.4">'
                ray = "M0 0V-7M-2 -6L0 -4L2 -6" if i % 4 else "M0 -2V-5M0 -6V-7"
                for angle in range(0, 360, 60 if i % 4 else 36):
                    art += f'<path transform="rotate({angle})" d="{ray}" fill="none"/>'
                art += '</g>'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 16">{art}</svg>'.encode()
