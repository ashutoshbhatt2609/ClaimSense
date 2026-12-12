"""Make a folder ready for free static hosting of the pitch deck (GitHub Pages, Render static site, Netlify).

    python -m addons.deploy.build_pitch_site

Reads ../claimsense-pitch (left as it is) and writes ../claimsense-pitch/site:
    index.html   the updated deck (index-v2.html), so the site's home page is the new version
    v1.html      the original deck
    .nojekyll    tells GitHub Pages to serve the files as they are
Run python -m addons.build_pitch first if you want fresh numbers in the deck.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

PITCH = Path(__file__).resolve().parents[3] / "claimsense-pitch"


def main() -> int:
    v2, v1 = PITCH / "index-v2.html", PITCH / "index.html"
    if not v2.exists():
        print(f"{v2} not found. Run: python -m addons.build_pitch")
        return 1
    site = PITCH / "site"
    site.mkdir(exist_ok=True)
    shutil.copyfile(v2, site / "index.html")
    if v1.exists():
        shutil.copyfile(v1, site / "v1.html")
    (site / ".nojekyll").write_text("", encoding="utf-8")
    print(f"Wrote {site} (index.html = updated deck, v1.html = original). Upload this folder as the site.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
