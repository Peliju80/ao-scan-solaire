"""Génère les variantes du logo AO-SCAN à partir du fichier SOURCE fourni par le propriétaire (aucun redessin) — 21/09/2026.

    python scripts/generer_icones.py            # lit src/ao_app/web/static/logo/ao-scan-source.png, écrit les variantes
                                                # (outil de développement : nécessite Pillow ; les variantes générées sont versionnées)

Traitements strictement techniques (proportions conservées, aucune retouche artistique) :
1. fond quasi blanc de la source → transparent (distance au fond, bords anti-aliasés « dé-mélangés » pour éviter le halo clair) ;
2. recadrage sur le symbole + marge ;
3. mises à l'échelle (LANCZOS) : logo de navigation, favicons PNG 16/32/48, Apple touch 180, 192, 512, ICO multi-résolutions
   (16, 24, 32, 48, 64, 128, 256) pour le navigateur et pour le raccourci Windows (assets/windows/ao-scan.ico).
Les petites tailles sont rendues sur un canevas carré où le symbole occupe presque toute la largeur (lisibilité), les grandes avec 8 % de marge.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from PIL import Image

RACINE = Path(__file__).resolve().parents[1]
DOSSIER = RACINE / "src" / "ao_app" / "web" / "static" / "logo"
SOURCE = DOSSIER / "ao-scan-source.png"
ICO_WINDOWS = RACINE / "assets" / "windows" / "ao-scan.ico"
FOND = (250, 250, 250)          # fond de la source (mesuré aux coins : 249-251)
BRUIT = 8                       # distance ≤ BRUIT = fond (grain du PNG source), totalement transparent
SEUIL = 48                      # distance ≥ SEUIL = pixel totalement opaque ; entre les deux : bord anti-aliasé


def detourer(im: Image.Image) -> Image.Image:
    """Fond uni quasi blanc → alpha, couleurs des bords dé-mélangées (c = (c_obs - fond·(1-a)) / a)."""
    src = im.convert("RGB")
    out = Image.new("RGBA", src.size)
    px, po = src.load(), out.load()
    for y in range(src.height):
        for x in range(src.width):
            r, g, b = px[x, y]
            d = max(abs(r - FOND[0]), abs(g - FOND[1]), abs(b - FOND[2]))
            a = 0 if d <= BRUIT else min(255, (d - BRUIT) * 255 // (SEUIL - BRUIT))
            if a == 0:
                po[x, y] = (0, 0, 0, 0)
            elif a == 255:
                po[x, y] = (r, g, b, 255)
            else:
                f = a / 255.0
                po[x, y] = (max(0, min(255, round((r - FOND[0] * (1 - f)) / f))), max(0, min(255, round((g - FOND[1] * (1 - f)) / f))),
                            max(0, min(255, round((b - FOND[2] * (1 - f)) / f))), a)
    return out


def recadrer(im: Image.Image, marge_pct: float = 0.03) -> Image.Image:
    bbox = im.getchannel("A").point(lambda v: 255 if v > 16 else 0).getbbox()
    x0, y0, x1, y1 = bbox
    mx, my = int((x1 - x0) * marge_pct), int((y1 - y0) * marge_pct)
    return im.crop((max(0, x0 - mx), max(0, y0 - my), min(im.width, x1 + mx), min(im.height, y1 + my)))


def carre(logo: Image.Image, taille: int, marge_pct: float) -> Image.Image:
    """Canevas carré transparent, logo centré à l'échelle (proportions conservées)."""
    utile = taille * (1 - 2 * marge_pct)
    ratio = min(utile / logo.width, utile / logo.height)
    w, h = max(1, round(logo.width * ratio)), max(1, round(logo.height * ratio))
    petit = logo.resize((w, h), Image.LANCZOS)
    fond = Image.new("RGBA", (taille, taille), (0, 0, 0, 0))
    fond.paste(petit, ((taille - w) // 2, (taille - h) // 2), petit)
    return fond


def generer() -> dict[str, tuple[int, int]]:
    logo = recadrer(detourer(Image.open(SOURCE)))
    produits: dict[str, tuple[int, int]] = {}

    def ecrire(nom: str, im: Image.Image) -> None:
        im.save(DOSSIER / nom, optimize=True)
        produits[nom] = im.size

    ecrire("ao-scan.png", logo.resize((512, round(logo.height * 512 / logo.width)), Image.LANCZOS))     # logo général (usage futur)
    hauteur_nav = 112                                                                     # affiché à 28 px (écrans HiDPI ×4)
    ecrire("ao-scan-nav.png", logo.resize((round(logo.width * hauteur_nav / logo.height), hauteur_nav), Image.LANCZOS))
    for taille, marge in ((16, 0.0), (32, 0.02), (48, 0.04)):
        ecrire(f"favicon-{taille}.png", carre(logo, taille, marge))
    ecrire("apple-touch-icon-180.png", carre(logo, 180, 0.08))
    ecrire("icon-192.png", carre(logo, 192, 0.08))
    ecrire("icon-512.png", carre(logo, 512, 0.08))
    tailles_ico = (16, 24, 32, 48, 64, 128, 256)
    images_ico = [carre(logo, t, 0.0 if t <= 24 else (0.03 if t <= 48 else 0.06)) for t in tailles_ico]
    base = images_ico[-1]
    base.save(DOSSIER / "favicon.ico", format="ICO", sizes=[(t, t) for t in tailles_ico], append_images=images_ico[:-1])
    produits["favicon.ico"] = tuple(tailles_ico)  # type: ignore[assignment]
    ICO_WINDOWS.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(DOSSIER / "favicon.ico", ICO_WINDOWS)
    return produits


if __name__ == "__main__":
    for nom, taille in generer().items():
        print(f"{nom:28s} {taille}")
    print("ICO Windows :", ICO_WINDOWS.relative_to(RACINE))
