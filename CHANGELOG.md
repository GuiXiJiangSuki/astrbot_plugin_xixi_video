# 更新日志

## 1.0.1 (2026-12-01)

插件市场审核修正版。

### 修复

- **移除内置 logging 回退**：`xhh_fetch.py`、`xiaoheihe.py`、`img_stitch.py`、
  `bili_miniapp.py`、`bili_ocr.py` 五个文件原本存在
  `except ImportError: import logging; logger = logging.getLogger(...)` 回退，
  违反「logger 必须且只能从 astrbot.api 导入」的规范，现已全部改为直接导入。

## 1.0.0 (2026-12-01)

汐汐视频解析首个独立版本，基于上游 v1.7.2 修改。

### 新增

- **小黑盒解析**：原版已移除该平台，本项目恢复并维护
  - 支持标准路径 `xiaoheihe.cn/app/bbs/link/<id>`
  - 支持分享短链 `xiaoheihe.cn/share/<id>`
  - 支持卡片 jump_url（`link_id` 在查询参数里）
  - 无头浏览器抓取渲染后的 DOM，不自己算签名

- **多图拼接成长图**
  - 帖子多图竖向拼成一张，避免逐条发送刷屏
  - 统一宽度、限制总高度，超长自动拆成多张
  - 配置项：`stitch_images` / `stitch_width` / `stitch_max_height`

- **B站小程序卡片 OCR 反查**
  - QQ 机器人的小程序卡片只有标题，没有链接
  - OCR 读封面图上的「UP 主名」「播放量」「粉丝数」
  - 用 UP 主名搜索 + 播放量校验精确定位视频
  - OCR 不可用时退回纯标题搜索

- **主播黑名单**
  - 配置 `platform_parse.bilibili.blacklist_uids`
  - 支持逗号 / 换行 / 中文逗号分隔
  - 命中时回复「该主播设置了不可解析视频喵~」

### 修复

- 封面图 URL 提取正则过于贪婪（`\S+` 会吃掉 JSON 尾部的 `",`），
  导致图片下载失败、OCR 返回空、退回标题搜索匹配错视频
- B站小程序反查后 `group(1)` IndexError（正则缺捕获组）
- `message_obj_str` NameError（v1.7.2 只有 `message_str`）

### 变更

- 插件名 `astrbot_plugin_video_analysis` → `astrbot_plugin_xixi_video`
- 展示名「媒体解析助手」→「汐汐视频解析」
- 版本号重置为 1.0.0，与上游版本线不再通用
- 数据目录、下载目录同步改为新包名
- 补充 `__init__.py`
- 移除依赖原作者仓库的 GitHub workflow

### 许可

沿用上游 AGPL-3.0。原作者：Foolllll-J
