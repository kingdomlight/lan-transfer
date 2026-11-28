# 局域网文件互传

类似 LocalSend / AirDrop 的轻量网页版：电脑与手机在同一局域网内双向互传文件与文本。
单端口（首选 7391，冲突自动回退 7392~7395），手机扫码即连，无需安装任何客户端。
一键批量下载：桌面版「保存全部到文件夹」（弹原生选框直接复制），网页版「下载全部（ZIP）」。

## 下载（免安装 exe）

已打包好的单文件程序在 [Releases](https://github.com/kingdomlight/lan-transfer/releases/latest) 下载，双击即用。
数据（uploads/transfers.db/app.log）自动保存在 exe 同目录，删除目录即完全卸载。

## 运行

```bash
uv sync
uv run main.py                # 桌面模式（原生窗口 + 下载可另存为）
uv run main.py --server-only  # 纯服务器模式（手机扫码用，不弹窗口）
uv run lan-file-transfer      # 等价于 uv run main.py（pyproject scripts 入口）
```

## 打包 exe（发给朋友，单文件免安装）

```bash
build_exe.bat   # 产物 dist\lan-transfer.exe；打包参数唯一来源 lan-transfer.spec
```

## 目录说明

| 文件 | 作用 |
|---|---|
| `app.py` | FastAPI 后端 + SQLite 数据层 + 二维码 + API |
| `index.html` | 单页前端（样式内联，离线可用，见下方 CSS 再生成） |
| `main.py` | 桌面入口：GUI 进程 / 监督进程（控制端点 + 看门狗）/ 服务进程 |
| `lan-transfer.spec` | PyInstaller 打包配置（唯一来源） |
| `uploads/`、`transfers.db` | 运行时生成：上传文件与传输记录 |

## 安全机制

- **CSRF 防护**：带 `Origin` 头的写请求（POST/PUT/PATCH/DELETE）必须与 `Host` 同源，否则 403；恶意网页无法跨站触发上传/删除/清空。
- **桌面控制端点**（127.0.0.1:主端口+100）：POST 强制校验 Origin（仅本机地址+主端口）与 `Content-Type: application/json`，保存路径做合法性校验，Tk 对话框全局互斥。
- **前端 XSS 免疫**：文件名/文本一律 `textContent` 与属性赋值渲染，无动态拼接 inline 事件。
- **上传限额**：单文件 2GB、单请求 4GB、文本 1MB；文件名安全化（保留中文、处理 Windows 保留名、120 字符上限）+ `O_EXCL` 独占创建（并发同名不覆盖）。

## Linux / 命令行（无需打开网页）

手机/电脑用网页，Linux/SSH 用 curl 即可（页面上也有可复制的命令模板）：

```bash
# 看传输列表（ID/类型/大小/文件名）
curl -s http://<电脑IP>:7391/api/list.txt

# 下载（-OJ 按 Content-Disposition 保存原文件名）
curl -OJ http://<电脑IP>:7391/api/download/<ID>

# Linux → 电脑 传文件（传完电脑端 3 秒内弹通知）
curl -F files=@报告.pdf http://<电脑IP>:7391/api/upload

# Linux → 电脑 发文本
curl -F text="一段内容" http://<电脑IP>:7391/api/text
```

## 离线样式再生成（改了 index.html 的类名后）

```bash
npx -y tailwindcss@3.4.17 -c tailwind.config.js -i tailwind.input.css -o tailwind.gen.css --minify
# 然后用 tailwind.gen.css 内容替换 index.html 中 <style>__TAILWIND_CSS__</style> 的占位符
```

## 测试

```bash
uv run pytest tests -v
```
