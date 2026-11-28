# 局域网文件互传

类似 LocalSend / AirDrop 的轻量网页版：电脑与手机在同一局域网内双向互传文件与文本。
单端口（首选 7391，冲突自动回退 7392~7395），手机扫码即连，无需安装任何客户端。
一键批量下载：桌面版「保存全部/选中到文件夹」（弹原生选框直接复制），网页版「下载全部/选中（ZIP）」。

## 项目结构

```
lan-transfer/
├── backend/
│   └── src/
│       └── lan_transfer/     # Python 包（src 布局）
│           ├── app.py        # FastAPI 后端 + SQLite 数据层 + 二维码 + API
│           └── main.py       # 桌面入口：GUI 进程 / 监督进程（控制端点+看门狗）/ 服务进程
├── frontend/
│   ├── index.html            # 单页前端（样式内联，离线可用，见下方 CSS 再生成）
│   ├── tailwind.config.js
│   └── tailwind.input.css
├── assets/                   # 应用图标
├── tests/                    # pytest（29 用例）
├── lan-transfer.spec         # PyInstaller 打包配置（唯一来源）
├── build_exe.bat
├── pyproject.toml
└── README.md
```

## 首次运行与数据目录（exe）

- **判断首次使用**：exe 旁既没有 `data-dir.txt` 指针、也没有 `transfers.db` → 弹原生对话框让用户选择数据文件夹
- 数据库（transfers.db）、上传文件（uploads/）、运行日志（app.log）**全部保存在所选目录**，exe 旁只生成一个 `data-dir.txt` 指针文件
- **老用户**（exe 旁已有 transfers.db）静默沿用原位置，绝不弹框、绝不移动已有数据
- 想换数据目录：删除 exe 旁的 `data-dir.txt`，下次启动重新选择
- 取消选择：数据暂存 exe 旁（结果也会记入指针，不会每次重复询问）

## 运行

```bash
uv sync
uv run lan-file-transfer                    # 桌面模式（原生窗口 + 下载可另存为）
uv run lan-file-transfer --server-only      # 纯服务器模式（手机扫码用，不弹窗口）
```

## 打包 exe（发给朋友，单文件免安装）

```bash
build_exe.bat   # 产物 dist\lan-transfer.exe；打包参数唯一来源 lan-transfer.spec
```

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

## 离线样式再生成（改了 frontend/index.html 的类名后）

```bash
cd frontend
npx -y tailwindcss@3.4.17 -c tailwind.config.js -i tailwind.input.css -o tailwind.gen.css --minify
# 然后用 tailwind.gen.css 内容替换 index.html 中第一个 <style>…</style> 块，删除 tailwind.gen.css
```

## 测试

```bash
uv run pytest tests -v
```
