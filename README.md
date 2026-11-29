# Pyxel User Examples

A collection of games, tools, and other projects made with
[Pyxel](https://github.com/kitao/pyxel).

[Browse the gallery](https://kitao.dev/pyxel/user-examples/) or
[submit a project](https://github.com/kitao/pyxel/discussions/new?category=user-examples).

## Development

Use Python 3.10 or newer, Node.js 24 or newer, and Google Chrome. From the
repository root, set up the Python environment and install the dependencies:

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
npm ci
npx playwright install webkit
```

Activate `.venv` in each new shell before running the commands below. On Linux,
use `npx playwright install --with-deps webkit` to install system dependencies too.

- `npm run dev`: preview the gallery at <http://localhost:4184/pyxel/user-examples/>.
- `npm run check`: run the script and browser tests, including all gallery previews.
- `npm run deploy:check`: run the checks and a deployment dry run without publishing.

Edit `examples.yml` and the matching `images/<id>.gif` to update a project.
Set `play` to the shared player for a verified archived app, or to a working
browser game or its playable project page. Set `site` to the
most informative project page. It can share the play URL.
The build replaces `dist/`; edit the sources, not the generated files.

The [app archive](apps/README.md) stores packages as `apps/<id>.pyxapp`.
All playback attributes belong in `apps/manifest.yml`: controls, runtime version,
packages, and verification results. Mobile labels and virtual-gamepad settings
derive from that data; filenames contain only IDs. The build publishes only apps
referenced by local Play links, using one shared page (`play/?app=<id>`) and the
existing versioned Pyxel runtime. Run `python3 scripts/archive_apps.py --check`
to verify the archive.
