# App archive

Every file is named `<id>.pyxapp`, matching the ID in `examples.yml` and
`images/<id>.gif`. Filenames and public playback URLs contain no attributes.
`examples.yml` owns the project text and links; `manifest.yml` owns playback
attributes and preservation records.

| Manifest field | Meaning |
| --- | --- |
| `controls` | `desktop`, `touch`, or `gamepad`; a virtual controller is enabled only for `gamepad` |
| `controls_reviewed`, `controls_review` | Code-review state and source evidence for normal play, menus, and retry |
| `browser.runtime`, `browser.packages` | Runtime version and extra packages used in the browser check |
| `browser.status`, `browser.sha256`, `browser.frames` | Startup result and the archive bytes it tested |
| `external_mobile` | Mobile support of an external Play page, which may provide controls absent from the archive |
| `source_packages` | Packages declared by the original player, retained as provenance; playback uses `browser.packages` |
| `source_url`, `method`, hashes, time, size, startup | Provenance and integrity information |

Mobile labels for the shared player derive from `controls`; labels for external
Play pages derive from `external_mobile`. Do not duplicate these flags in
`examples.yml`. A newly collected file is unreviewed until its code is checked;
it cannot be published through the shared player merely because it was saved.

`manifest.yml` records every gallery ID, including unresolved entries. For stored
apps it records the source URL, collection time, SHA-256, size, startup script,
and collection method:

- `download`: an original `.pyxapp` downloaded from its public URL.
- `embedded-pyxapp`: the original bytes decoded from an HTML export.
- `public-player-pyxapp`: the original app read through a site's anonymous player.
  Transient player URLs and session identifiers are never saved in the manifest.
- `repository-pyxapp`: an existing `.pyxapp` inside a public repository snapshot.
- `source-package`: a package made from a public repository snapshot. The source
  snapshot hash, commit (when provided by GitHub), and startup path are recorded.
  Repository symlinks are omitted and listed for review.
- `inline-source`: a package made from a page's inline `<pyxel-run>` script and
  statically named local resources. The script hash is recorded.
- `standalone-source`: a package made from a directly published Python script
  and statically named local resources, when a repository snapshot is unavailable.

Converted apps preserve the original source and resources. The generated
`__archive_start__.py` sets the working directory and import paths; `source_startup`
identifies the original entrypoint. Collection never runs downloaded code.
Original distributed apps are preserved byte for byte. ZIP checksums,
paths, and startup targets are checked.

`browser` records the tested runtime version, extra packages, archive hash, and
startup result. `started` means the app drew frames in the selected runtime; it
does not establish a full playthrough or behavior on a physical phone. Failed,
page-dependent, and native/backend-dependent apps remain archived without being
advertised as standalone browser games.

The build publishes only archives referenced by canonical local Play URLs, such
as `https://kitao.dev/pyxel/user-examples/play/?app=123`. This URL remains stable
when a control classification changes. The build validates the ID,
controls, startup check, size, and hash before replacing `dist/`.
The shared page uses the standard `<pyxel-play>` element and an existing runtime
at `kitao.dev/pyxel/<version>/`; it enables the virtual gamepad only when
`controls` is `gamepad`.
No individual HTML pages are generated. The provenance manifest is not published.
App files load directly from kitao.dev. Optional packages and older Pyodide
runtimes retain the dependency URLs used by the existing Pyxel releases.

From the repository root, with the Python dependencies installed:

```sh
# Verify all saved files against the manifest, without network access.
python3 scripts/archive_apps.py --check

# Collect unresolved entries; saved apps are never overwritten.
python3 scripts/archive_apps.py

# Retry particular gallery entries.
python3 scripts/archive_apps.py --ids 1 2 3

# Supply a verified source path when automatic selection is ambiguous.
python3 scripts/archive_apps.py --ids 1 --source-url https://github.com/author/repo/blob/main/game.py
```

Collection follows public Play and project links, Pyxel launcher URLs, HTML
exports, and player iframes. It also checks linked GitHub repositories for
existing packages or an unambiguous Python startup script. Login-only downloads,
oversized archives, ambiguous startup scripts, and inaccessible sources remain
unresolved rather than guessing. No authentication is used.
