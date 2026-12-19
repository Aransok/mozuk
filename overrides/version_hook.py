# SPDX-License-Identifier: AGPL-3.0-or-later
"""mkdocs hook: the footer copyright shows extra.version, so the site version lives in one place (mkdocs.yml extra)."""


def on_config(config):
    config["copyright"] = config["copyright"].replace("{version}", config["extra"]["version"])
    return config
