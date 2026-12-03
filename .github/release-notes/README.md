# 本版更新说明

每次发版前，在本目录新建 `<版本>.md`（例如 `0.1.1.md`，版本号与
`desktop/src-tauri/tauri.conf.json` 的 `version` 一致），写给普通用户看的几行中文更新说明，
一行一条。

- 这份文字原样写进 `latest.json` 的 `notes`，应用内「关于 → 更新」把每个非空行显示成一条；
  行首的 `- `、`* `、`• ` 会被去掉。不要写标题、链接或注释。
- Release 页面正文是「本版更新」加 `.github/release-template.md` 的安装须知。
- 推 `v<版本>` 标签时，若该文件不存在或为空，发布流水线在构建前失败
  （`packaging/windows/release_artifacts.py check`）。
