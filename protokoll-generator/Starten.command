#!/bin/bash
# Doppelklick im Finder startet den Zählerjagd Protokollgenerator
cd "$(dirname "$0")"
if ! python3 -c "import reportlab" 2>/dev/null; then
  echo "Installiere reportlab (einmalig) …"
  python3 -m pip install --user reportlab 2>/dev/null \
    || python3 -m pip install --user --break-system-packages reportlab
fi
python3 protokollgenerator.py
