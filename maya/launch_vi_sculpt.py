"""Drag this file into a Maya viewport, or call launch() in the Script Editor."""
import sys
from pathlib import Path


def launch():
    root = Path(__file__).resolve().parent
    loaded = sys.modules.get("visculpt_maya")
    if loaded is not None and Path(loaded.__file__).resolve().parent != root / "visculpt_maya":
        raise RuntimeError("Another ViSculpt Maya is loaded. Restart Maya to change versions.")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import visculpt_maya
    return visculpt_maya.show()


def onMayaDroppedPythonFile(*args, **kwargs):
    return launch()


if __name__ == "__main__":
    launch()
