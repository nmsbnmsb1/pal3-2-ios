# zhangboyang / PAL3patch v5.1

预检从 ZBY 发布的 v5.1 发行包提取 `PAL3.dll`、`PAL3patch.dll`、`config.ini` 和 `PAL3patch.conf` 到 `.local/dependencies/pal3-support/`，并校验 SHA-256。构建时，这四个适配文件覆盖用户选定的游戏目录中的同名文件，并随 IPA 安装。 [上游源码](https://github.com/zhangboyang/PAL3patch/tree/v5.1) · [发行包](https://github.com/zhangboyang/PAL3patch/releases/tag/v5.1)

构建应用以下四项设置。安装时保留用户现有的 `PAL3patch.conf` 和 `config.ini`。

| 配置项 | v5.1 默认值 | 当前值 |
| --- | --- | --- |
| `showabout` | `1` | `0` |
| `uireplacefont_facename` | `default` | `freetype:C:/windows/fonts/simsun.ttc\|0` |
| `uireplacefont_bold` | `-1,-1,-1` | `1,1,1` |
| `loadplugins` | `1` | `2` |

v5.1 源码目录和发行包说明未列出明确的再分发授权。
