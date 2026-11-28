# K and its upstream (OpenJarvis)

K is built on [OpenJarvis](https://github.com/open-jarvis/OpenJarvis), a
local-first personal AI framework from Stanford. This repository started as a
copy of OpenJarvis `main` at commit `8b07c88` (Nov 2026), with upstream git
history kept.

## License

OpenJarvis is licensed under the Apache License 2.0. The original
[`LICENSE`](../../LICENSE) file is kept unchanged. K's own changes are released
under the same license unless stated otherwise. When modifying upstream files,
keep existing copyright and license notices.

## Tracking upstream

Add OpenJarvis as a git remote so upstream fixes can be pulled in:

```bash
git remote add upstream https://github.com/open-jarvis/OpenJarvis.git
git fetch upstream
git merge upstream/main   # or rebase K's branch onto it
```

Keep K-specific code in clearly named modules (for example under
`src/openjarvis/` with a `k_` prefix, or a separate `src/k/` package) so that
upstream merges stay easy.
