# Sample macros

These JSON files are **templates** showing the UIAAnchor macro structure and common workflows. They target generic demo controls (`DemoApp`), so anchors/coordinates will not match your real applications until you record your own macro or edit the steps in the GUI.

Review any imported macro before replaying it (a macro is a sequence of mouse/keyboard actions).

## Included templates

| File | Purpose | Demonstrates |
|------|---------|--------------|
| `search-demo.json` | Click a search field, type `UIAAnchor`, press Enter | UIA edit anchor, typing buffer, `press_key` |
| `profile-form-demo.json` | Fill name/notes fields and click Save | Multiple clicks, `type_text`, safe non-password form fields |
| `ocr-fallback-demo.json` | Click a Submit button with OCR metadata | `ocr_text` / `ocr_bbox` fallback when UIA cannot find the control |
| `data-driven-csv-demo.json` | Load `customers-sample.csv`, loop rows, branch with `If/Else`, type templated text | Schema v2 `load_table`, `for_each_row`, `if`, `${row.name}`, `target_description` |

No sample contains password inputs or API keys.

## Import in the GUI

1. Open the macro manager:
   ```bash
   uia-anchor gui
   ```
2. Click **Import JSON** and select one of the files above.
3. Select the macro, inspect/edit steps if needed (double-click a step), then use **Dry Run** first.

## Import with the CLI

```bash
uia-anchor --store ./my-macros.json import samples/search-demo.json
uia-anchor --store ./my-macros.json list
uia-anchor --store ./my-macros.json validate search-demo
uia-anchor --store ./my-macros.json replay search-demo --dry-run
```

## Create your own samples

Record a real workflow in the GUI, then click **Export JSON** (single selected macro) and save the file here or share it with others. Keep sensitive data out of shared macros; UIAAnchor automatically skips password fields, but you should still review exported JSON.
