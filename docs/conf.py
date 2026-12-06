"""Sphinx configuration for EVDSChat documentation on Read the Docs."""

from __future__ import annotations

from pathlib import Path
import tomllib

_pyproject = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))

project = "EVDSChat"
author = "Sermet Pekin"
copyright = "2026, Sermet Pekin"
release = str(_pyproject["project"]["version"])

extensions = [
    "myst_parser",
    "sphinx_copybutton",
    "sphinx_design",
]

myst_enable_extensions = [
    "colon_fence",
    "deflist",
    "fieldlist",
    "tasklist",
    "attrs_inline",
    "attrs_block",
]
myst_heading_anchors = 3

source_suffix = {
    ".md": "markdown",
}
master_doc = "index"

exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

# -- HTML output (Furo theme matched to EVDSChat's teal & slate palette) --

html_theme = "furo"
html_title = "EVDSChat"
html_static_path = ["_static"]
html_css_files = [
    "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap",
    "custom.css",
]
html_logo = "_static/logo.svg"
html_favicon = "_static/logo.svg"

html_theme_options = {
    "sidebar_hide_name": False,
    "navigation_with_keys": True,
    "top_of_page_buttons": ["view", "edit"],
    "source_repository": "https://github.com/SermetPekin/evdschat/",
    "source_branch": "main",
    "source_directory": "docs/",
    "light_css_variables": {
        "color-brand-primary": "#0F766E",
        "color-brand-content": "#0F766E",
        "color-background-primary": "#FFFFFF",
        "color-background-secondary": "#F4F7F7",
        "color-background-border": "#DCE4E5",
        "color-foreground-primary": "#132022",
        "color-foreground-secondary": "#47595C",
        "color-foreground-muted": "#647477",
        "color-code-background": "#F4F7F7",
        "color-code-foreground": "#1E3A3D",
        "font-stack": "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
        "font-stack--monospace": "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace",
    },
    "dark_css_variables": {
        "color-brand-primary": "#14B8A6",
        "color-brand-content": "#5EEAD4",
        "color-background-primary": "#0C1214",
        "color-background-secondary": "#141E21",
        "color-background-border": "#243438",
        "color-foreground-primary": "#E6EFEF",
        "color-foreground-secondary": "#A9BCBF",
        "color-foreground-muted": "#8DA1A5",
        "color-code-background": "#141E21",
        "color-code-foreground": "#C8DCDC",
    },
    "footer_icons": [
        {
            "name": "GitHub",
            "url": "https://github.com/SermetPekin/evdschat",
            "html": (
                '<svg stroke="currentColor" fill="currentColor" stroke-width="0" viewBox="0 0 16 16">'
                '<path fill-rule="evenodd" d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 '
                '0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 '
                '1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 '
                '0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 '
                '1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 '
                '3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0 0 16 8c0-4.42-3.58-8-8-8z"></path>'
                "</svg>"
            ),
            "class": "",
        },
    ],
}

copybutton_prompt_text = r">>> |\.\.\. |\$ "
copybutton_prompt_is_regexp = True
