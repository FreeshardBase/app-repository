from update.update_lib import latest_github_release


def check(current_version: str) -> dict:
    # Releases are tagged bare X.Y.Z (no `v`). The compose template pins the
    # `-slim` image variant (no bundled Chromium), so its tag is
    # `<version>-slim`; the version bumper's substring replace of `<version>`
    # carries the suffix along.
    rel = latest_github_release("silverbulletmd/silverbullet", filter_regex=r"^\d+\.\d+\.\d+$")
    return {
        "latest_version": rel["tag_name"],
        "release_notes_url": rel["html_url"],
        "release_body": rel["body"],
    }
