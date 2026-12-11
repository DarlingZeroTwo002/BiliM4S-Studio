# BiliM4S Studio — B站缓存视频无损合并器

一款现代深色界面、工业级稳健的 Windows 桌面端工具，用于将哔哩哔哩（B站）PC 客户端缓存的 `.m4s` 音视频分离文件**零重编码无损合并**为标准 `.mp4` 视频。

---

## 核心功能

- **双模式批量上传**：支持将多个 `.m4s` 文件、子目录或总缓存目录直接拖拽至顶部虚线区域，也支持点击选择多个文件或缓存文件夹。
- **自动去混淆与有效性校验**：自动识别并跳过 B站 PC 客户端缓存 `.m4s` 文件头部的 9 字节 `0x30` 混淆填充（精准定位 `ftyp` 魔数偏移），无效文件即时拦截提示。
- **精准分组与流类型探测**：按文件名前缀自动配对音视频轨；对缺轨或多文件异常组进行明确拦截警告；调用内置 FFmpeg 探测流类型与总时长。
- **智能标题解析与 Windows 安全命名**：自动读取同目录 `videoInfo.json` / `.videoInfo` 中的 `groupTitle`、`title`、`part` 并去重拼接；严格过滤 Windows 非法字符、末尾空格/点号、设备保留名（`CON`、`NUL`、`COM1` 等），限制文件名长度，并在重名时自动追加序号防覆盖。
- **零临时文件高速无损混流**：优先使用 FFmpeg `subfile` 协议跳过混淆头直接 `-c copy` 无损混流，失败时自动无缝回退至 4MB 分块流式去头。
- **真实百分比进度与并发安全**：`QThreadPool` 限制最大并发数 2，实时解析 FFmpeg 进度；支持单任务取消与窗口关闭时自动清理所有子进程及临时文件。
- **内置 FFmpeg 零依赖运行**：通过 `imageio-ffmpeg` 内置 FFmpeg 二进制，打包为独立单文件 `.exe` 后可在纯净 Windows 电脑上直接双击运行。

---

## 使用方法

### 方式一：直接下载可执行文件（推荐）

1. 前往本仓库 [Releases](https://github.com/DarlingZeroTwo002/BiliM4S-Studio/releases) 页面下载最新的 `BiliM4S_Studio.exe`。
2. 双击运行，将 B站缓存目录（或 `.m4s` 文件）拖入窗口顶部区域。
3. 确认默认输出目录（默认为桌面 `BiliOutput` 文件夹，可按需更改），点击 **「一键全部无损导出」** 即可。

### 方式二：从源码运行与打包

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 启动界面
python main.py

# 3. 打包为独立单文件 .exe（Windows）
build.bat
```

---

## 项目结构

```text
BiliM4S-Studio/
├── main.py              # 程序入口
├── requirements.txt     # Python 依赖清单
├── build.bat            # PyInstaller 单文件打包脚本
├── core/
│   ├── utils.py         # FFmpeg 路径解析、Windows 安全命名与格式化工具
│   ├── parser.py        # .m4s 扫描分组、去混淆头检测、流探测与标题解析
│   └── converter.py     # QThreadPool 并发控制、subfile 混流与生命周期清理
└── ui/
    ├── widgets.py       # 拖拽上传区与任务卡片组件
    └── main_window.py   # 主窗口与 QSS 深色主题样式
```
