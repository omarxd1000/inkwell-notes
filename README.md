# Inkwell Notes

Lightweight local Markdown vault viewer and editor. Python stdlib backend, single-file web frontend.

## Features

- File tree with create, rename, and delete for notes and folders
- Wikilinks (`[[Note]]`, `[[Note#Heading|Alias]]`) with autocomplete
- Live preview, callouts, checklists, images, and tags
- Backlinks, outline panel, full-text search, and graph view
- Daily notes, quick switcher, tabs, and Markdown export
- Dark and light themes

## Requirements

- Python 3.10+
- Any modern browser (no npm, no pip packages)

## Run

```bash
python3 server.py
```

By default it binds to `http://127.0.0.1:8787` (or the next free port) and prints `INKWELL_URL=http://127.0.0.1:<port>`.

Override port:

```bash
python3 server.py --port=9000
```

Or use the launcher script (starts the server in the background and opens Brave in app mode or your default browser):

```bash
./launch.sh
```

## Config

Settings are stored in `config.json` (ignored by git). Copy `config.example.json` if you want to set defaults manually:

```json
{
  "vault": "~/Notes",
  "theme": "dark",
  "fontSize": 15,
  "editorMode": "split",
  "starred": [],
  "recent": [],
  "showLineNumbers": false,
  "spellcheck": true
}
```

You can also change the vault path, theme, and editor font size from the settings modal in the UI.

## Shortcuts

- `Ctrl+P` — Quick switcher
- `Ctrl+N` — New note
- `Ctrl+S` — Save note
- `[[` — Wikilink autocomplete

## License

MIT
