# 汐汐视频解析

> 基于 [Foolllll-J/astrbot_plugin_video_analysis](https://github.com/Foolllll-J/astrbot_plugin_video_analysis)（AGPL-3.0）修改

AstrBot 插件：自动识别并解析 **B站、抖音、小红书、贴吧、NGA、小黑盒** 的分享链接，把内容以媒体形式发送到群。

**支持 QQ 官方机器人**：能解析哔哩哔哩小程序分享卡片（这类卡片在 QQ 官方适配器下只给标题、不给链接，本插件用封面 OCR 反查定位视频）。

---

## 与原版的区别

本项目基于原作者 v1.7.2 修改，保留原版全部功能，并新增：

| 新增功能 | 说明 |
| --- | --- |
| **小黑盒解析**（新增） | 原版 v1.7.2 已移除该平台，本项目重新实现并维护。支持三种链接形态：标准路径 `xiaoheihe.cn/app/bbs/link/<id>`、分享短链 `xiaoheihe.cn/share/<id>`、卡片 jump_url（`link_id` 在查询参数里） |
| **哔哩哔哩小程序解析**（新增） | **支持 QQ 官方机器人**。该适配器收到小程序卡片时只有标题、没有 jump_url，本插件 OCR 封面图读出「UP 主名 + 播放量 + 粉丝数」，再去 B 站搜索精确定位视频 |
| **多图拼长图**（新增） | 多图帖自动竖向拼接成一张长图再发送，避免逐条刷屏。宽度和最大高度可配置 |
| **主播黑名单**（新增） | 指定 UID 的主播不解析，回复「该主播设置了不可解析视频喵~」 |

原版 v1.7.2 的 B站 / 抖音 / 小红书 / 贴吧 / NGA 解析能力完整保留。

---

## 安装

1. 下载本项目
2. 把整个 `astrbot_plugin_xixi_video` 文件夹放进 AstrBot 的 `plugins` 目录
3. 安装依赖：`pip install -r requirements.txt`
4. 确保已安装 **ffmpeg**（B站 DASH 视频合并需要）
5. 重启 AstrBot

### 依赖体积说明

`requirements.txt` 装了 **约 176MB** 的依赖，主要来自小程序 OCR 解析：

| 包 | 体积 | 用途 |
| --- | --- | --- |
| `onnxruntime` | 76 MB | OCR 推理引擎（自动安装） |
| `opencv-python` | 84 MB | 图像处理（自动安装） |
| `rapidocr_onnxruntime` | 16 MB | OCR 主体（**模型已内置**，无需联网下载）|

`requirements.txt` 里只声明了 `rapidocr_onnxruntime`，
上面两个由 pip 自动解析安装，不需要手动指定。

如果磁盘紧张或不需要小程序解析，可以跳过这三个包 —— 插件仍能正常工作，
只是哔哩哔哩小程序卡片会退回「纯标题搜索」，同名标题容易匹配错。

### 无头浏览器依赖

小黑盒解析和动态截图使用 **Playwright + Chromium**：

```bash
playwright install chromium
```

不装则小黑盒解析不可用，其他平台不受影响。

---

## 配置

### B站（`platform_parse.bilibili`）

| 配置项 | 说明 |
| --- | --- |
| `use_login` | 使用登录状态下载高清视频，需先 `/bili_login` 扫码 |
| `quality` | 下载清晰度（未登录最高 360P） |
| `blacklist_uids` | **不解析的主播 UID**，多个用逗号或换行分隔 |

黑名单示例：

```
3546795957291232
2060418999, 48455786
```

命中时回复「该主播设置了不可解析视频喵~」，不下载不出图。

### 小黑盒（`platform_parse.xiaoheihe`）

| 配置项 | 说明 | 默认 |
| --- | --- | --- |
| `cookie` | 可选。登录 xiaoheihe.cn 后复制，不填也能解析公开帖子 | 空 |
| `stitch_images` | 多图自动拼成长图 | 开 |
| `stitch_width` | 拼接宽度（像素） | 720 |
| `stitch_max_height` | 单张长图最大高度，超出拆成多张 | 12000 |

---

## 命令

| 命令 | 说明 |
| --- | --- |
| `/bili_login` | 扫码登录 B站（下载高清视频用） |
| `/bili_check` | 检查 B站登录状态 |

发送分享链接即可自动解析，无需命令。

---

## 许可

本项目沿用原版的 **AGPL-3.0** 许可证，完整文本见 [LICENSE](LICENSE)。

修改说明：

- 原名 `astrbot_plugin_video_analysis` → 现名 `astrbot_plugin_xixi_video`
- 新增小黑盒解析、多图拼接、小程序 OCR 反查、主播黑名单
- 前端展示名改为「汐汐视频解析」
- 版本号重置为 1.0.0（本项目独立版本线，与上游版本号不通用）

按 AGPL-3.0 要求，本修改版同样以 AGPL-3.0 开源。

---

## 致谢

原作者 [Foolllll-J](https://github.com/Foolllll-J) 的基础实现。

---

## 问题反馈

请在本仓库提交 [Issue](https://github.com/GuiXiJiangSuki/astrbot_plugin_xixi_video/issues)。
如果是原版就存在的问题，也可以到[上游仓库](https://github.com/Foolllll-J/astrbot_plugin_video_analysis/issues)反馈。
