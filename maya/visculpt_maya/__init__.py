"""Fixed-topology Maya tools. Importing the package never edits a scene."""

__version__ = "0.2.0"


def show():
    """Open the interactive panel from Maya's Python interpreter."""
    from .panel import show as open_panel
    return open_panel()
