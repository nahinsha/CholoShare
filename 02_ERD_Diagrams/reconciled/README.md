# Stage 1 ERD reconciliation copies

The seven original PNG files in the parent directory are preserved unchanged. Each SVG in
this directory embeds its corresponding original PNG and adds a visible reconciliation
panel. The panel records the corrected reading against the Stage 1 schema and closure; it
is part of the diagram copy, not a change to an authority document.

Regenerate the copies with:

```powershell
.\venv\Scripts\python.exe backend\tools\reconcile_erds.py
```

The reconciled copies cover the corrected Pool context key, the required composite target
keys, the split paid/resolved/decided column references, and the approved typed Admin audit
incident references and delete behavior.
