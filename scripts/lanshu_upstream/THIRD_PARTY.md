# Third-party components

The templates, style kits and core are from
[lanshu-create-ai-presenter-video at `03efc604d3672c59537918101ca95b2dd1afe13a`](https://github.com/cclank/lanshu-create-ai-presenter-video/tree/03efc604d3672c59537918101ca95b2dd1afe13a/explainer)
under the included MIT license. The acquisition integration supplies its own scene actions, caption emphasis,
synchronized audio and covers. The installer obtains the pinned dependencies once. Render projects copy those
dependencies into local assets and do not download fonts or scripts per job.

| Component | How it is used | License |
| --- | --- | --- |
| Noto Serif SC (one-glyph subset, `kits/v3-notebook/fix-56de.woff2`) | bundled: replaces ZCOOL XiaoWei's 回 | [SIL Open Font License 1.1](kits/v3-notebook/OFL-noto-serif-sc.txt) |
| Google Fonts families (Noto Sans/Serif SC, ZCOOL XiaoWei, ZCOOL KuaiLe, Long Cang, Caveat, Bangers, Archivo, Instrument Serif, JetBrains Mono, IBM Plex Mono, Geist, …) | local Fontsource assets selected by style | license included in each package |
| Smiley Sans 得意黑 (`@chinese-fonts/dyh@3.0.0`) | local font subsets | SIL Open Font License 1.1 |
| GSAP 3.14.2 | local animation runtime for the DOM styles | GSAP standard license |
| three.js r181 (0.181.2) + addons | local runtime for the cinematic and clay styles | MIT |
| HyperFrames 0.8.81 | pinned binary for composition checks and renders | see the HyperFrames project |

The procedural textures (`grain.svg`, `paper-grain.svg`, `kits/v8-chalkboard/chalk-mask.png`) came from the
upstream style kits. The acquisition integration synthesizes its own background track and sound cues.
