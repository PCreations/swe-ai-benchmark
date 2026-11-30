# PR #5998: Add auto-linker for patterns in notes (#5998)
Merged 2023-11-01; Python app lines changed: 207; app lines: 578

## PR description
This implements a long-awaited (at least by me!) feature, which automatically adds links around specific text patterns. It works for notes, both in markdown (w/ preview) and TinyMCE (no preview, unfortunately).

The only problem I noticed so far is that if we use a super-generic regex, e.g. `(\d+)`, the markdown parser gets stuck in an infinite loop. I'm convinced this is probably a bug in the `markdown` package, but given this is an admin-only feature, I reckon the risk of abuse/accidents is minimal.

<img width="850" alt="image" src="https://github.com/indico/indico/assets/2699/92c0a8c6-318c-4281-a831-f2d030364bd7">

<img width="1099" alt="image" src="https://github.com/indico/indico/assets/2699/01ff06a6-d1dd-432a-8008-a126a702f868">


## Screening notes
Need: Admins want to define regex-to-URL rules so matching patterns in minutes/notes are automatically turned into links.
Interface a test would need: ['/admin/autolinker/', '/api/autolinker-rules', 'autolinker_settings.rules ({regex,url})', 'util.string autolinker function']
