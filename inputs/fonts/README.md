# PAL3 font input

`PAL3patch.conf` selects `freetype:C:/windows/fonts/simsun.ttc|0`, so the app only needs the SimSun collection. The build stages this single font and its source/hash metadata; the Wine prefix template supplies the baseline fonts used for safe conflict checks.

- File: `simsun.ttc` (SimSun / NSimSun, version 5.15)
- Source: Microsoft font service, https://fs.microsoft.com/fs/windows/fonts/2756728883
- Catalog: https://fs.microsoft.com/fs/windows/fontset-2017-04.json
- Size: 18,214,352 bytes
- SHA-256: `ca2a6662eb28f02e80bcde33f3dfdd8dbf7369feae36f326b3661e2d9f84f865`
- Licensing: copyright remains with the rightsholder; it is not covered by Wine LGPL.
