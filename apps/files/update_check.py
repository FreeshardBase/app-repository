# factory-sandbox#432: update_check.py für den späteren Store-Eintrag apps/files/ (add-app Phase 4 Schritt 3).
# Nicht im App-Paket-ZIP; der Store-PR legt die Datei unter apps/files/ ab.
# factory-sandbox#533: Releases kommen aus FreeshardBase/files (ab files-v1.3.1). Deren Workflow
# (.github/workflows/files-release.yml) taggt das Image als ghcr.io/freeshardbase/files:X.Y.Z;
# der Store-Eintrag pinnt per @sha256: (Abgleich add-app-abgleich.md, P3.8). Voraussetzung: Paket öffentlich
# (RELEASING.md Abschnitt 2), sonst scheitert der token-lose GHCR-Abruf.
from update.update_lib import latest_ghcr_tag


def check(current_version: str) -> dict:
    # Nur stabile X.Y.Z (kein latest, keine Vorabversion, kein v-Präfix).
    version = latest_ghcr_tag("freeshardbase/files", filter_regex=r"^\d+\.\d+\.\d+$")
    return {
        "latest_version": version,
        # factory-sandbox#436 AC3: keine Release-Notes-URL (entschieden, als factory-sandbox noch Release-Ort war).
        # Optional laut app-repository agents.md; update/update.py liest payload.get("release_notes_url").
        # [offen] in ideas/files-release/store-texte.md, Entscheidung im Store-PR-Review.
        "release_notes_url": None,
        "release_body": None,
        "upstream_compose_url": None,
    }
