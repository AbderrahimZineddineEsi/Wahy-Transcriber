"""Writes fatwa_farm_kaggle.ipynb: two cells, the settings (notebook_cells.SETTINGS defaults) and the runner, which
clones this repo (branch youtube-fatwas) and runs notebook_main.py. What the notebook does lives in notebook_main.py,
so a code change needs no new import into Kaggle: paste a new settings cell into the same notebook and run it.

    python make_notebook.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from notebook_cells import notebook  # noqa: E402

nb = notebook()
for cell in nb["cells"]:                     # each cell must at least compile
    compile(cell["source"], "<cell>", "exec")
out = Path(__file__).with_name("fatwa_farm_kaggle.ipynb")
out.write_text(json.dumps(nb, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print("written", out, len(nb["cells"]), "cells")
