"""Doble clic para abrir la consola sin ventana negra de consola (usa pythonw). Ver desktop.py."""
import os
import sys

here = os.path.dirname(os.path.abspath(__file__))
os.chdir(here)
sys.path.insert(0, here)

from desktop import main  # noqa: E402

sys.exit(main())
