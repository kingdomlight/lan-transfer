<div align="center">

# 局域网文件互传

**手机和电脑之间传文件，不插数据线、不登录账号、不经过任何服务器。**

[![Release](https://img.shields.io/badge/下载-latest-blue)](https://github.com/kingdomlight/lan-transfer/releases/latest)
[![Tests](https://img.shields.io/badge/测试-29%20通过-brightgreen)](#给开发者)

中文 | [English](README_EN.md)

</div>

---

## 这是个啥？

一个放在电脑上的小工具：双击打开，手机扫一下页面上的二维码，然后——

- 手机里的照片、视频、任意文件，**一拖就能传到电脑**
- 电脑里的文件也能**反着传给手机**（手机上直接下载）
- 还能传一段文字（链接、验证码、代码片段），对面一键复制

传过的东西都在"传输记录"里，可以勾选后**一键保存到电脑的任意文件夹**，或者**一键删除**。

## 下载

到 [Releases](https://github.com/kingdomlight/lan-transfer/releases/latest) 下载 `lan-transfer.exe`（约 28MB），
**双击就能用**，不用装 Python，不用任何配置。

> Windows 10 / 11（64 位）。第一次运行时 Windows 可能弹 SmartScreen 提示——因为这个 exe 没有花钱买数字签名，
> 点「更多信息 → 仍要运行」即可。

## 第一次运行会发生什么？

1. 会弹一个窗口，让你**选一个文件夹**，用来存放：传输记录数据库、收到的文件、日志。
   建议选文档或 D 盘之类的普通位置。之后 exe 旁边只会留一个 `data-dir.txt` 小文件记录你的选择。
2. 然后程序窗口就打开了，页面上有地址和二维码。
3. 手机连上**和电脑同一个 Wi-Fi**，扫码（或直接输入页面上的地址）就能打开传输页面。

**不选 / 关掉那个窗口**也没关系：数据会先放在 exe 旁边，之后随时可以换（见下面[常见问题](#常见问题)）。

## 怎么传？

| 想做什么 | 怎么做 |
|---|---|
| 手机 → 电脑 传文件 | 手机页面上传区点一下（或拖进去），可以多选，点「上传」 |
| 手机 → 电脑 传文字 | 手机页面的输入框粘贴文字，点「发送」 |
| 电脑 → 手机 传文件 | 在电脑页面上传区选文件，手机端马上能看到并下载 |
| 电脑 → 手机 传文字 | 同上，用文本框 |
| 把收到的文件存到指定文件夹 | 在传输记录里勾选（或点批次行的全选），点底部「保存选中到文件夹」，选个位置，等弹窗告诉你完成 |
| 批量下载成 ZIP | 同上，点「下载全部（ZIP）」或「打包下载选中」 |
| 删除不要的记录 | 勾选后点「删除选中」（会先确认，文件连同记录一起删，不进回收站） |

上传是**一个一个按顺序传**的，每个文件有自己的进度条、速度和状态；哪个失败了一目了然，还能单独重试，中途可以取消。

## 常见问题

**手机打开不了页面？**
- 确认手机和电脑在**同一个 Wi-Fi**（电脑插网线也算，只要手机连的是同一个路由器的 Wi-Fi）
- 第一次启动时 Windows 弹的防火墙提示要点「允许访问」
- 页面上有「更多连接选项 → 备用地址」，换一个地址试试（电脑上有多个网卡时很有用）

**传得慢？**
- Wi-Fi 传 Wi-Fi 就是这个速度，电脑插网线、手机连 5GHz Wi-Fi 会快很多
- 页面上可以切换其他网段地址（比如手机热点、虚拟网卡），哪个快用哪个

**文件存到哪了？**
- 收到的文件先放在**数据目录**的 `uploads` 文件夹里（第一次运行时你选的位置）
- 忘了选哪？看 exe 旁边的 `data-dir.txt`，里面写的那个路径就是
- 想整理出来：勾选后「保存选中到文件夹」，一键搬走

**想换数据存放的位置？**
- 关掉程序 → 删除 exe 旁的 `data-dir.txt` → 重新打开 → 重新选
- 想把现有数据搬走：把数据目录里的 `transfers.db` 和 `uploads` 整个剪切到新位置，
  再把 `data-dir.txt` 内容改成新位置（或者删掉指针重新选）

**彻底卸载？**
- 删掉 exe，再删掉数据目录（`data-dir.txt` 里写的那个文件夹），完事，注册表和其他地方什么都不留

**端口被别的程序占了？**
- 自动换到 7392~7395，页面上的地址会跟着变，不用管

**安全吗？会不会传到网上去？**
- 文件**只在你的局域网里传输**，不经过任何外部服务器，没有账号体系
- 但要注意：**同一个 Wi-Fi 里的所有设备都能打开这个页面、看到并下载你的文件**——
  相当于把文件夹共享给了整个 Wi-Fi。自己家里用没问题，咖啡馆、机场的公共 Wi-Fi 下别用
- 程序本身做了防护：跨站请求拦截（别的网站无法偷偷操作你的记录）、本机控制端点来源校验、
  文件名安全化、并发上传不会互相覆盖

**单个文件能传多大？**
- 单个文件最大 2GB；多个文件勾选打包成 ZIP 则没有总大小限制（边打包边下载，不占额外磁盘）

## 不想用网页？命令行也行（Linux / SSH 场景）

Linux 机器没法开浏览器？用 curl 就够了（页面上的「更多连接选项」里也有可复制的命令）：

```bash
# 看传输列表（ID / 类型 / 大小 / 文件名）
curl -s http://192.168.x.x:7391/api/list.txt

# 按 ID 下载（-OJ 会按原文件名保存）
curl -OJ http://192.168.x.x:7391/api/download/<ID>

# Linux → 电脑 传文件（电脑端 3 秒内弹通知）
curl -F files=@报告.pdf http://192.168.x.x:7391/api/upload

# Linux → 电脑 传文字
curl -F text="一段内容" http://192.168.x.x:7391/api/text
```

## 给开发者

**从源码跑起来**（需要 [uv](https://docs.astral.sh/uv/) 和 Python 3.11+）：

```bash
git clone https://github.com/kingdomlight/lan-transfer.git
cd lan-transfer
uv sync
uv run lan-file-transfer                # 桌面模式
uv run lan-file-transfer --server-only  # 纯服务器模式（无窗口）
```

**目录结构**：

```
lan-transfer/
├── backend/src/lan_transfer/   # 后端 Python 包：app.py（FastAPI + 数据层）、main.py（桌面入口/进程管理）
├── frontend/                   # 单页前端 index.html（样式内联、离线可用）+ tailwind 配置
├── assets/                     # 图标
├── tests/                      # pytest，29 个用例
├── lan-transfer.spec           # PyInstaller 打包配置（唯一来源）
└── build_exe.bat               # 一键打包 → dist/lan-transfer.exe
```

**跑测试**：

```bash
uv run pytest tests -v
```

**改了前端样式后**需要重新生成内联 CSS（页面离线可用，不依赖 CDN）：

```bash
cd frontend
npx -y tailwindcss@3.4.17 -c tailwind.config.js -i tailwind.input.css -o tailwind.gen.css --minify
# 用 tailwind.gen.css 的内容替换 index.html 里第一个 <style>…</style> 块，然后删掉 tailwind.gen.css
```

**进程模型**（为什么它不会像很多小工具那样"关了窗口进程还在"）：
GUI 进程只管窗口；监督进程负责桌面能力和看门狗；服务进程跑 HTTP 服务。
三个进程互相盯着，正常关窗、强杀、中间崩溃都会在几秒内退干净，不留孤儿进程占端口。

## 版本历史

见 [Releases](https://github.com/kingdomlight/lan-transfer/releases)——每个版本都有说明，exe 在附件里。

## 许可

个人使用随意。代码目前未附开源许可证，如需二次分发请联系作者。
